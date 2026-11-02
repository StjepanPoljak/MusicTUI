"""Kit files (kits/NAME.kit): which voice plays each lane, and building its SynthDefs."""

from __future__ import annotations

import os
import shlex
import subprocess
from dataclasses import dataclass, field

from song import SongError

SCLANG_TIMEOUT = 60


@dataclass
class Voice:
    lane: str
    synthdef: str
    gain_db: float = 0.0
    pan: float = 0.0
    params: dict[str, float] = field(default_factory=dict)


@dataclass
class Kit:
    name: str
    path: str
    synths: str                      # .scd path
    voices: dict[str, Voice]

    @property
    def build_dir(self) -> str:
        return os.path.join(os.path.dirname(self.path), "build", self.name)


def kits_dir() -> str:
    here = os.path.dirname(os.path.realpath(__file__))
    return os.path.normpath(os.path.join(here, "..", "..", "..", "kits"))


def load_kit(name: str, directory: str | None = None) -> Kit:
    path = os.path.join(directory or kits_dir(), f"{name}.kit")
    if not os.path.exists(path):
        raise SongError(f"kit '{name}' not found ({path})")
    synths, voices = None, {}
    with open(path) as f:
        for n, line in enumerate(f, 1):
            words = shlex.split(line, comments=True)
            if not words:
                continue
            if words[0] == "synths":
                if len(words) != 2:
                    raise SongError("expected: synths FILE.scd", path, n)
                synths = os.path.join(os.path.dirname(path), words[1])
                continue
            if len(words) < 2 or len(words) % 2:
                raise SongError("expected: LANE SYNTHDEF [key value ...]", path, n)
            lane, sd, rest = words[0], words[1], words[2:]
            if lane in voices:
                raise SongError(f"lane '{lane}' defined twice", path, n)
            v = Voice(lane, sd)
            for k, val in zip(rest[::2], rest[1::2]):
                try:
                    x = float(val)
                except ValueError:
                    raise SongError(f"'{k}' needs a number, got '{val}'", path, n) from None
                if k == "gain":
                    v.gain_db = x
                elif k == "pan":
                    v.pan = x
                elif k in ("out", "amp", "vel", "vary", "seed"):
                    raise SongError(f"'{k}' is set by the renderer", path, n)
                else:
                    v.params[k] = x
            voices[lane] = v
    if synths is None:
        raise SongError("missing 'synths FILE.scd' line", path)
    return Kit(name, path, synths, voices)


def build_synthdefs(kit: Kit, force: bool = False) -> bool:
    """Compile the kit's SynthDefs with sclang if the .scd is newer than the build.
    Returns True if it rebuilt."""
    out = kit.build_dir
    needed = {v.synthdef for v in kit.voices.values()}
    files = [os.path.join(out, f"{d}.scsyndef") for d in needed]
    if not force and all(os.path.exists(f) for f in files):
        if min(os.path.getmtime(f) for f in files) >= os.path.getmtime(kit.synths):
            return False
    os.makedirs(out, exist_ok=True)
    for f in os.listdir(out):               # drop SynthDefs that no longer exist
        if f.endswith(".scsyndef"):
            os.remove(os.path.join(out, f))
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    try:
        boot = os.path.join(os.path.dirname(os.path.realpath(__file__)), "build_kit.scd")
        r = subprocess.run(["sclang", boot, kit.synths, out], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=SCLANG_TIMEOUT, env=env)
        log = r.stdout + r.stderr
    except subprocess.TimeoutExpired as e:
        # sclang hangs instead of exiting on a parse error in the file
        log = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        log += f"\n(sclang did not exit after {SCLANG_TIMEOUT}s)"
    missing = [os.path.basename(f) for f in files if not os.path.exists(f)]
    if missing:
        lines = log.splitlines()
        start = next((i for i, l in enumerate(lines) if "Welcome to SuperCollider" in l), -1) + 1
        tail = "\n".join(lines[start:][:30])
        raise SongError(f"building {os.path.basename(kit.synths)} failed, missing "
                        f"{', '.join(sorted(missing))}:\n{tail}", kit.synths)
    return True
