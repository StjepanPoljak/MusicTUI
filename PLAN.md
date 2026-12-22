# Terminal Metal Pipeline — Plan

Status (2026-11-02): session works (first 30-min session done; 130 xruns logged,
all from guitarix clients at 64 frames, not audible to the user); song parser +
compiler done (`tools/m/`); drum render, click track and markers done (`m render`, synth-only industrial kit);
recorder first version done (`m rec`, `m play`, `m takes`). 2026-11-11: first real
take on the Scarlett (take 001, pedal, verse → end) at PERIOD=128 — one xrun (a repeated
2.7 ms DI block, ~-40 dBFS, breakdown bar 7), vs ~3/min at 64. 128 is now the default.
Xrun counts are per event now (JACK notifies once per late client), with positions in
take.json `xrun_frames`. Next: measure latency, listen to take 001, drum tuning.
2026-12-22: interactive TUI done (`m tui`) — menu-driven song management, section
editing, drum pattern grid editor, structure editor, take management with song-level
vs per-section takes.

Goal: record metal guitar from the terminal with as few distractions as possible.
Songs are written as text (sections, tempos, meters, drum and synth patterns), the
backing is rendered to audio, and guitar is recorded over it.

## Machine facts (checked 2026-10-31)

- Interface: Focusrite Scarlett 2i2 USB, ALSA card `USB` (`hw:USB`), 2 in / 2 out,
  S32_LE (24-bit), 44.1/48/88.2/96 kHz.
- Kernel 7.0 generic, already booted with `preempt=full threadirqs rcu_nocbs=all`.
- User is in group `audio`; rtprio 95, memlock unlimited — realtime OK.
- Installed: jackd2 1.9.22, guitarix (existing config + banks in `~/.config/guitarix`),
  SuperCollider (sclang/scsynth), Csound, Carla, ffmpeg, Python 3, qjackctl, a2jmidid.
- PipeWire 1.6.2 + wireplumber + pipewire-pulse run as systemd **user** units with
  socket activation (`pipewire.socket`, `pipewire-pulse.socket`).
- **Gotcha:** `pipewire-jack` installs `/etc/ld.so.conf.d/pipewire-jack.conf`, so
  `libjack.so.0` resolves to PipeWire's implementation first. With real jackd
  running, JACK clients (guitarix, sclang, Python) would try to talk to PipeWire
  instead. The session script must handle this (see below).
- Not installed yet (likely needed): `sox`, `lilv-utils` (`lv2apply`, `lv2ls`), `jalv`,
  Python packages `JACK-Client`, `soundfile`, `numpy`, `mido`.

## Core principle

**Render the backing track ahead of time, then record over a plain audio file.**

Only the recorder and guitarix run live. Drums and synths are rendered offline
(SuperCollider in non-realtime mode), so they can't glitch mid-take, sync is
sample-exact, and the same song file always produces the same audio.

```
song.txt ──compile──▶ events (absolute times from the tempo map)
                         ├─▶ SuperCollider NRT ─▶ drums.wav, synths.wav
                         ├─▶ (optional) DrumGizmo CLI ─▶ acoustic_kit.wav
                         └─▶ click.wav + markers.json (bar/section positions)

rec:  backing.wav ──▶ JACK ──▶ headphones
      Scarlett in1 ──┬──▶ guitarix (headless) ──▶ headphones + wet.wav
                     └──▶ di.wav   (always record the dry signal)
```

## 1. Session script (audio foundation)

Bash script `session/session`, with subcommands:

| Command | Does |
|---|---|
| `session up` | Checks the Scarlett is present; stops PipeWire (sockets + services, so socket activation can't revive it); checks nothing holds `/dev/snd/pcmC1*`; starts `jackd -R -d alsa -d hw:USB -r 48000 -p 64 -n 3` in the background, logging to a file; waits until JACK answers (`jack_wait -w`). |
| `session down` | Stops session clients and jackd, restarts the PipeWire units. |
| `session status` | jackd running?, buffer settings, DSP load, xrun count since `up`. |
| `session run <cmd>` | Runs a command with the *real* libjack (overrides the pipewire-jack redirect), e.g. `session run guitarix --nogui ...`. |
| `session latency` | Runs `jack_iodelay` over a loopback cable (out → in 2) and saves the round-trip latency to `session/latency.conf`. |

Design points:
- Defaults (rate, period, nperiods) live in `session/session.conf`, overridable by flags.
- A trap / `down` always restores PipeWire, even if jackd crashes.
- libjack (decided): disable the redirect system-wide with
  `sudo ubuntustudio-pwjack-config disable` (Ubuntu Studio's own switch; it removes
  the `/etc/ld.so.conf.d/pipewire-jack.conf` symlink). The redirect even made jackd
  load PipeWire's libjackserver ("Unknown driver alsa"). PipeWire's JACK stays
  usable via `pw-jack <app>`. `ubuntustudio-pipewire-config`'s postinst may recreate
  the link on upgrade, so `session up` and `session check` test for it.
- Desktop audio (decided): fully off during a session; `session down` restores it.
- Power profile: `session up` switches power-profiles-daemon to `POWER_PROFILE`
  (default `performance`, sets intel_pstate EPP to performance); `down`, a failed
  `up` and the jackd-died watchdog restore the previous profile.
- Implemented: `session/session` + `session/session.conf`.
- First acceptance test: 30 min with guitarix running at 64 frames, zero xruns.

## 2. Song format

Full design: `docs/song-format.md` (supersedes the sketch below where they differ).
Implemented 2026-10-31: parser + compiler + `m check` / `m events` in `tools/m/`.

A small custom text format, parsed by Python (~150 lines). Plain text, so
`git diff` shows exactly what changed.

```
song "Rust Cathedral"
tempo 132   meter 4/4   grid 16   kit industrial

pattern verse
  kick   x..x..x.x..x..x.
  snare  ....X.......X...
  hat    x.x.x.x.x.x.x.x.
  noise  x...............        # industrial hit, SC synth

pattern blast
  kick   xxxxxxxxxxxxxxxx
  snare  .x.x.x.x.x.x.x.x

pattern break78  meter 7/8  grid 8
  kick   x.xx.x.
  snare  ...X..X

section intro      4 bars  verse
section verse      8 bars  verse    fill fill_a every 4
section blast      4 bars  blast    tempo 180
section breakdown  4 bars  break78  tempo 90
section outro      2 bars  -        tempo 132->100      # ramp
```

Hit symbols: `x` hit, `X` accent, `g` ghost, `f` flam, `r` roll, `.` rest.
Sections can set tempo, meter, tempo ramps and fills.

Tempo convention: `tempo` is always quarter notes per minute, whatever the meter.
A step in an 8-grid pattern is an eighth note, in a 16-grid pattern a sixteenth.

### Layers and polymeter

A section can stack several patterns as layers, each with its own meter. Each layer
loops over its own length, independently of the others:

```
pattern pulse44  meter 4/4  grid 16
  synth  x...x...x...x...

section breakdown  tempo 90  length 8 bars of break78
  layer drums  break78        # loops every 7/8
  layer synth  pulse44        # loops every 4/4
  count drums                 # bars, markers and click follow this layer
```

- All layers share one clock (the tempo map), so the 7/8 and 4/4 loops drift against
  each other and line up again after the least common multiple: here 56 eighths =
  8 bars of 7/8 = 7 bars of 4/4. `length realign` could set exactly that.
- `length` is given in bars of a named layer, in beats, or as `realign`.
- `count` picks the layer whose bars drive the click, the markers, and punch-in
  positions (`m rec --section breakdown --bar 3` means bar 3 of that layer).
- Possible later option: `restart` on a layer, so it restarts at every bar of the
  counting layer instead of looping freely (truncated or padded).
- Cost: small. The compiler already turns steps into absolute times; layers just
  mean doing that per layer and merging the events. Tempo ramps work the same way.

## 3. CLI

One small Python CLI, `m`:

| Command | Does |
|---|---|
| `m render song.txt` | Builds stems, click track, markers, MIDI |
| `m play song.txt --from breakdown` | Plays from a section |
| `m rec song.txt --section verse --preroll 2` | Punch-in recording of one section |
| `m takes` / `m pick verse 3` | Lists takes / picks one |
| `m mix` | Mixes everything into the final WAV/FLAC |

The recorder is a Python JACK client (`JACK-Client` + `soundfile`): in a single
process callback it plays the backing and records DI + wet, so playback and
recording are sample-locked. Takes are shifted by the measured round-trip latency.
Each take is saved with JSON metadata (section, take number, tone, timestamp).

Display while playing or recording: one status line, no full-screen interface:
`VERSE  bar 5.3  132bpm  ● REC  in: ▮▮▮▮▯▯ -12dB`

Implemented 2026-11-02 (`tools/m/rec/`):
- `m rec song.txt [--section S] [--bar N] [--preroll BARS] [--input pedal|clean]
  [--in N] [--wet PORTS|none] [--tone T] [--note TEXT] [--click-db] [--drums-db]
  [--no-click]`; `m play` takes the same playback options; `m takes` lists takes.
- Needs a current render: refuses if song.txt changed since `m render` (compares
  a fresh markers doc with render/markers.json).
- Preroll bars before the song start become a count-in (first section's meter/tempo).
- Records DI from Scarlett input N (default 1) plus wet from guitarix's
  `gx_head_fx:out_*` if running. Ring buffer → writer thread → streaming WAV
  (header rewritten every second, so a crash keeps the take). GC is off during a take.
- Takes: `songs/NAME/takes/NNN/{di.wav, wet.wav, take.json}`. Audio is stored raw;
  take.json has `file_start_sample` (song sample at file sample 0, negative with a
  count-in) and `latency_frames`. Song position of file sample i =
  file_start_sample + i - latency_frames. Latency comes from session/latency.conf,
  else an estimate period × (nperiods + 1) with `latency_measured: false`, so it
  can be fixed later without re-recording.
- Stop: q / space / Enter / Ctrl-C (take kept); stops by itself at the end.
- Tested on jackd's dummy driver: recorded audio matches playback sample-exactly.
  Xrun counts on the dummy driver are mostly its own timer; need a real check.
- Not yet: punch-out/auto-stop at a section end, `m pick`, playing takes back
  against the backing (needs the latency shift), monitoring the DI dry.

## 3b. Interactive TUI (`m tui`)

Implemented 2026-12-22 (`tools/m/tui.py`, `tools/m/takes.py`). A curses-based
menu interface that wraps the CLI commands and adds take-aware playback.

```
Main menu          Song menu           Section detail
─────────          ─────────           ──────────────
new song           sections            edit drums (grid editor)
load song          structure           play section
quit               rec (whole song)    loop section
                   unrec               record section
                   play                section takes
                   takes               delete section
                   save
                   unload
```

### Take model

Two kinds of takes, stored under `songs/NAME/takes/`:

- **Song takes** (`takes/NNN/`): recorded over the whole arrangement. When one is
  active (tracked in `takes/state.json` as `song_take`), it overrides all
  per-section takes during playback. `unrec` deletes it.
- **Section takes** (`takes/sections/NAME/NNN/`): recorded per section. Used when
  no song take is active. Each section has an active take (default: latest).

`plan.build_playback_with_takes()` mixes the active takes into the backing buffer,
aligned by each take's `file_start_sample` and `latency_frames` from take.json.

### Drum pattern editor

A grid editor in the TUI: arrow keys move, space cycles step values
(`. x X g f r`), `s` writes back to song.txt. Works on the counting layer's pattern
of the selected section.

### Structure editor

List the arrangement, move entries up/down, delete, change repeat counts.
Writes back to the `arrange` line in song.txt.

## 4. Drums and synths (SuperCollider)

- Start from SuperDirt's extra SynthDefs (`superkick`, `super808`, `supersnare`,
  `superhat`, `superclap`), copied into `kits/industrial.scd` and adjusted there.
- Kick: a sampled kick with a strong click, layered with a saturated sine sub from SC
  (pure-synth 909 kicks sound thin under metal guitars).
- Snare: sampled snare + 909-style noise burst (classic industrial).
- Industrial extras: metallic FM hits, bit-crushed noise, reversed-cymbal swells,
  triggered from a `noise` lane.
- Decided (2026-11-02): electronic/industrial is the main direction, but acoustic
  kits must be possible too — both inside SuperCollider.
- Sampled drums in SC: NRT scores load samples with `b_allocRead`, a `PlayBuf`
  SynthDef plays them. A kit file maps each lane (kick, snare, hat, …) to a voice:
  either a synth, a sample set, or a layer of both. Sample sets support velocity
  layers (picked by accent/ghost) and round-robin (avoids the machine-gun effect
  on fast double kicks). Acoustic kit = a kit file that's all samples
  (e.g. one-shots exported from DRSKit or other free multi-velocity kits).
- Per-lane stems (kick.wav, snare.wav, …) so the electronic and acoustic layers
  can be balanced in the mix.
- DrumGizmo CLI: no longer needed; only a fallback if SC sample playback falls
  short on realism (bleed, full mic setup).
- Bass/pads: note lanes in the song file + SC SynthDefs.
- Python computes all event times from the tempo map and writes an NRT Score;
  SuperCollider never handles tempo.
- Implemented 2026-11-02 (`m render song.txt [--lane L] [--kit K] [--rate R]`):
  - `kits/NAME.kit` maps lanes to SynthDefs (+ gain dB, pan, extra params);
    `kits/NAME.scd` holds the SynthDefs, rebuilt by sclang when it changes
    (through `tools/m/render/build_kit.scd`, because sclang hangs silently on a
    parse error otherwise). Build output: `kits/build/NAME/*.scsyndef`.
  - Python writes one binary OSC score per lane and runs `scsynth -N` on each in
    parallel → `render/stems/LANE.wav` (32-bit float, stereo) and
    `render/drums.wav` = their sum. `--lane` writes `drums-LANE.wav` instead.
  - Checked: hits start on the exact sample (OffsetOut), renders are
    byte-identical (RandSeed + per-hit seed), example song renders in ~3 s.
  - Flam = grace hit 22 ms early at 45% velocity; velocity → amp^1.6 and darker
    tone on ghosts; per-hit `vary` gives slight pitch/tone variation.
  - Click + markers (same `m render`): `render/click.wav` (stereo float, same
    length as the stems) clicks every beat of the counting layer's meter — so
    eighths in 7/8 — with 3 sounds: section start 2 kHz, downbeat 1.5 kHz, beat
    1 kHz. `render/markers.json` (version 1): sections (times, samples, meter,
    tempo, cue), bars, beats, tempo map. Made with numpy, no SC needed.
  - Not yet: sample playback voices, note lanes (bass), MIDI export.

## 5. Guitar tone

- Option A, guitarix headless: `guitarix --nogui` with a preset chosen on the command
  line and fixed JACK port names (`--name`); check exact flags in `guitarix --help`.
  Presets are JSON in `~/.config/guitarix/banks/` → symlink into the repo, version them.
  Design the tone once in the GUI, load it headless from then on.
- Option B, NAM (Neural Amp Modeler) LV2 + IR cab loader: a tone is one `.nam` file,
  one IR WAV and ~3 parameters — the easiest to define as text. ToneHunt has many
  high-gain captures.
- **Always record DI.** Monitor through the amp; treat the wet track as a scratch
  reference. Re-amp offline with `lv2apply`, so the tone can change after recording.
- Caveat: guitarix standalone presets and its LV2 plugin settings aren't the same
  format. If offline re-amping becomes the main path, define tones as
  plugin-URI + parameter files instead of guitarix banks.
- Metal standard: two takes, panned hard left and right.
- Decided (2026-11-02): re-amping must be possible. The user has a hardware
  distortion pedal, so two recording modes:
  - **pedal → Scarlett**: the input track already has the pedal's distortion;
    guitarix (live or offline) only shapes it (cab IR, EQ). Can't change the
    pedal tone afterwards.
  - **clean → Scarlett**: true DI; amp sim chosen later by offline re-amping.
  - Either way the raw input is saved as `di.wav`; take metadata records the mode
    (`input: pedal|clean`) so re-amping knows what it's dealing with.
  - Possible later: hardware re-amp of a clean DI through the pedal (Scarlett out
    → pedal → in). Line out is far hotter than a guitar, so this needs a re-amp
    box or attenuator to sound right.

## 6. Mix and export

Per-stem gain and pan, high-pass on guitars, gentle bus limiter, export to WAV/FLAC
via ffmpeg (or numpy). Mix settings live in a `mix` block in the song file.

## Repo layout

```
Music/
  PLAN.md
  tools/m/            python CLI (parser, compiler, recorder, mixer)
  kits/*.scd          SynthDefs + sample maps
  samples/            kick/snare one-shots
  tones/              guitarix banks or NAM+IR definitions
  songs/<name>/song.txt, render/, takes/, mix/
  session/            session script, session.conf, latency.conf, logs/
```

## Phases

1. Session script, latency measurement, 30-min xrun soak test.
2. Parser + compiler (incl. layers/polymeter) → events, click, MIDI; render drums via
   SC NRT and listen.
3. Recorder: play + record DI/wet, latency correction, punch-in, take metadata.
4. Tone: headless guitarix with versioned presets, or NAM + IR; offline re-amping.
5. Mix: double-tracking, simple mix, export.
6. Later: bass/synth note lanes, more kit design, comping takes.

## Open questions

- (Resolved 2026-11-02: drums → SC with synths + samples; guitar → always keep DI,
  re-amp later. See sections 4 and 5.)

## Next steps (pending, user)

1. ~~One-time fix: `sudo ubuntustudio-pwjack-config disable`~~ — done 2026-11-02,
   `check` all ok.
2. ~~`session up`, guitarix, 30 min at 64 frames~~ — done 2026-11-02 (11:33–12:12).
   Felt fine, but the log has 130 xruns, all "gx_head_amp/gx_head_fx was not
   finished" (guitarix DSP over budget). Retry at PERIOD=128 if clicks show up in
   recordings. Also: guitarix tried connecting to stale PipeWire port names
   ("Focusrite Scarlett 2i2 Analog Stereo:...") — harmless, ports come from session.
3. ~~`status` / `down`~~ — done.
4. Optional: `ln -s ~/Projects/Music/session/session ~/.local/bin/session`.
5. Optional: `session/session latency` with a loopback cable (output 1 → input 2).

Not yet run on this machine: `session latency`.

6. Listen: `ffplay -nodisp -autoexit songs/example/render/drums.wav` (with PipeWire
   up), then tune `kits/industrial.scd` / `kits/industrial.kit` and re-render.
7. First real take: `session/session up`, start guitarix (`session/session run guitarix`),
   `tools/m/m render songs/example/song.txt`, then
   `tools/m/m rec songs/example/song.txt --section verse --input clean`.
   Check `m takes` for xruns; measure latency (`session latency`) when convenient.
