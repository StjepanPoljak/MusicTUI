"""Everything about a take that doesn't need JACK: where playback starts, the
count-in, the backing mix, song positions for the status line, latency, take
folders and metadata.

Timeline: song samples count from the first beat of the arrangement (sample 0).
The playback buffer starts at `file_start` in song samples, which is negative when
a count-in is prepended. Recorded file sample i was captured while playback
sample i was being sent out, so the song position of recorded sample i, once the
round trip is taken out, is  file_start + i - latency.
"""

from __future__ import annotations

import bisect
import hashlib
import json
import os
import re
from dataclasses import dataclass

import numpy as np

from render import wavio
from render.click import SOUNDS, _blips
from render.click import markers_doc
from song import SongError


@dataclass
class Render:
    dir: str
    markers: dict
    drums: np.ndarray          # frames x 2
    click: np.ndarray          # frames x 2
    rate: int
    markers_sha1: str


def load_render(comp, song_path: str, render_dir: str | None = None) -> Render:
    rdir = render_dir or os.path.join(os.path.dirname(os.path.abspath(song_path)), "render")
    mpath = os.path.join(rdir, "markers.json")
    need = [mpath, os.path.join(rdir, "drums.wav"), os.path.join(rdir, "click.wav")]
    missing = [os.path.basename(p) for p in need if not os.path.exists(p)]
    if missing:
        raise SongError(f"no render yet ({', '.join(missing)} missing) — run: m render {song_path}")
    with open(mpath, "rb") as f:
        raw = f.read()
    markers = json.loads(raw)
    fresh = markers_doc(comp, markers["rate"], markers["length"])
    if any(fresh[k] != markers.get(k) for k in ("sections", "beats", "tempo_map")):
        raise SongError(f"{song_path} changed since the last render — run: m render {song_path}")
    drums, r1 = wavio.read(need[1])
    click, r2 = wavio.read(need[2])
    if not (r1 == r2 == markers["rate"]) or len(drums) != len(click):
        raise SongError(f"render files in {rdir} don't match each other — run: m render {song_path}")
    return Render(rdir, markers, drums, click, markers["rate"], hashlib.sha1(raw).hexdigest())


# --- where to start ----------------------------------------------------------

@dataclass
class Start:
    punch: int          # song sample of the punch-in point (section/bar start)
    play_from: int      # song sample where the backing starts playing (>= 0)
    countin: int        # frames of count-in before play_from
    countin_beats: list[tuple[int, bool]]   # (frame in count-in, is downbeat)
    section: str | None
    bar: int

    @property
    def file_start(self) -> int:
        """Song sample at recorded file sample 0."""
        return self.play_from - self.countin


def find_section(markers: dict, name: str) -> dict:
    secs = markers["sections"]
    for s in secs:
        if s["label"] == name:
            return s
    for s in secs:
        if s["name"] == name:
            return s
    names = ", ".join(dict.fromkeys(s["label"] for s in secs))
    raise SongError(f"no section '{name}' (sections: {names})")


def plan_start(markers: dict, section: str | None, bar: int, preroll: int) -> Start:
    """Punch point = bar `bar` of `section` (or the song start). Playback starts
    `preroll` bars earlier; bars that would fall before the song are a count-in."""
    bars = markers["bars"]
    if section is None:
        label = None
        idx = bar - 1
        if not 0 <= idx < len(bars):
            raise SongError(f"the song has {len(bars)} bars, no bar {bar}")
    else:
        sec = find_section(markers, section)
        label = sec["label"]
        idxs = [i for i, b in enumerate(bars) if b["section"] == label]
        if not 1 <= bar <= len(idxs):
            raise SongError(f"section '{label}' has {len(idxs)} bars, no bar {bar}")
        idx = idxs[bar - 1]
    punch = bars[idx]["sample"]
    first = idx - preroll
    if first >= 0:
        return Start(punch, bars[first]["sample"], 0, [], label, bar)

    # count-in: whole bars in the song's first meter and tempo, before sample 0
    beats = markers["beats"]
    first_sec = markers["sections"][0]
    num = int(first_sec["meter"].split("/")[0])
    if len(beats) > 1 and beats[1]["section"] == beats[0]["section"]:
        step = beats[1]["sample"] - beats[0]["sample"]
    else:
        den = int(first_sec["meter"].split("/")[1])
        step = round(60 / first_sec["tempo"][0] * 4 / den * markers["rate"])
    n_beats = -first * num
    countin = n_beats * step
    cbeats = [(i * step, i % num == 0) for i in range(n_beats)]
    return Start(punch, 0, countin, cbeats, label, bar)


# --- backing ----------------------------------------------------------------

def db(x: float) -> float:
    return 10 ** (x / 20)


def backing(render: Render, start: Start, drums_db: float, click_db: float | None) -> np.ndarray:
    """Playback buffer (frames x 2): count-in clicks, then drums (+ click) from play_from.
    click_db None = no click (the count-in still clicks, at 0 dB click level)."""
    body = render.drums[start.play_from:] * np.float32(db(drums_db))
    if click_db is not None:
        body = body + render.click[start.play_from:] * np.float32(db(click_db))
    if not start.countin:
        return np.ascontiguousarray(body, np.float32)
    ci = np.zeros((start.countin, 2), np.float32)
    blips = _blips(render.rate)
    gain = db(click_db if click_db is not None else -6.0)
    for frame, down in start.countin_beats:
        b = blips["downbeat" if down else "beat"] * np.float32(gain)
        e = min(frame + len(b), start.countin)
        ci[frame:e] += b[: e - frame, None]
    return np.ascontiguousarray(np.concatenate([ci, body]), np.float32)


def mix_take(buf: np.ndarray, take_audio: np.ndarray, take_rate: int,
             file_start: int, latency: int, play_from: int, countin: int,
             rate: int, gain_db: float = 0.0) -> np.ndarray:
    """Mix a take's audio into the playback buffer at the correct song position.

    buf:        playback buffer (frames x 2), starting at song sample (play_from - countin)
    take_audio: the take's DI audio (frames x channels)
    file_start: song sample at take file sample 0 (from take.json)
    latency:    round-trip latency in frames (from take.json)
    play_from:  song sample where the backing body starts (after count-in)
    countin:    frames of count-in at the start of buf
    rate:       buffer sample rate
    gain_db:    take level adjustment

    Take file sample i was captured at song sample (file_start + i - latency).
    In buf, song sample s lives at index (s - (play_from - countin)).
    """
    if take_rate != rate:
        return buf
    g = np.float32(db(gain_db))
    # mono or stereo take -> stereo
    if take_audio.shape[1] == 1:
        take_audio = np.repeat(take_audio, 2, axis=1)
    elif take_audio.shape[1] > 2:
        take_audio = take_audio[:, :2]

    # song sample of take file sample 0, after latency correction
    take_song_start = file_start - latency
    # index in buf where take sample 0 lands
    buf_offset = take_song_start - (play_from - countin)

    # clip to buffer bounds
    src_start = max(0, -buf_offset)
    dst_start = max(0, buf_offset)
    n = min(len(take_audio) - src_start, len(buf) - dst_start)
    if n <= 0:
        return buf
    buf[dst_start:dst_start + n] += take_audio[src_start:src_start + n] * g
    return buf


def build_playback_with_takes(render: Render, start: Start, song_path: str,
                              drums_db: float, click_db: float | None,
                              take_db: float = 0.0,
                              only_section: str | None = None) -> np.ndarray:
    """Build the full playback buffer: backing + active takes mixed in.

    If a song take is active, it plays over everything. Otherwise each section's
    active take is mixed in at its position. If only_section is given, only that
    section's take is included (for section preview/loop).
    """
    import takes as take_mod

    buf = backing(render, start, drums_db, click_db)
    rate = render.rate
    play_from = start.play_from
    countin = start.countin

    song_take = take_mod.active_song_take(song_path)
    if song_take is not None and only_section is None:
        loaded = take_mod.load_take_audio(song_take)
        if loaded:
            audio, tr, fs, lat = loaded
            buf = mix_take(buf, audio, tr, fs, lat, play_from, countin, rate, take_db)
        return buf

    # per-section takes
    markers = render.markers
    for sec in markers["sections"]:
        label = sec["label"]
        name = sec["name"]
        if only_section and label != only_section and name != only_section:
            continue
        t = take_mod.active_section_take(song_path, name)
        if t is None:
            continue
        loaded = take_mod.load_take_audio(t)
        if not loaded:
            continue
        audio, tr, fs, lat = loaded
        buf = mix_take(buf, audio, tr, fs, lat, play_from, countin, rate, take_db)
    return buf


# --- positions for the status line --------------------------------------------

class Positions:
    def __init__(self, markers: dict):
        self.beats = markers["beats"]
        self.samples = [b["sample"] for b in self.beats]
        self.sections = {s["label"]: s for s in markers["sections"]}
        self.rate = markers["rate"]

    def at(self, song_sample: int) -> tuple[str, str, str | None]:
        """(section label, 'bar.beat', cue) at a song sample; count-in before 0."""
        if song_sample < 0:
            return "count-in", "", None
        i = bisect.bisect_right(self.samples, song_sample) - 1
        b = self.beats[i]
        sec = self.sections[b["section"]]
        if song_sample >= sec["end_sample"] and b is self.beats[-1]:
            return "end", "", None
        return b["section"], f"{b['bar']}.{b['beat']}", sec["cue"]

    def bpm(self, label: str, song_sample: int) -> float | None:
        sec = self.sections.get(label)
        if not sec:
            return None
        a, b = sec["tempo"]
        if a == b:
            return a
        # linear in beats ⇒ exponential in time
        t0, t1 = sec["start_sample"], sec["end_sample"]
        x = min(max((song_sample - t0) / max(t1 - t0, 1), 0.0), 1.0)
        return a * (b / a) ** x


# --- latency -----------------------------------------------------------------

def session_settings(state_dir: str | None = None) -> dict[str, str]:
    d = state_dir or os.path.join(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"),
                                  "music-session")
    out = {}
    try:
        with open(os.path.join(d, "settings")) as f:
            for line in f:
                m = re.match(r"\s*([A-Z_]+)=(.*)", line)
                if m:
                    out[m.group(1)] = m.group(2).strip().strip("'\"")
    except OSError:
        pass
    return out


def latency(latency_file: str, rate: int, period: int, nperiods: int | None) -> tuple[int, bool]:
    """(round-trip frames, measured?). Measured = a line in session/latency.conf for
    these settings. Otherwise an estimate from the buffer sizes (no converter or
    USB delay), to be corrected once measured — takes store it, so they can be."""
    try:
        with open(latency_file) as f:
            for line in f:
                w = line.split("#")[0].split()
                if len(w) >= 4 and [int(x) for x in w[:3]] == [rate, period, nperiods or -1]:
                    return int(w[3]), True
    except (OSError, ValueError):
        pass
    return period * ((nperiods or 3) + 1), False


# --- takes -------------------------------------------------------------------

def next_take_dir(song_path: str) -> tuple[int, str]:
    tdir = os.path.join(os.path.dirname(os.path.abspath(song_path)), "takes")
    os.makedirs(tdir, exist_ok=True)
    nums = [int(n) for n in os.listdir(tdir) if n.isdigit()]
    n = max(nums, default=0) + 1
    path = os.path.join(tdir, f"{n:03d}")
    os.makedirs(path)
    return n, path


def list_takes(song_path: str) -> list[dict]:
    tdir = os.path.join(os.path.dirname(os.path.abspath(song_path)), "takes")
    out = []
    if not os.path.isdir(tdir):
        return out
    for n in sorted(os.listdir(tdir)):
        p = os.path.join(tdir, n, "take.json")
        if n.isdigit() and os.path.exists(p):
            with open(p) as f:
                d = json.load(f)
            d["_dir"] = os.path.join(tdir, n)
            out.append(d)
    return out
