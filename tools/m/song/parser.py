"""Song file parser: text -> SongDef. See docs/song-format.md."""

from __future__ import annotations

import difflib
import os
import re
from fractions import Fraction

from .model import (Fill, Lane, LayerDef, Length, Loc, Meter, Pattern,
                    SectionDef, SongDef, SongError, Step)

NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*\Z")
TOKEN_RE = re.compile(r'"[^"]*"|\S+')
NOTE_RE = re.compile(r"([A-G])([#b]?)(-?\d)(!?)\Z")
NUM_RE = re.compile(r"\d+(?:\.\d+)?\Z")
RAMP_RE = re.compile(r"(\d+(?:\.\d+)?)->(\d+(?:\.\d+)?)\Z")
ARRANGE_RE = re.compile(r"([A-Za-z][A-Za-z0-9_]*)(?:\*(\d+))?\Z")

PITCH_CLASS = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
ACCIDENTAL = {"#": 1, "b": -1, "": 0}
DRUM_STEPS = {
    "x": Step("hit", 0.8),
    "X": Step("hit", 1.0),
    "g": Step("hit", 0.35),
    "f": Step("flam", 0.8),
    "r": Step("roll", 0.7),
    **{str(n): Step("hit", round(n / 9, 4)) for n in range(1, 10)},
}
HOLD = Step("hold")
DENOMINATORS = (1, 2, 4, 8, 16, 32)
GRIDS = (4, 8, 12, 16, 24, 32, 48, 64)
LENGTH_UNITS = {"bar": "bars", "bars": "bars", "beat": "beats", "beats": "beats"}
SETTINGS = ("song", "tempo", "meter", "grid", "kit")
TOP_KEYWORDS = SETTINGS + ("use", "pattern", "section", "arrange")
SECTION_OPTIONS = ("length", "realign", "tempo", "meter", "fill", "mute", "cue")

DEFAULT_METER = Meter(4, 4)
DEFAULT_GRID = 16


def suggest(name: str, options) -> str:
    m = difflib.get_close_matches(name, list(options), n=1)
    return f" (did you mean '{m[0]}'?)" if m else ""


def strip_comment(line: str) -> str:
    """'#' starts a comment at line start or after whitespace, outside quotes (so F#1 is safe)."""
    in_quote = False
    for i, c in enumerate(line):
        if c == '"':
            in_quote = not in_quote
        elif c == "#" and not in_quote and (i == 0 or line[i - 1].isspace()):
            return line[:i]
    return line


class _Cursor:
    """Walks the tokens of one line."""

    def __init__(self, toks: list[str], loc: Loc):
        self.toks, self.k, self.loc = toks, 0, loc

    def more(self) -> bool:
        return self.k < len(self.toks)

    def peek(self) -> str | None:
        return self.toks[self.k] if self.k < len(self.toks) else None

    def next(self, expected: str = "more") -> str:
        if self.k >= len(self.toks):
            raise self.loc.err(f"expected {expected}")
        tok = self.toks[self.k]
        self.k += 1
        return tok


def parse_name(s: str, what: str, loc: Loc) -> str:
    if not NAME_RE.match(s):
        raise loc.err(f"invalid {what} name '{s}' (letters, digits and _, starting with a letter)")
    return s


def parse_meter(s: str, loc: Loc) -> Meter:
    m = re.fullmatch(r"(\d+)/(\d+)", s)
    if not m:
        raise loc.err(f"invalid meter '{s}' (write it like 7/8)")
    num, den = int(m[1]), int(m[2])
    if num < 1 or den not in DENOMINATORS:
        raise loc.err(f"invalid meter '{s}' (the bottom number must be 1, 2, 4, 8, 16 or 32)")
    return Meter(num, den)


def parse_grid(s: str, loc: Loc) -> int:
    if not s.isdigit() or int(s) < 1:
        raise loc.err(f"invalid grid '{s}' (steps per whole note, e.g. 8, 12, 16)")
    return int(s)


def parse_bpm(s: str, loc: Loc) -> float:
    if not NUM_RE.match(s) or not 0 < float(s) <= 999:
        raise loc.err(f"invalid tempo '{s}'")
    return float(s)


def parse_lane_list(s: str, loc: Loc) -> list[str]:
    return [parse_name(x, "lane", loc) for x in s.split(",")]


def unquote(s: str, loc: Loc, what: str) -> str:
    if len(s) < 2 or s[0] != '"' or s[-1] != '"':
        raise loc.err(f"{what} must be in double quotes")
    return s[1:-1]


def _read(path: str, loc: Loc | None) -> str:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError as e:
        msg = f"cannot read {path}: {e.strerror}"
        raise loc.err(msg) if loc else SongError(msg)


class Parser:
    def __init__(self):
        self.song = SongDef()
        self._set_at: dict[str, Loc] = {}
        self._used: set[str] = set()

    # --- entry points ---

    def parse_file(self, path: str) -> SongDef:
        self.song.file = path
        self._parse(_read(path, None), path, library=False)
        return self._finish()

    def parse_text(self, text: str, file: str = "<text>") -> SongDef:
        self.song.file = file
        self._parse(text, file, library=False)
        return self._finish()

    # --- lines and blocks ---

    @staticmethod
    def _lines(text: str, file: str):
        out = []
        for n, raw in enumerate(text.splitlines(), 1):
            body = strip_comment(raw).rstrip()
            if not body.strip():
                continue
            loc = Loc(file, n)
            if body.count('"') % 2:
                raise loc.err("unterminated string")
            stripped = body.lstrip()
            out.append((loc, body[: len(body) - len(stripped)], TOKEN_RE.findall(stripped)))
        return out

    def _parse(self, text: str, file: str, library: bool) -> None:
        lines = self._lines(text, file)
        i = 0
        while i < len(lines):
            loc, indent, toks = lines[i]
            if indent:
                raise loc.err("indented line outside a pattern or section block")
            j = i + 1
            while j < len(lines) and lines[j][1]:
                j += 1
            body = lines[i + 1:j]
            for bloc, bind, _ in body:
                if bind != body[0][1]:
                    raise bloc.err("inconsistent indentation in this block")
            kw = toks[0]
            if library and kw != "pattern":
                raise loc.err(f"a used file may only contain patterns, found '{kw}'")
            if kw == "pattern":
                self._pattern(toks, body, loc, library)
            elif kw == "section":
                self._section(toks, body, loc)
            else:
                if body:
                    raise body[0][0].err(f"'{kw}' does not take an indented block")
                if kw == "arrange":
                    self._arrange(toks, loc)
                elif kw == "use":
                    self._use(toks, loc)
                else:
                    self._settings(toks, loc)
            i = j

    # --- top-level statements ---

    def _settings(self, toks: list[str], loc: Loc) -> None:
        c = _Cursor(toks, loc)
        s = self.song
        while c.more():
            kw = c.next()
            if kw not in SETTINGS:
                raise loc.err(f"unknown statement '{kw}'" + suggest(kw, TOP_KEYWORDS))
            if kw in self._set_at:
                raise loc.err(f"'{kw}' is already set at {self._set_at[kw]}")
            self._set_at[kw] = loc
            if kw == "song":
                s.title = unquote(c.next("a quoted title after 'song'"), loc, "the title")
            elif kw == "tempo":
                s.tempo = parse_bpm(c.next("a BPM value after 'tempo'"), loc)
            elif kw == "meter":
                s.meter = parse_meter(c.next("a meter after 'meter'"), loc)
            elif kw == "grid":
                s.grid = parse_grid(c.next("a number after 'grid'"), loc)
            elif kw == "kit":
                s.kit = parse_name(c.next("a kit name after 'kit'"), "kit", loc)

    def _use(self, toks: list[str], loc: Loc) -> None:
        if len(toks) != 2:
            raise loc.err('write: use "PATH"')
        rel = unquote(toks[1], loc, "the path")
        path = os.path.normpath(os.path.join(os.path.dirname(loc.file), rel))
        key = os.path.realpath(path)
        if key in self._used:
            return
        self._used.add(key)
        self._parse(_read(path, loc), path, library=True)

    def _arrange(self, toks: list[str], loc: Loc) -> None:
        if len(toks) == 1:
            raise loc.err("'arrange' needs section names")
        for tok in toks[1:]:
            m = ARRANGE_RE.match(tok)
            if not m or (m[2] is not None and int(m[2]) < 1):
                raise loc.err(f"invalid arrange entry '{tok}' (write NAME or NAME*N)")
            self.song.arrange += [(m[1], loc)] * int(m[2] or 1)

    # --- patterns ---

    def _pattern(self, toks: list[str], body, loc: Loc, library: bool = False) -> None:
        c = _Cursor(toks, loc)
        c.next()
        name = parse_name(c.next("a pattern name after 'pattern'"), "pattern", loc)
        if name in self.song.patterns:
            raise loc.err(f"pattern '{name}' is already defined at {self.song.patterns[name].loc}")
        meter = grid = None
        while c.more():
            kw = c.next()
            if kw == "meter":
                meter = parse_meter(c.next("a meter after 'meter'"), loc)
            elif kw == "grid":
                grid = parse_grid(c.next("a number after 'grid'"), loc)
            else:
                raise loc.err(f"unexpected '{kw}' in pattern header (only 'meter' and 'grid' go here)")
        if library and grid is None:
            # A shared pattern means the same in every song: its steps don't follow
            # the grid of whichever song happens to use it.
            grid = DEFAULT_GRID
        if not body:
            raise loc.err(f"pattern '{name}' has no lanes")
        lanes: dict[str, Lane] = {}
        for bloc, _, bt in body:
            head, rest = bt[0], bt[1:]
            is_note = head.endswith(":")
            lname = head[:-1] if is_note else head
            if ":" in lname:
                raise bloc.err(f"put a space after the colon: '{lname.split(':')[0]}: ...'")
            parse_name(lname, "lane", bloc)
            if lname in lanes:
                raise bloc.err(f"lane '{lname}' appears twice in pattern '{name}'")
            if not rest:
                raise bloc.err(f"lane '{lname}' has no steps")
            steps, marks = (self._note_steps if is_note else self._drum_steps)(lname, rest, bloc)
            lanes[lname] = Lane(lname, is_note, steps, marks, bloc)
        self.song.patterns[name] = Pattern(name, loc, meter, grid, lanes)

    @staticmethod
    def _drum_steps(lane: str, tokens: list[str], loc: Loc):
        steps, marks = [], []
        for tok in tokens:
            for ch in tok:
                if ch == "|":
                    marks.append(len(steps))
                elif ch == ".":
                    steps.append(None)
                elif ch in DRUM_STEPS:
                    steps.append(DRUM_STEPS[ch])
                else:
                    hint = (f"; for notes write '{lane}:'"
                            if any(NOTE_RE.match(t) for t in tokens) else "")
                    raise loc.err(f"lane '{lane}': unknown step '{ch}' (use . x X g f r 1-9){hint}")
        return steps, marks

    @staticmethod
    def _note_steps(lane: str, tokens: list[str], loc: Loc):
        steps, marks = [], []
        for tok in tokens:
            if tok == "|":
                marks.append(len(steps))
            elif tok == ".":
                steps.append(None)
            elif tok == "-":
                if not steps or steps[-1] is None:
                    raise loc.err(f"lane '{lane}': '-' at step {len(steps) + 1} has no note to hold")
                steps.append(HOLD)
            else:
                m = NOTE_RE.match(tok)
                if not m:
                    raise loc.err(f"lane '{lane}': '{tok}' is not a note "
                                  "(write E1, F#2, Bb0, E1! for accent, - to hold, . for rest)")
                letter, acc, octave, accent = m.groups()
                midi = (int(octave) + 1) * 12 + PITCH_CLASS[letter] + ACCIDENTAL[acc]
                if not 0 <= midi <= 127:
                    raise loc.err(f"lane '{lane}': note '{tok}' is out of MIDI range")
                steps.append(Step("note", 1.0 if accent else 0.8, midi))
        return steps, marks

    # --- sections ---

    def _section(self, toks: list[str], body, loc: Loc) -> None:
        c = _Cursor(toks, loc)
        c.next()
        name = parse_name(c.next("a section name after 'section'"), "section", loc)
        if name in self.song.sections:
            raise loc.err(f"section '{name}' is already defined at {self.song.sections[name].loc}")
        sd = SectionDef(name=name, loc=loc)
        unset = object()
        pattern = unset

        def set_length(length: Length) -> None:
            if sd.length is not None:
                raise loc.err("the length is given twice")
            sd.length = length

        while c.more():
            kw = c.next()
            if kw == "length":
                kw = c.next("'N bars', 'N beats' or 'realign' after 'length'")
                if kw != "realign" and not NUM_RE.match(kw):
                    raise loc.err(f"expected 'N bars', 'N beats' or 'realign' after 'length', got '{kw}'")
            if kw == "realign":
                set_length(Length("realign"))
            elif NUM_RE.match(kw):
                unit = c.next(f"'bars' or 'beats' after {kw}")
                if unit not in LENGTH_UNITS:
                    raise loc.err(f"expected 'bars' or 'beats' after {kw}, got '{unit}'")
                unit = LENGTH_UNITS[unit]
                amount = Fraction(kw)
                if amount <= 0 or (unit == "bars" and amount.denominator != 1):
                    raise loc.err(f"invalid length '{kw} {unit}' (bars must be a positive whole number)")
                of = None
                if unit == "bars" and c.peek() == "of":
                    c.next()
                    of = parse_name(c.next("a layer name after 'of'"), "layer", loc)
                set_length(Length(unit, amount, of))
            elif kw == "tempo":
                if sd.tempo is not None:
                    raise loc.err("'tempo' is given twice")
                sd.tempo = self._tempo(c, loc)
            elif kw == "meter":
                if sd.meter is not None:
                    raise loc.err("'meter' is given twice")
                sd.meter = parse_meter(c.next("a meter after 'meter'"), loc)
            elif kw == "fill":
                fname = parse_name(c.next("a pattern name after 'fill'"), "pattern", loc)
                mode = c.next("'every N' or 'last' after the fill name")
                if mode == "every":
                    n = c.next("a number after 'every'")
                    if not n.isdigit() or int(n) < 1:
                        raise loc.err(f"invalid fill interval '{n}'")
                    sd.fills.append(Fill(fname, int(n), loc))
                elif mode == "last":
                    sd.fills.append(Fill(fname, None, loc))
                else:
                    raise loc.err(f"expected 'every N' or 'last' after 'fill {fname}', got '{mode}'")
            elif kw == "mute":
                sd.mutes += parse_lane_list(c.next("lane names after 'mute'"), loc)
            elif kw == "cue":
                if sd.cue is not None:
                    raise loc.err("'cue' is given twice")
                sd.cue = unquote(c.next("a quoted text after 'cue'"), loc, "the cue")
            elif pattern is unset:
                pattern = None if kw == "-" else parse_name(kw, "pattern", loc)
            else:
                raise loc.err(f"unexpected '{kw}' in section header" + suggest(kw, SECTION_OPTIONS))

        if body and pattern is not unset:
            raise body[0][0].err(f"section '{name}' names a pattern on its header line, "
                                 "so it can't also have layer lines")
        if not body:
            if pattern is unset:
                raise loc.err(f"section '{name}' has no pattern (write '-' for silence, or add layer lines)")
            sd.layers = [LayerDef("main", pattern, (), loc)]
            sd.silent = pattern is None
            if sd.length is not None and sd.length.of:
                raise loc.err("'bars of LAYER' only works in sections with layer lines")
        else:
            count_loc = None
            for bloc, _, bt in body:
                kw = bt[0]
                if kw == "layer":
                    if len(bt) < 3:
                        raise bloc.err("write: layer NAME PATTERN [mute LANE,...]")
                    lname = parse_name(bt[1], "layer", bloc)
                    if bt[2] == "-":
                        raise bloc.err("a layer needs a pattern; leave the layer out for silence")
                    pname = parse_name(bt[2], "pattern", bloc)
                    rest = bt[3:]
                    mutes: list[str] = []
                    if rest:
                        if rest[0] != "mute" or len(rest) != 2:
                            raise bloc.err("write: layer NAME PATTERN [mute LANE,...]")
                        mutes = parse_lane_list(rest[1], bloc)
                    if any(l.name == lname for l in sd.layers):
                        raise bloc.err(f"layer '{lname}' appears twice in section '{name}'")
                    sd.layers.append(LayerDef(lname, pname, tuple(mutes), bloc))
                elif kw == "count":
                    if len(bt) != 2:
                        raise bloc.err("write: count LAYER")
                    if sd.count is not None:
                        raise bloc.err("'count' is given twice")
                    sd.count = parse_name(bt[1], "layer", bloc)
                    count_loc = bloc
                else:
                    raise bloc.err(f"unexpected '{kw}' in section block (only 'layer' and 'count' go here)")
            if not sd.layers:
                raise loc.err(f"section '{name}' has no layer lines")
            names = [l.name for l in sd.layers]
            if sd.count is not None and sd.count not in names:
                raise count_loc.err(f"count: no layer '{sd.count}' in this section" + suggest(sd.count, names))
            if sd.length is not None and sd.length.of and sd.length.of not in names:
                raise loc.err(f"no layer '{sd.length.of}' in this section" + suggest(sd.length.of, names))

        sd.count = sd.count or sd.layers[0].name
        if sd.meter is not None and not sd.silent:
            raise loc.err("'meter' only applies to silent sections ('-'); "
                          "otherwise the meter comes from the pattern")
        if sd.length is None:
            raise loc.err(f"section '{name}' needs a length: 'N bars', 'N beats' or 'length realign'")
        if sd.length.kind == "realign" and sd.silent:
            raise loc.err("a silent section can't use 'realign'; give it 'N bars'")
        self.song.sections[name] = sd

    @staticmethod
    def _tempo(c: _Cursor, loc: Loc) -> tuple[float, float]:
        v = c.next("a BPM value after 'tempo'")
        m = RAMP_RE.match(v)
        if m:
            return parse_bpm(m[1], loc), parse_bpm(m[2], loc)
        a = parse_bpm(v, loc)
        if c.peek() == "->":
            c.next()
            return a, parse_bpm(c.next("a BPM value after '->'"), loc)
        return a, a

    # --- resolve and check everything that needs the whole file ---

    def _finish(self) -> SongDef:
        s = self.song
        for p in s.patterns.values():
            self._resolve_pattern(p)
        for sd in s.sections.values():
            self._check_section(sd)
        if not s.sections:
            raise SongError("the song has no sections", s.file)
        if not s.arrange:
            s.arrange = [(name, sd.loc) for name, sd in s.sections.items()]
        else:
            for name, aloc in s.arrange:
                if name not in s.sections:
                    raise aloc.err(f"arrange: unknown section '{name}'" + suggest(name, s.sections))
            used = {n for n, _ in s.arrange}
            for name, sd in s.sections.items():
                if name not in used:
                    s.warnings.append(f"{sd.loc}: section '{name}' is defined but not in 'arrange'")
        if s.tempo is None:
            for name, _ in s.arrange:
                sd = s.sections[name]
                if sd.tempo is None:
                    raise sd.loc.err(f"section '{name}' has no tempo and the song sets no default "
                                     "(add 'tempo BPM' at the top)")
        return s

    def _resolve_pattern(self, p: Pattern) -> None:
        p.meter = p.meter or self.song.meter or DEFAULT_METER
        p.grid = p.grid or self.song.grid or DEFAULT_GRID
        num, den = p.meter.num, p.meter.den
        if (num * p.grid) % den:
            ok = [str(g) for g in GRIDS if (num * g) % den == 0][:4]
            raise p.loc.err(f"{p.meter} with grid {p.grid} gives {num * p.grid / den:g} steps per bar"
                            f" — use grid {', '.join(ok)}")
        spb = num * p.grid // den
        p.steps_per_bar = spb
        desc = f"{p.name} ({p.meter}, grid {p.grid})"
        for lane in p.lanes.values():
            n = len(lane.steps)
            if n % spb:
                raise lane.loc.err(f"lane '{lane.name}' has {n} steps; {desc} needs a multiple of {spb}")
            for mark in lane.bar_marks:
                if mark % spb:
                    raise lane.loc.err(f"lane '{lane.name}': '|' after step {mark} is not on a bar line "
                                       f"(bars are {spb} steps)")
        longest = max(len(l.steps) for l in p.lanes.values())
        for lane in p.lanes.values():
            if longest % len(lane.steps):
                raise lane.loc.err(f"lane '{lane.name}' is {len(lane.steps) // spb} bars, which doesn't "
                                   f"divide the pattern's {longest // spb} bars")
        p.length_steps = longest

    def _check_section(self, sd: SectionDef) -> None:
        pats = self.song.patterns

        def need_pattern(name: str, loc: Loc) -> Pattern:
            if name not in pats:
                raise loc.err(f"unknown pattern '{name}'" + suggest(name, pats))
            return pats[name]

        lanes_here: set[str] = set()
        for layer in sd.layers:
            if layer.pattern is None:
                continue
            p = need_pattern(layer.pattern, layer.loc)
            for m in layer.mutes:
                if m not in p.lanes:
                    raise layer.loc.err(f"mute: pattern '{p.name}' has no lane '{m}'" + suggest(m, p.lanes))
            lanes_here |= set(p.lanes)
        for f in sd.fills:
            lanes_here |= set(need_pattern(f.pattern, f.loc).lanes)
        for m in sd.mutes:
            if m not in lanes_here:
                raise sd.loc.err(f"mute: no lane '{m}' in this section" + suggest(m, lanes_here))


def load(path: str) -> SongDef:
    return Parser().parse_file(path)


def parse_text(text: str, file: str = "<text>") -> SongDef:
    return Parser().parse_text(text, file)
