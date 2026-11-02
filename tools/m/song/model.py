"""Data model: what the parser builds (definitions) and what the compiler outputs."""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction


class SongError(Exception):
    """A problem in a song file, with its location."""

    def __init__(self, msg: str, file: str | None = None, line: int | None = None):
        self.msg, self.file, self.line = msg, file, line
        super().__init__(str(self))

    def __str__(self) -> str:
        if self.file and self.line:
            return f"{self.file}:{self.line}: {self.msg}"
        if self.file:
            return f"{self.file}: {self.msg}"
        return self.msg


@dataclass(frozen=True)
class Loc:
    file: str
    line: int

    def err(self, msg: str) -> SongError:
        return SongError(msg, self.file, self.line)

    def __str__(self) -> str:
        return f"{self.file}:{self.line}"


@dataclass(frozen=True)
class Meter:
    num: int
    den: int

    @property
    def bar_beats(self) -> Fraction:
        """Length of one bar in quarter notes."""
        return Fraction(4 * self.num, self.den)

    def __str__(self) -> str:
        return f"{self.num}/{self.den}"


# --- definitions (parser output) ---------------------------------------------

@dataclass(frozen=True)
class Step:
    kind: str                 # hit | flam | roll | note | hold
    velocity: float = 0.0
    pitch: int | None = None  # MIDI note, for kind == "note"


@dataclass
class Lane:
    name: str
    is_note: bool
    steps: list               # Step | None (rest)
    bar_marks: list[int]      # step indexes where '|' appeared
    loc: Loc


@dataclass
class Pattern:
    name: str
    loc: Loc
    meter: Meter | None       # None until resolved from song defaults
    grid: int | None
    lanes: dict[str, Lane]
    steps_per_bar: int = 0    # set on resolve
    length_steps: int = 0     # set on resolve

    @property
    def step_beats(self) -> Fraction:
        return Fraction(4, self.grid)

    @property
    def length_beats(self) -> Fraction:
        return self.length_steps * self.step_beats

    @property
    def bars(self) -> int:
        return self.length_steps // self.steps_per_bar


@dataclass(frozen=True)
class Length:
    kind: str                     # bars | beats | realign
    amount: Fraction | None = None
    of: str | None = None         # layer whose bars are counted ("N bars of LAYER")


@dataclass(frozen=True)
class Fill:
    pattern: str
    every: int | None             # None means "last"
    loc: Loc


@dataclass(frozen=True)
class LayerDef:
    name: str
    pattern: str | None           # None: silence (short form with '-')
    mutes: tuple[str, ...]
    loc: Loc


@dataclass
class SectionDef:
    name: str
    loc: Loc
    length: Length | None = None
    layers: list[LayerDef] = field(default_factory=list)
    count: str | None = None      # counting layer name
    tempo: tuple[float, float] | None = None
    meter: Meter | None = None    # silent sections only
    fills: list[Fill] = field(default_factory=list)
    mutes: list[str] = field(default_factory=list)
    cue: str | None = None
    silent: bool = False


@dataclass
class SongDef:
    file: str | None = None
    title: str | None = None
    kit: str | None = None
    tempo: float | None = None
    meter: Meter | None = None
    grid: int | None = None
    patterns: dict[str, Pattern] = field(default_factory=dict)
    sections: dict[str, SectionDef] = field(default_factory=dict)
    arrange: list[tuple[str, Loc]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# --- compiled song (compiler output, what the renderer sees) -----------------

@dataclass(frozen=True)
class Segment:
    """Tempo over one section instance; linear ramp in beats if bpm_start != bpm_end."""
    start_beat: Fraction
    end_beat: Fraction
    bpm_start: float
    bpm_end: float
    start_time: float


@dataclass(frozen=True)
class SectionInstance:
    name: str
    label: str                    # "verse", "verse#2", ...
    start_beat: Fraction
    end_beat: Fraction
    start_time: float
    end_time: float
    meter: Meter                  # meter of the counting layer
    tempo: tuple[float, float]
    layers: tuple[tuple[str, str | None], ...]   # (layer name, pattern name)
    count: str
    cue: str | None

    @property
    def length_beats(self) -> Fraction:
        return self.end_beat - self.start_beat

    @property
    def bar_beats(self) -> Fraction:
        return self.meter.bar_beats

    @property
    def bars(self) -> Fraction:
        return self.length_beats / self.bar_beats


@dataclass(frozen=True)
class Marker:
    """One per beat of the counting layer's meter (1/D note)."""
    beat: Fraction
    time: float
    section: str                  # instance label
    bar: int                      # 1-based, within the section
    beat_in_bar: int              # 1-based

    @property
    def downbeat(self) -> bool:
        return self.beat_in_bar == 1


@dataclass(frozen=True)
class Event:
    beat: Fraction                # absolute, in quarter notes
    time: float                   # seconds
    lane: str
    kind: str                     # hit | flam | roll | note
    velocity: float
    pitch: int | None
    duration: Fraction | None     # beats, notes only
    layer: str
    section: str                  # instance label


@dataclass
class Compiled:
    title: str | None
    kit: str | None
    sections: list[SectionInstance] = field(default_factory=list)
    tempo_map: list[Segment] = field(default_factory=list)
    markers: list[Marker] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    length_beats: Fraction = Fraction(0)
    length_time: float = 0.0
    warnings: list[str] = field(default_factory=list)
