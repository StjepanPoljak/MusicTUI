"""Compiler: SongDef -> Compiled (timed events, tempo map, markers)."""

from __future__ import annotations

import math
from collections import Counter
from fractions import Fraction
from functools import reduce

from .model import (Compiled, Event, Marker, Meter, Pattern, SectionDef,
                    SectionInstance, Segment, SongDef)
from .parser import DEFAULT_METER
from .tempo import seg_duration, seg_time

BIG_SECTION_BARS = 64


def _lcm(a: Fraction, b: Fraction) -> Fraction:
    return Fraction(math.lcm(a.numerator, b.numerator), math.gcd(a.denominator, b.denominator))


def _fmt(x: Fraction) -> str:
    return str(x.numerator) if x.denominator == 1 else f"{float(x):.2f}"


def _pattern_events(p: Pattern, start: Fraction, end: Fraction, layer: str, mutes: set[str]):
    """Loop pattern p from `start`, cut at `end`. Yields raw tuples without time."""
    sb = p.step_beats
    hits = []  # (step index within pattern, lane, step, duration in steps)
    for lane in p.lanes.values():
        if lane.name in mutes:
            continue
        n = len(lane.steps)
        for idx, st in enumerate(lane.steps):
            if st is None or st.kind == "hold":
                continue
            dur = 1
            if st.kind == "note":
                while (idx + dur < n and lane.steps[idx + dur] is not None
                       and lane.steps[idx + dur].kind == "hold"):
                    dur += 1
            for rep in range(p.length_steps // n):
                hits.append((rep * n + idx, lane.name, st, dur))

    out = []
    base = start
    while base < end:
        for i, lname, st, dur in hits:
            b = base + i * sb
            if b >= end:
                continue
            if st.kind == "roll":
                out.append((b, lname, "roll", st.velocity, None, None, layer))
                if b + sb / 2 < end:
                    out.append((b + sb / 2, lname, "roll", st.velocity, None, None, layer))
            elif st.kind == "note":
                out.append((b, lname, "note", st.velocity, st.pitch, min(dur * sb, end - b), layer))
            else:
                out.append((b, lname, st.kind, st.velocity, None, None, layer))
        base += p.length_beats
    return out


def _section_length(song: SongDef, sd: SectionDef, bar_beats: Fraction) -> Fraction:
    pats = song.patterns
    ln = sd.length
    if ln.kind == "beats":
        return ln.amount
    if ln.kind == "bars":
        if ln.of:
            layer = next(l for l in sd.layers if l.name == ln.of)
            return ln.amount * pats[layer.pattern].meter.bar_beats
        return ln.amount * bar_beats
    return reduce(_lcm, [pats[l.pattern].length_beats for l in sd.layers])


def _instance(song: SongDef, sd: SectionDef, label: str, start: Fraction, start_time: float,
              out: Compiled, first: bool) -> SectionInstance:
    pats = song.patterns
    count_layer = next(l for l in sd.layers if l.name == sd.count)
    if count_layer.pattern is not None:
        meter: Meter = pats[count_layer.pattern].meter
    else:
        meter = sd.meter or song.meter or DEFAULT_METER
    bar_beats = meter.bar_beats
    length = _section_length(song, sd, bar_beats)
    end = start + length
    tempo = sd.tempo or (song.tempo, song.tempo)

    seg = Segment(start, end, tempo[0], tempo[1], start_time)
    inst = SectionInstance(
        name=sd.name, label=label, start_beat=start, end_beat=end,
        start_time=start_time, end_time=start_time + seg_duration(seg),
        meter=meter, tempo=tempo,
        layers=tuple((l.name, l.pattern) for l in sd.layers),
        count=sd.count, cue=sd.cue)
    out.sections.append(inst)
    out.tempo_map.append(seg)

    if first:
        bars = length / bar_beats
        if bars.denominator != 1:
            out.warnings.append(f"{sd.loc}: section '{sd.name}' is {_fmt(bars)} bars of {meter}; "
                                "the last bar is cut short")
        if bars > BIG_SECTION_BARS:
            out.warnings.append(f"{sd.loc}: section '{sd.name}' is {_fmt(bars)} bars long")

    # layers
    section_mutes = set(sd.mutes)
    raw = []
    for layer in sd.layers:
        if layer.pattern is not None:
            raw += _pattern_events(pats[layer.pattern], start, end, layer.name,
                                   section_mutes | set(layer.mutes))

    # fills: each ends on its target bar line and replaces the counting layer meanwhile
    total_bars = int(length // bar_beats)
    targets = {}
    for f in sd.fills:
        bars = (list(range(f.every, total_bars + 1, f.every)) if f.every
                else ([total_bars] if total_bars else []))
        if not bars and first:
            out.warnings.append(f"{f.loc}: fill '{f.pattern}' never plays "
                                f"(section '{sd.name}' has {total_bars} full bars)")
        for b in bars:
            if b in targets:
                raise f.loc.err(f"fills '{targets[b].pattern}' and '{f.pattern}' both target "
                                f"bar {b} of section '{sd.name}'")
            targets[b] = f
    for b, f in sorted(targets.items()):
        fp = pats[f.pattern]
        bar_end = start + b * bar_beats
        fill_start = bar_end - fp.length_beats
        if fill_start < start:
            raise f.loc.err(f"fill '{f.pattern}' is {_fmt(fp.length_beats)} beats long and doesn't fit "
                            f"before the end of bar {b} of section '{sd.name}'")
        raw = [e for e in raw if not (e[6] == sd.count and fill_start <= e[0] < bar_end)]
        raw += _pattern_events(fp, fill_start, bar_end, sd.count, section_mutes)

    def t(beat: Fraction) -> float:
        return start_time + seg_time(seg, beat)

    out.events += [Event(b, t(b), lane, kind, vel, pitch, dur, layer, label)
                   for b, lane, kind, vel, pitch, dur, layer in raw]

    # markers: one per 1/D note of the counting layer's meter
    unit = Fraction(4, meter.den)
    j = 0
    while start + j * unit < end:
        b = start + j * unit
        out.markers.append(Marker(b, t(b), label, j // meter.num + 1, j % meter.num + 1))
        j += 1
    return inst


def compile_song(song: SongDef) -> Compiled:
    out = Compiled(title=song.title, kit=song.kit, warnings=list(song.warnings))
    beat, time = Fraction(0), 0.0
    seen: Counter[str] = Counter()
    for name, _ in song.arrange:
        seen[name] += 1
        label = name if seen[name] == 1 else f"{name}#{seen[name]}"
        inst = _instance(song, song.sections[name], label, beat, time, out, first=seen[name] == 1)
        beat, time = inst.end_beat, inst.end_time
    out.length_beats, out.length_time = beat, time
    out.events.sort(key=lambda e: (e.beat, e.layer, e.lane))
    return out
