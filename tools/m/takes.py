"""Take storage: whole-song takes and per-section takes, with an active-take state.

Layout under songs/NAME/takes/:
  state.json              { "song_take": int|null, "section_takes": {name: int} }
  NNN/                    whole-song take (di.wav, wet.wav, take.json)
  sections/NAME/NNN/      per-section take

Playback rule: if state.song_take is set, that take plays over the whole song and
per-section takes are ignored. Otherwise each section uses its own active take.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field


@dataclass
class TakeInfo:
    num: int
    dir: str
    meta: dict
    section: str | None = None     # None = whole-song take

    @property
    def label(self) -> str:
        s = self.section or "song"
        return f"{s} #{self.num:03d}"


@dataclass
class TakeState:
    song_take: int | None = None
    section_takes: dict[str, int] = field(default_factory=dict)

    @classmethod
    def load(cls, takes_dir: str) -> "TakeState":
        path = os.path.join(takes_dir, "state.json")
        try:
            with open(path) as f:
                d = json.load(f)
            return cls(song_take=d.get("song_take"),
                       section_takes=d.get("section_takes") or {})
        except (OSError, ValueError):
            return cls()

    def save(self, takes_dir: str) -> None:
        os.makedirs(takes_dir, exist_ok=True)
        path = os.path.join(takes_dir, "state.json")
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"song_take": self.song_take, "section_takes": self.section_takes},
                      f, indent=1)
            f.write("\n")
        os.replace(tmp, path)


def takes_dir(song_path: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(song_path)), "takes")


def _read_meta(d: str) -> dict | None:
    p = os.path.join(d, "take.json")
    try:
        with open(p) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def list_song_takes(song_path: str) -> list[TakeInfo]:
    """Whole-song takes (direct children of takes/ that are numeric dirs)."""
    td = takes_dir(song_path)
    out = []
    if not os.path.isdir(td):
        return out
    for n in sorted(os.listdir(td)):
        d = os.path.join(td, n)
        if n.isdigit() and os.path.isdir(d):
            meta = _read_meta(d)
            if meta is not None:
                out.append(TakeInfo(int(n), d, meta, None))
    return out


def list_section_takes(song_path: str, section: str) -> list[TakeInfo]:
    """Takes recorded for one section."""
    sd = os.path.join(takes_dir(song_path), "sections", section)
    out = []
    if not os.path.isdir(sd):
        return out
    for n in sorted(os.listdir(sd)):
        d = os.path.join(sd, n)
        if n.isdigit() and os.path.isdir(d):
            meta = _read_meta(d)
            if meta is not None:
                out.append(TakeInfo(int(n), d, meta, section))
    return out


def all_section_names(song_path: str) -> list[str]:
    sd = os.path.join(takes_dir(song_path), "sections")
    if not os.path.isdir(sd):
        return []
    return sorted(n for n in os.listdir(sd) if os.path.isdir(os.path.join(sd, n)))


def next_take_number(song_path: str, section: str | None = None) -> tuple[int, str]:
    """Allocate the next take number. Returns (number, directory)."""
    if section is None:
        base = takes_dir(song_path)
    else:
        base = os.path.join(takes_dir(song_path), "sections", section)
    os.makedirs(base, exist_ok=True)
    nums = [int(n) for n in os.listdir(base) if n.isdigit()
            and os.path.isdir(os.path.join(base, n))]
    n = max(nums, default=0) + 1
    path = os.path.join(base, f"{n:03d}")
    os.makedirs(path)
    return n, path


def delete_take(song_path: str, take: TakeInfo) -> None:
    shutil.rmtree(take.dir, ignore_errors=True)
    # clean up empty section dir
    if take.section:
        sd = os.path.dirname(take.dir)
        if os.path.isdir(sd) and not os.listdir(sd):
            os.rmdir(sd)


def set_active_song_take(song_path: str, num: int | None) -> None:
    td = takes_dir(song_path)
    st = TakeState.load(td)
    st.song_take = num
    st.save(td)


def set_active_section_take(song_path: str, section: str, num: int | None) -> None:
    td = takes_dir(song_path)
    st = TakeState.load(td)
    if num is None:
        st.section_takes.pop(section, None)
    else:
        st.section_takes[section] = num
    st.save(td)


def active_song_take(song_path: str) -> TakeInfo | None:
    td = takes_dir(song_path)
    st = TakeState.load(td)
    if st.song_take is None:
        return None
    for t in list_song_takes(song_path):
        if t.num == st.song_take:
            return t
    return None


def active_section_take(song_path: str, section: str) -> TakeInfo | None:
    td = takes_dir(song_path)
    st = TakeState.load(td)
    num = st.section_takes.get(section)
    if num is None:
        # fall back to the latest take for this section
        takes = list_section_takes(song_path, section)
        return takes[-1] if takes else None
    for t in list_section_takes(song_path, section):
        if t.num == num:
            return t
    return None


def load_take_audio(take: TakeInfo) -> tuple[object, int, int, int] | None:
    """Load a take's DI audio. Returns (audio, rate, file_start_sample, latency_frames)
    or None if the take has no usable audio."""
    import numpy as np
    from render import wavio

    di_path = os.path.join(take.dir, "di.wav")
    if not os.path.exists(di_path):
        return None
    try:
        audio, rate = wavio.read(di_path)
    except (OSError, ValueError):
        return None
    meta = take.meta
    file_start = meta.get("file_start_sample", 0)
    latency = meta.get("latency_frames", 0)
    return audio, rate, file_start, latency
