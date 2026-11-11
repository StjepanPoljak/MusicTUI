# Song format — design

Status: implemented in `tools/m/song/` (parser, compiler), with tests in `tools/m/tests/`.
Example: `songs/example/song.txt`, shared patterns: `patterns/common.txt`.

A song is one plain-text file. The parser turns it into a list of timed events, a
tempo map and bar markers. Rendering (SuperCollider, DrumGizmo) happens later and
only ever sees that output.

## Example

```
song "Rust Cathedral"
tempo 132   meter 4/4   grid 16   kit industrial
use "../../patterns/common.txt"          # shared patterns and fills

pattern verse
  kick   x..x ..x. x..x ..x.
  snare  .... X... .... X...
  hat    x.x. x.x. x.x. x.x.

pattern blast
  kick   xxxx xxxx xxxx xxxx
  snare  .x.x .x.x .x.x .x.x

pattern break78  meter 7/8  grid 8
  kick   x.xx.x.
  snare  ...X..X

pattern pulse44
  synth  x... x... x... x...
  bass:  E1 - - - . . E1 . G1 - - - F#1 - . .

section intro      4 bars  verse    fill fill_half last
section verse      8 bars  verse    fill fill_a every 4   cue "palm-muted chugs"
section blast      4 bars  blast    tempo 180
section breakdown  tempo 90  length realign
  layer drums  break78
  layer synth  pulse44
  count drums
section outro      2 bars  -        meter 4/4  tempo 132->100

arrange intro verse blast verse breakdown outro
```

## Lexical rules

- Line-based. `#` starts a comment, to the end of the line.
- Indented lines belong to the `pattern` or `section` line above them.
  Any indentation works, but it must be consistent within one block.
- Names: letters, digits, `_`; must start with a letter. Case-sensitive.
- Strings in double quotes: `song "Rust Cathedral"`, `use "file.txt"`.

## Top-level statements

| Statement | Meaning |
|---|---|
| `song "TITLE"` | Title (optional) |
| `tempo BPM` | Default tempo, in quarter notes per minute |
| `meter N/D` | Default meter for patterns |
| `grid G` | Default grid: steps per whole note (8 = eighths, 16 = sixteenths, 12/24 = triplets) |
| `kit NAME` | Which kit maps lane names to sounds (resolved at render time, not by the parser) |
| `use "PATH"` | Include patterns from another file (path relative to this file). Only `pattern` blocks are allowed in a used file. Its patterns don't take the song's grid: without their own `grid` they are grid 16, so a shared fill sounds the same in every song. |
| `pattern NAME [meter N/D] [grid G]` | Pattern block (below) |
| `section NAME ...` | Section block (below) |
| `arrange NAME NAME ...` | Play order (below) |

Several settings may share one line (`tempo 132 meter 4/4 grid 16`). Each may be set
only once. Defaults: meter 4/4, grid 16. There is no default tempo: without `tempo`
at the top, every section must set its own.

## Patterns

```
pattern NAME [meter N/D] [grid G]
  LANE  STEPS          # drum lane
  LANE: TOKENS         # note lane
```

### Steps per bar

`steps_per_bar = N × G / D`. It must come out as a whole number, otherwise it's an
error: 4/4 grid 16 → 16, 7/8 grid 8 → 7, 7/8 grid 16 → 14, 4/4 grid 12 → 12,
7/8 grid 12 → 10.5 → error.

### Drum lanes

One character per step. Spaces and `|` inside the step string are only for
readability. A `|` must fall on a bar line, otherwise it's an error.

| Char | Meaning | Default velocity |
|---|---|---|
| `.` | rest | — |
| `x` | hit | 0.8 |
| `X` | accent | 1.0 |
| `g` | ghost note | 0.35 |
| `1`–`9` | hit at velocity n/9 | n/9 |
| `f` | flam (grace note just before the hit) | 0.8 |
| `r` | roll: the step split into 2 equal hits | 0.7 |

### Note lanes (bass, synths)

Marked by a colon after the lane name. Space-separated tokens, one per step.

| Token | Meaning |
|---|---|
| `E1`, `F#2`, `Bb0` | note (scientific pitch, C4 = MIDI 60) |
| `E1!` | accented note |
| `-` | hold the previous note one more step |
| `.` | rest |

Chords can be added later as `[E1 B1]`.

### Pattern length

- Every lane must be a whole number of bars long.
- The pattern's length is its longest lane. A shorter lane repeats to fill it,
  but only if it divides that length evenly; otherwise it's an error.
  (Example: a 1-bar hat lane under a 2-bar kick lane.)
- Different grids in one pattern aren't allowed. For triplet hats over a straight
  kick, put them in two patterns and stack them as layers.

## Sections

Short form, one layer:

```
section NAME LENGTH PATTERN [options]
```

Long form, several layers:

```
section NAME [LENGTH] [options]
  layer LAYERNAME PATTERN [mute LANE,...]
  layer LAYERNAME PATTERN
  count LAYERNAME
```

### Length

| Form | Meaning |
|---|---|
| `N bars` | N bars of the counting layer |
| `N bars of LAYER` | N bars of a named layer (long form) |
| `N beats` | N quarter notes |
| `length realign` | until all layers line up again (least common multiple) |

`PATTERN` `-` means silence. Its bars use `meter` if given, otherwise the song's meter.

### Options

| Option | Meaning |
|---|---|
| `tempo BPM` | Section tempo |
| `tempo A->B` | Tempo ramp, linear in beats, from A at the start to B at the end |
| `meter N/D` | Only for silent sections (`-`); otherwise the meter comes from the pattern |
| `fill NAME every N` | Fill at the end of every Nth bar of the counting layer |
| `fill NAME last` | Fill at the end of the last bar |
| `mute LANE,...` | Silence lanes (e.g. `mute hat` for a drop) |
| `cue "TEXT"` | Note shown in the status line while recording (e.g. `"palm-muted chugs"`) |

### Layers

- Each layer loops its pattern independently on one shared clock (the tempo map).
- `count` picks the layer whose bars drive the click, the markers and punch-in
  positions. Default: the first layer.
- Fills: a fill ends exactly on the bar line it targets and replaces **all** lanes
  of the counting layer for its duration. Other layers keep playing.
- A fill's length is its pattern's length. For a half-bar fill in 4/4, give the fill
  pattern `meter 2/4` (8 steps at grid 16). Two fills targeting the same bar is an error.

## Arrangement

`arrange NAME NAME ...` sets the play order, and a section can be used several times;
`NAME*N` repeats it N times. Several `arrange` lines append to each other.
Repeated sections are numbered in the output: `verse`, `verse#2`, ...
Without `arrange`, sections play once each, in the order they're written.
A section that is defined but not arranged gives a warning.

## Tempo rules

- `tempo` is always quarter notes per minute, whatever the meter.
- A section without `tempo` uses the song's default tempo. It doesn't inherit from
  the section before it, so reordering `arrange` never changes a section's tempo.
- Ramp time is exact: for a ramp from A to B over `n` beats,
  `t = 60·n / (B − A) · ln(B / A)` seconds (or `60·n / A` when A = B).

## Parser output (what the renderer sees)

All positions are exact fractions of a quarter note (Python `Fraction`), so
polymetric layers line up exactly. They're converted to seconds and samples only
at the very end.

```
Song
  title, kit, source files
  tempo_map:  [Segment(start_beat, end_beat, bpm_start, bpm_end)]
  sections:   [SectionInstance(name, instance, start_beat, end_beat, meter, cue)]
  markers:    [Marker(beat, time_s, section, instance, bar, beat_in_bar)]
  events:     [Event(beat, time_s, lane, velocity, kind, pitch=None, duration=None)]
              kind: hit | flam | roll | note
```

## Errors and warnings

Errors stop the parse and point at the exact spot, with what was expected:

```
song.txt:14: lane 'kick' has 15 steps; break78 (7/8, grid 8) needs a multiple of 7
song.txt:22: unknown pattern 'verze' (did you mean 'verse'?)
song.txt:30: 7/8 with grid 12 gives 10.5 steps per bar — use grid 8, 16, 24, 32
```

Warnings don't stop anything: a section that isn't a whole number of bars, a section
longer than 64 bars, a fill that never plays, a section missing from `arrange`.

## Tooling

- `m check song.txt`: parse, then print the arrangement table (section, bars, meter,
  tempo, start time, length, patterns) and the total length, then any warnings.
- `m events song.txt [--section NAME] [--lane LANE]`: dump the events, for debugging.
  `pos` is bar.beat in the counting layer's meter, e.g. `4.3+1/2`.
- Run: `tools/m/m ...`. Tests: `python3 -m unittest discover -s tools/m/tests`.

## Implementation notes

- Python standard library only (`fractions`, `dataclasses`, `re`); a hand-written
  line parser, no parser library.
- Steps: read lines → blocks → patterns/sections → resolve arrangement →
  expand layers and fills into events → apply the tempo map → markers.
- Tests: `unittest`, one small `.txt` file per feature, plus error-message tests.

## Later (not in the first version)

Swing, humanize (timing/velocity jitter), chords, per-lane velocity scaling,
crash-on-downbeat shorthand, MIDI export options.
