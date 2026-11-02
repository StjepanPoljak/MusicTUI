"""Minimal OSC encoder for scsynth NRT score files.

A score file is a sequence of [int32 size][bundle]; each bundle holds one or more
messages and a timetag in seconds (32.32 fixed point). scsynth -N stops after the
last bundle, so the caller puts a no-op at the end time.
"""

from __future__ import annotations

import struct


def _pad(b: bytes) -> bytes:
    return b + b"\0" * (4 - len(b) % 4)   # always at least one NUL


def message(address: str, *args) -> bytes:
    tags, data = ",", b""
    for a in args:
        if isinstance(a, bool):
            raise TypeError("bool OSC args are not supported")
        if isinstance(a, int):
            tags += "i"
            data += struct.pack(">i", a)
        elif isinstance(a, float):
            tags += "f"
            data += struct.pack(">f", a)
        elif isinstance(a, str):
            tags += "s"
            data += _pad(a.encode())
        elif isinstance(a, bytes):
            tags += "b"
            data += struct.pack(">i", len(a)) + a + b"\0" * (-len(a) % 4)
        else:
            raise TypeError(f"unsupported OSC arg {a!r}")
    return _pad(address.encode()) + _pad(tags.encode()) + data


def bundle(time: float, messages: list[bytes]) -> bytes:
    ticks = round(max(time, 0.0) * (1 << 32))
    out = b"#bundle\0" + struct.pack(">Q", ticks)
    for m in messages:
        out += struct.pack(">i", len(m)) + m
    return out


def score(bundles: list[tuple[float, list[bytes]]]) -> bytes:
    """bundles: (time, [message, ...]); sorted by time here (stable)."""
    out = b""
    for t, msgs in sorted(bundles, key=lambda b: b[0]):
        b = bundle(t, msgs)
        out += struct.pack(">i", len(b)) + b
    return out
