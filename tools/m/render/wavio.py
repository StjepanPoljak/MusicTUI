"""Float32 WAV read/write with numpy (no soundfile dependency).

Reads what scsynth writes (WAVE_FORMAT_IEEE_FLOAT, possibly WAVE_FORMAT_EXTENSIBLE)
and 16/24/32-bit PCM. Writes 32-bit float only.
"""

from __future__ import annotations

import struct

import numpy as np

PCM, FLOAT, EXTENSIBLE = 1, 3, 0xFFFE


def read(path: str) -> tuple[np.ndarray, int]:
    """Returns (frames x channels float32 array, sample rate)."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError(f"{path}: not a WAV file")
    pos, fmt, raw = 12, None, None
    while pos + 8 <= len(data):
        cid, size = data[pos:pos + 4], struct.unpack("<I", data[pos + 4:pos + 8])[0]
        body = data[pos + 8:pos + 8 + size]
        if cid == b"fmt ":
            fmt = struct.unpack("<HHIIHH", body[:16])
            if fmt[0] == EXTENSIBLE:
                fmt = (struct.unpack("<H", body[24:26])[0],) + fmt[1:]
        elif cid == b"data":
            raw = body
        pos += 8 + size + (size & 1)
    if fmt is None or raw is None:
        raise ValueError(f"{path}: missing fmt or data chunk")
    tag, ch, rate, _, _, bits = fmt
    if tag == FLOAT and bits == 32:
        a = np.frombuffer(raw, "<f4")
    elif tag == PCM and bits == 16:
        a = np.frombuffer(raw, "<i2") / 32768.0
    elif tag == PCM and bits == 24:
        b = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.int32)
        a = ((b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)) << 8 >> 8) / 8388608.0
    elif tag == PCM and bits == 32:
        a = np.frombuffer(raw, "<i4") / 2147483648.0
    else:
        raise ValueError(f"{path}: unsupported WAV format {tag}/{bits}-bit")
    a = np.asarray(a, np.float32)
    return a[: len(a) // ch * ch].reshape(-1, ch), rate


def write(path: str, audio: np.ndarray, rate: int) -> None:
    audio = np.asarray(audio, "<f4")
    if audio.ndim == 1:
        audio = audio[:, None]
    ch = audio.shape[1]
    raw = audio.tobytes()
    fmt = struct.pack("<HHIIHH", FLOAT, ch, rate, rate * ch * 4, ch * 4, 32)
    # fact chunk is required for non-PCM WAV
    fact = b"fact" + struct.pack("<II", 4, audio.shape[0])
    body = (b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + fact
            + b"data" + struct.pack("<I", len(raw)) + raw)
    with open(path, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", len(body)) + body)
