"""Drum render: compiled song events -> one NRT score per lane -> scsynth -N -> stems.

Python owns all timing (the compiler's absolute event times); scsynth only plays
the hits it is given. Each lane is rendered separately (in parallel), so stems are
exact and drums.wav is their sum.
"""

from __future__ import annotations

import os
import random
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np

from song import Compiled, SongError

from . import osc, wavio
from .kit import Kit

FLAM_GAP = 0.022        # seconds the grace note comes before the main hit
FLAM_GRACE_VEL = 0.45   # grace velocity relative to the main hit
VEL_CURVE = 1.6         # amp = vel ** VEL_CURVE
BASE_AMP = 0.5
TAIL = 2.0              # seconds after the song end, for decays


@dataclass
class Stem:
    lane: str
    path: str
    hits: int
    peak_db: float


@dataclass
class DrumRender:
    mix_path: str
    stems: list[Stem]
    skipped: dict[str, str]      # lane -> reason
    peak_db: float
    length: float
    rate: int


def _db(x: float) -> float:
    return 20 * np.log10(x) if x > 0 else float("-inf")


def lane_score(events, voice, build_dir: str, end_time: float, seed: str) -> bytes:
    rng = random.Random(seed)
    gain = BASE_AMP * 10 ** (voice.gain_db / 20)
    extra = [x for k, v in voice.params.items() for x in (k, float(v))]

    def hit(t: float, vel: float):
        args = ["amp", gain * vel ** VEL_CURVE, "vel", float(vel), "pan", float(voice.pan),
                "vary", rng.uniform(-1, 1), "seed", rng.randrange(1 << 24)] + extra
        return (max(t, 0.0), [osc.message("/s_new", voice.synthdef, -1, 0, 0, *args)])

    bundles = [(0.0, [osc.message("/d_loadDir", build_dir)])]
    for e in events:
        if e.kind == "flam":
            bundles.append(hit(e.time - FLAM_GAP, e.velocity * FLAM_GRACE_VEL))
        bundles.append(hit(e.time, e.velocity))
    bundles.append((end_time, [osc.message("/c_set", 0, 0.0)]))   # sets the length
    return osc.score(bundles)


def _scsynth(score_path: str, wav_path: str, rate: int) -> None:
    cmd = ["scsynth", "-N", score_path, "_", wav_path, str(rate), "WAV", "float", "-o", "2"]
    r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(wav_path):
        tail = "\n".join((r.stdout + r.stderr).splitlines()[-15:])
        raise SongError(f"scsynth failed rendering {os.path.basename(wav_path)}:\n{tail}")
    out = r.stdout + r.stderr
    if "not found" in out or "FAILURE" in out:
        bad = [l for l in out.splitlines() if "not found" in l or "FAILURE" in l]
        raise SongError(f"scsynth: {bad[0].strip()} ({os.path.basename(wav_path)})")


def render_drums(comp: Compiled, kit: Kit, out_dir: str, rate: int = 48000,
                 lanes: list[str] | None = None, tail: float = TAIL) -> DrumRender:
    by_lane: dict[str, list] = {}
    skipped: dict[str, str] = {}
    for e in comp.events:
        if e.kind == "note":
            skipped.setdefault(e.lane, "note lane (not rendered yet)")
            continue
        if lanes and e.lane not in lanes:
            continue
        if e.lane not in kit.voices:
            skipped.setdefault(e.lane, f"no voice in kit '{kit.name}'")
            continue
        by_lane.setdefault(e.lane, []).append(e)
    if lanes:
        for l in lanes:
            if l not in by_lane and l not in skipped:
                skipped[l] = "no hits in this song"
    if not by_lane:
        raise SongError("nothing to render: no drum lane has a voice in kit "
                        f"'{kit.name}'" + (f" (skipped: {', '.join(skipped)})" if skipped else ""))

    stem_dir = os.path.join(out_dir, "stems")
    build = os.path.join(out_dir, ".build")
    os.makedirs(stem_dir, exist_ok=True)
    os.makedirs(build, exist_ok=True)
    length = comp.length_time + tail
    seed_base = comp.title or "song"

    jobs = []
    for lane, evs in by_lane.items():
        score_path = os.path.join(build, f"{lane}.osc")
        wav_path = os.path.join(stem_dir, f"{lane}.wav")
        with open(score_path, "wb") as f:
            f.write(lane_score(evs, kit.voices[lane], kit.build_dir, length, f"{seed_base}/{lane}"))
        jobs.append((lane, score_path, wav_path))

    with ThreadPoolExecutor(max_workers=os.cpu_count() or 4) as ex:
        list(ex.map(lambda j: _scsynth(j[1], j[2], rate), jobs))

    stems, mix = [], None
    n = round(length * rate)
    for lane, _, wav_path in jobs:
        a, sr = wavio.read(wav_path)
        if sr != rate:
            raise SongError(f"{wav_path}: rendered at {sr} Hz, expected {rate}")
        a = a[:n]
        if len(a) < n:
            a = np.pad(a, ((0, n - len(a)), (0, 0)))
        wavio.write(wav_path, a, rate)          # trim scsynth's block padding
        mix = a.astype(np.float64) if mix is None else mix + a
        stems.append(Stem(lane, wav_path, len(by_lane[lane]), _db(float(np.abs(a).max()))))

    if lanes:   # partial render: don't overwrite the full mix
        mix_path = os.path.join(out_dir, f"drums-{'+'.join(sorted(by_lane))}.wav")
    else:
        mix_path = os.path.join(out_dir, "drums.wav")
        for f in os.listdir(stem_dir):          # stems of lanes the song no longer has
            if f.endswith(".wav") and f[:-4] not in by_lane:
                os.remove(os.path.join(stem_dir, f))
    wavio.write(mix_path, mix.astype(np.float32), rate)
    stems.sort(key=lambda s: list(kit.voices).index(s.lane))
    return DrumRender(mix_path, stems, skipped, _db(float(np.abs(mix).max())), length, rate)
