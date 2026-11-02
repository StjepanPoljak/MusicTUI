"""Click track and markers, straight from the compiler's markers (one per beat of the
counting layer's meter, so a 7/8 section clicks eighths).

click.wav: three sounds — section start, other downbeats, other beats.
markers.json: sections, bars/beats with times and sample positions, tempo map;
what the recorder uses for punch-in and the status line.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass

import numpy as np

from song import Compiled

from . import wavio

# (frequency Hz, amplitude) per kind of beat
SOUNDS = {
    "section": (2000.0, 0.9),
    "downbeat": (1500.0, 0.7),
    "beat": (1000.0, 0.4),
}
CLICK_LEN = 0.035     # seconds
CLICK_DECAY = 0.006   # exponential time constant, seconds


@dataclass
class ClickRender:
    click_path: str
    markers_path: str
    beats: int
    bars: int


def beat_kind(m) -> str:
    if m.bar == 1 and m.beat_in_bar == 1:
        return "section"
    return "downbeat" if m.beat_in_bar == 1 else "beat"


def _blips(rate: int) -> dict[str, np.ndarray]:
    t = np.arange(round(CLICK_LEN * rate)) / rate
    env = np.exp(-t / CLICK_DECAY)
    env[-32:] *= np.linspace(1, 0, 32)          # no step at the end
    return {k: (a * env * np.sin(2 * np.pi * f * t)).astype(np.float32)
            for k, (f, a) in SOUNDS.items()}


def click_audio(comp: Compiled, rate: int, length: float) -> np.ndarray:
    n = round(length * rate)
    out = np.zeros(n, np.float32)
    blips = _blips(rate)
    for m in comp.markers:
        b = blips[beat_kind(m)]
        s = round(m.time * rate)
        e = min(s + len(b), n)
        if s < n:
            out[s:e] += b[: e - s]
    return out


def markers_doc(comp: Compiled, rate: int, length: float) -> dict:
    def smp(t: float) -> int:
        return round(t * rate)

    bars = []
    for m in comp.markers:
        if m.beat_in_bar == 1:
            bars.append({"section": m.section, "bar": m.bar,
                         "time": m.time, "sample": smp(m.time)})
    return {
        "version": 1,
        "title": comp.title,
        "rate": rate,
        "length": length,                      # seconds, incl. render tail
        "length_samples": smp(length),
        "song_end": comp.length_time,          # last beat of the arrangement ends here
        "sections": [{
            "label": s.label, "name": s.name,
            "start": s.start_time, "end": s.end_time,
            "start_sample": smp(s.start_time), "end_sample": smp(s.end_time),
            "bars": float(s.bars), "meter": str(s.meter),
            "tempo": list(s.tempo), "count": s.count, "cue": s.cue,
        } for s in comp.sections],
        "bars": bars,
        "beats": [{"section": m.section, "bar": m.bar, "beat": m.beat_in_bar,
                   "time": m.time, "sample": smp(m.time)} for m in comp.markers],
        "tempo_map": [{"start_beat": float(g.start_beat), "end_beat": float(g.end_beat),
                       "bpm_start": g.bpm_start, "bpm_end": g.bpm_end,
                       "start_time": g.start_time} for g in comp.tempo_map],
    }


def render_click(comp: Compiled, out_dir: str, rate: int, length: float) -> ClickRender:
    os.makedirs(out_dir, exist_ok=True)
    click = click_audio(comp, rate, length)
    click_path = os.path.join(out_dir, "click.wav")
    wavio.write(click_path, np.stack([click, click], axis=1), rate)
    doc = markers_doc(comp, rate, length)
    markers_path = os.path.join(out_dir, "markers.json")
    with open(markers_path, "w") as f:
        json.dump(doc, f, indent=1)
        f.write("\n")
    return ClickRender(click_path, markers_path, len(doc["beats"]), len(doc["bars"]))
