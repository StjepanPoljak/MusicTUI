"""`m rec`, `m play`, `m takes`."""

from __future__ import annotations

import datetime
import json
import math
import os
import shutil
import sys

from song import SongError

from . import plan
from .engine import Engine, default_ports, open_client

REPO = os.path.normpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", ".."))
LATENCY_FILE = os.path.join(REPO, "session", "latency.conf")
METER_CELLS = 6
METER_FLOOR = -48.0


def to_db(x: float) -> float:
    return 20 * math.log10(x) if x > 0 else -math.inf


def meter(peak: float) -> str:
    d = to_db(peak)
    lit = 0 if d <= METER_FLOOR else min(METER_CELLS, math.ceil((d - METER_FLOOR) / -METER_FLOOR * METER_CELLS))
    label = "CLIP" if peak >= 0.99 else (f"{d:4.0f}dB" if d > -99 else "  -∞dB")
    return "▮" * lit + "▯" * (METER_CELLS - lit) + " " + label


def fmt_mmss(frames: int, rate: int) -> str:
    s = max(frames, 0) / rate
    return f"{int(s // 60)}:{s % 60:04.1f}"


def _status_fn(pos: plan.Positions, start: plan.Start, rate: int, record: bool, total: int):
    def status(p: int, peak: float, st) -> str:
        song = start.file_start + p
        label, bb, cue = pos.at(song)
        if label == "count-in":
            beats = [i for i, (f, _) in enumerate(start.countin_beats) if f <= p]
            where = f"COUNT-IN {len(beats)}" if beats else "COUNT-IN"
        else:
            bpm = pos.bpm(label, song)
            where = label.upper() + (f"  bar {bb}" if bb else "") + (f"  {bpm:.0f}bpm" if bpm else "")
        mode = "\033[31m● REC\033[0m" if record else "▶ PLAY"
        s = f"{where}  {mode}  {fmt_mmss(p, rate)}/{fmt_mmss(total, rate)}"
        if record:
            s += f"  in: {meter(peak)}"
        if st.xruns:
            s += f"  xruns {st.xruns}"
        if cue:
            s += f'  "{cue}"'
        return s
    return status


def _prepare(comp, args, record: bool):
    render = plan.load_render(comp, args.song)
    start = plan.plan_start(render.markers, args.section, args.bar, args.preroll)
    click_db = None if args.no_click else args.click_db
    play = plan.backing(render, start, args.drums_db, click_db)
    return render, start, play


def cmd_play(comp, args) -> int:
    render, start, play = _prepare(comp, args, record=False)
    client = open_client("m_play")
    if client.samplerate != render.rate:
        client.close()
        raise SongError(f"JACK runs at {client.samplerate} Hz, the render is {render.rate} Hz — "
                        f"run: m render --rate {client.samplerate} {args.song}")
    ports = default_ports(client, 1, "none", record=False)
    eng = Engine(client, play, ports, None)
    print("playing — q, space or Enter stops", file=sys.stderr)
    eng.run(_status_fn(plan.Positions(render.markers), start, render.rate, False, len(play)))
    return 0


def cmd_rec(comp, args) -> int:
    render, start, play = _prepare(comp, args, record=True)
    client = open_client("m_rec")
    rate = client.samplerate
    if rate != render.rate:
        client.close()
        raise SongError(f"JACK runs at {rate} Hz, the render is {render.rate} Hz — "
                        f"run: m render --rate {rate} {args.song}")
    ports = default_ports(client, args.input_port, args.wet, record=True)
    sess = plan.session_settings()
    period = client.blocksize
    nperiods = int(sess["NPERIODS"]) if sess.get("NPERIODS", "").isdigit() else None
    lat, measured = plan.latency(LATENCY_FILE, rate, period, nperiods)

    num, tdir = plan.next_take_dir(args.song)
    where = f"{start.section} bar {start.bar}" if start.section else f"song bar {start.bar}"
    print(f"take {num:03d}: {where}, {args.preroll} bar(s) preroll"
          + (f" ({len(start.countin_beats)}-beat count-in)" if start.countin else ""), file=sys.stderr)
    print(f"  DI  {ports.di}" + (f"   wet {', '.join(ports.wet)}" if ports.wet
                                 else "   (no guitarix outputs found: DI only)"), file=sys.stderr)
    print(f"  input mode: {args.input or 'not set (--input pedal|clean)'}   latency {lat} frames"
          + ("" if measured else " (estimate — run: session/session latency)"), file=sys.stderr)
    print("  q, space or Enter stops; the take is kept either way", file=sys.stderr)

    try:
        eng = Engine(client, play, ports, tdir)
        positions = plan.Positions(render.markers)
        res = eng.run(_status_fn(positions, start, rate, True, len(play)))
    except BaseException:
        shutil.rmtree(tdir, ignore_errors=True)   # nothing recorded: don't leave an empty take
        raise

    meta = {
        "take": num,
        "created": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "song": os.path.relpath(os.path.abspath(args.song), tdir),
        "title": comp.title,
        "section": start.section,
        "bar": start.bar,
        "preroll_bars": args.preroll,
        "input": args.input,
        "tone": args.tone,
        "note": args.note,
        "rate": rate,
        "frames": res.frames,
        "file_start_sample": start.file_start,
        "punch_sample": start.punch,
        "latency_frames": lat,
        "latency_measured": measured,
        "files": {"di": "di.wav", "wet": "wet.wav" if ports.wet else None},
        "ports": {"di": ports.di, "wet": ports.wet},
        "jack": {"period": period, "nperiods": nperiods},
        "xruns": res.xruns,
        "xrun_frames": res.xrun_frames,
        "overflows": res.overflows,
        "peak_db": round(to_db(res.peak), 1) if res.peak > 0 else None,
        "stopped_by": res.stopped_by,
        "render_markers_sha1": render.markers_sha1,
    }
    with open(os.path.join(tdir, "take.json"), "w") as f:
        json.dump(meta, f, indent=1)
        f.write("\n")

    print(f"take {num:03d} saved: {fmt_mmss(res.frames, rate)}  peak "
          f"{'-∞' if res.peak <= 0 else f'{to_db(res.peak):.1f}'} dBFS  -> {os.path.relpath(tdir)}")
    if res.stopped_by == "jack":
        print(f"warning: JACK went away during the take ({eng.st.shutdown}); "
              "what was captured until then is saved")
    if res.xruns:
        print(f"warning: {res.xruns} xrun(s) during the take — listen for clicks at:")
        for f in res.xrun_frames:
            label, bb, _ = positions.at(start.file_start + f - lat)
            print(f"  {fmt_mmss(f, rate)} in the take ({label}" + (f" bar {bb}" if bb else "") + ")")
    if res.overflows:
        print(f"warning: the disk writer fell behind {res.overflows} time(s): the take has gaps")
    if res.peak >= 0.99:
        print("warning: the input clipped — turn the Scarlett gain down")
    elif res.frames and res.peak < 10 ** (-60 / 20):
        print(f"warning: no signal on {ports.di} — check the cable, the input and the gain")
    return 0


def cmd_takes(args) -> int:
    takes = plan.list_takes(args.song)
    if not takes:
        print("no takes yet")
        return 0
    rows = [("take", "section", "bar", "length", "input", "peak", "xruns", "created", "note")]
    for t in takes:
        rows.append((f"{t['take']:03d}", t.get("section") or "-", str(t.get("bar", "")),
                     fmt_mmss(t.get("frames", 0), t.get("rate", 48000)), t.get("input") or "-",
                     "-" if t.get("peak_db") is None else f"{t['peak_db']:.0f}dB",
                     str(t.get("xruns", 0)), (t.get("created") or "")[:16].replace("T", " "),
                     t.get("note") or ""))
    widths = [max(len(r[c]) for r in rows) for c in range(len(rows[0]))]
    for r in rows:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip())
    return 0
