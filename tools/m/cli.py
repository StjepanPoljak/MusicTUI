"""The `m` command line."""

from __future__ import annotations

import argparse
import os
import sys
from fractions import Fraction

from song import SongError, compile_song, load

NOTE_NAMES = "C C# D D# E F F# G G# A A# B".split()


def fmt_time(s: float) -> str:
    m, s = divmod(s, 60)
    return f"{int(m)}:{s:05.2f}"


def fmt_frac(x: Fraction) -> str:
    return str(x.numerator) if x.denominator == 1 else f"{float(x):.2f}"


def fmt_tempo(t: tuple[float, float]) -> str:
    a, b = (f"{v:g}" for v in t)
    return a if t[0] == t[1] else f"{a}->{b}"


def note_name(midi: int) -> str:
    return f"{NOTE_NAMES[midi % 12]}{midi // 12 - 1}"


def position(inst, beat: Fraction) -> str:
    """bar.beat (beats in 1/D notes of the counting meter), with a fraction if off-beat."""
    rel = beat - inst.start_beat
    bar = int(rel // inst.bar_beats) + 1
    q = (rel - (bar - 1) * inst.bar_beats) / Fraction(4, inst.meter.den)
    whole = int(q)
    s = f"{bar}.{whole + 1}"
    if q != whole:
        s += f"+{q - whole}"
    return s


def layers_desc(inst) -> str:
    if len(inst.layers) == 1:
        return inst.layers[0][1] or "-"
    return " ".join(f"{n}={p}" + ("*" if n == inst.count else "") for n, p in inst.layers)


def cmd_check(comp) -> None:
    head = comp.title or "(untitled)"
    if comp.kit:
        head += f"   kit {comp.kit}"
    print(head)
    rows = [("#", "section", "bars", "meter", "tempo", "start", "length", "patterns")]
    for i, s in enumerate(comp.sections, 1):
        rows.append((str(i), s.label, fmt_frac(s.bars), str(s.meter), fmt_tempo(s.tempo),
                     fmt_time(s.start_time), fmt_time(s.end_time - s.start_time), layers_desc(s)))
    widths = [max(len(r[c]) for r in rows) for c in range(len(rows[0]) - 1)]
    right = {0, 2}
    for r in rows:
        cells = [r[c].rjust(widths[c]) if c in right else r[c].ljust(widths[c])
                 for c in range(len(widths))]
        print("  " + "  ".join(cells) + "  " + r[-1])
    print(f"total {fmt_time(comp.length_time)}   {len(comp.sections)} sections, "
          f"{len(comp.events)} events")
    if any(len(s.layers) > 1 for s in comp.sections):
        print("(* = counting layer)")
    for w in comp.warnings:
        print(f"warning: {w}")


def cmd_events(comp, section: str | None, lane: str | None) -> None:
    insts = {s.label: s for s in comp.sections}
    print(f"{'time':>9}  {'section':<12} {'pos':<10} {'layer':<8} {'lane':<8} {'kind':<5} "
          f"{'vel':>4}  {'note':<4} dur")
    for e in comp.events:
        inst = insts[e.section]
        if section and section not in (inst.name, inst.label):
            continue
        if lane and e.lane != lane:
            continue
        note = note_name(e.pitch) if e.pitch is not None else ""
        dur = str(e.duration) if e.duration is not None else ""
        print(f"{fmt_time(e.time):>9}  {e.section:<12} {position(inst, e.beat):<10} {e.layer:<8} "
              f"{e.lane:<8} {e.kind:<5} {e.velocity:>4.2f}  {note:<4} {dur}")


def cmd_render(comp, args) -> None:
    from render import build_synthdefs, load_kit, render_click, render_drums

    name = args.kit or comp.kit
    if not name:
        name = "industrial"
        print("no kit in the song, using 'industrial'")
    kit = load_kit(name)
    if build_synthdefs(kit, force=args.rebuild):
        print(f"built SynthDefs: {os.path.relpath(kit.build_dir)}")
    out_dir = args.out or os.path.join(os.path.dirname(os.path.abspath(args.song)), "render")
    lanes = [l for a in args.lane or [] for l in a.split(",") if l]
    r = render_drums(comp, kit, out_dir, rate=args.rate, lanes=lanes or None)

    print(f"{comp.title or '(untitled)'}   kit {kit.name}   {r.rate} Hz   "
          f"{fmt_time(r.length)} (incl. tail)")
    for s in r.stems:
        print(f"  {s.lane:<8} {s.hits:>5} hits   peak {s.peak_db:6.1f} dBFS   {os.path.relpath(s.path)}")
    for lane, why in r.skipped.items():
        print(f"  {lane:<8} skipped: {why}")
    print(f"  {'drums':<8} {'':>5}        peak {r.peak_db:6.1f} dBFS   {os.path.relpath(r.mix_path)}")
    c = render_click(comp, out_dir, r.rate, r.length)
    print(f"  {'click':<8} {c.beats:>5} beats  {c.bars} bars        {os.path.relpath(c.click_path)}")
    print(f"  {'markers':<8} {'':>5}        {'':>17}  {os.path.relpath(c.markers_path)}")
    if r.peak_db > 0:
        print(f"warning: drums.wav peaks above 0 dBFS (+{r.peak_db:.1f} dB). The file is float, "
              "so nothing is clipped yet, but lower the lane gains in the kit before playback.")
    for w in comp.warnings:
        print(f"warning: {w}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="m", description="Terminal metal pipeline.")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")
    c = sub.add_parser("check", help="parse a song and print its arrangement")
    c.add_argument("song")
    e = sub.add_parser("events", help="list the song's events")
    e.add_argument("song")
    e.add_argument("--section", help="only this section (name, or label like verse#2)")
    e.add_argument("--lane", help="only this lane")
    r = sub.add_parser("render", help="render drums (SuperCollider NRT), click track and markers")
    r.add_argument("song")
    r.add_argument("--kit", help="kit name (kits/NAME.kit); default: the song's kit")
    r.add_argument("--lane", action="append", metavar="LANE[,LANE]", help="only these lanes")
    r.add_argument("--rate", type=int, default=48000, help="sample rate (default 48000)")
    r.add_argument("--out", help="output directory (default: render/ next to the song)")
    r.add_argument("--rebuild", action="store_true", help="recompile the kit's SynthDefs")
    def playback_args(p):
        p.add_argument("song")
        p.add_argument("--section", help="start at this section (name, or label like verse#2)")
        p.add_argument("--bar", type=int, default=1, help="bar within the section (default 1)")
        p.add_argument("--preroll", type=int, default=1, metavar="BARS",
                       help="bars played before the start point (default 1)")
        p.add_argument("--no-click", action="store_true", help="drums only (count-in still clicks)")
        p.add_argument("--click-db", type=float, default=-8.0, help="click level (default -8)")
        p.add_argument("--drums-db", type=float, default=0.0, help="drums level (default 0)")

    pl = sub.add_parser("play", help="play the backing from a section (needs `session up`)")
    playback_args(pl)
    rc = sub.add_parser("rec", help="record a take over the backing (needs `session up`)")
    playback_args(rc)
    rc.add_argument("--input", choices=["pedal", "clean"], help="what's plugged into the Scarlett")
    rc.add_argument("--in", dest="input_port", type=int, default=1, metavar="N",
                    help="Scarlett input for the DI (default 1)")
    rc.add_argument("--wet", help="ports to record as wet, comma-separated, or 'none' "
                                  "(default: guitarix gx_head_fx outputs if running)")
    rc.add_argument("--tone", help="tone name, stored with the take")
    rc.add_argument("--note", help="free text, stored with the take")
    tk = sub.add_parser("takes", help="list the song's takes")
    tk.add_argument("song")
    sub.add_parser("tui", help="interactive terminal interface")
    args = ap.parse_args(argv)
    if args.cmd == "takes":
        from rec.commands import cmd_takes
        return cmd_takes(args)
    if args.cmd == "tui":
        from tui import cli as tui_cli
        return tui_cli()

    try:
        comp = compile_song(load(args.song))
    except SongError as err:
        print(f"m: {err}", file=sys.stderr)
        return 1
    try:
        if args.cmd == "check":
            cmd_check(comp)
        elif args.cmd == "events":
            cmd_events(comp, args.section, args.lane)
        elif args.cmd == "render":
            cmd_render(comp, args)
        elif args.cmd in ("play", "rec"):
            from rec.commands import cmd_play, cmd_rec
            return (cmd_rec if args.cmd == "rec" else cmd_play)(comp, args)
    except SongError as err:
        print(f"m: {err}", file=sys.stderr)
        return 1
    except BrokenPipeError:   # e.g. `m events song.txt | head`
        sys.stderr.close()
    return 0
