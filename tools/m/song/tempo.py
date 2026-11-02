"""Tempo map maths. Tempo is quarter notes per minute; ramps are linear in beats."""

from __future__ import annotations

import math
from fractions import Fraction

from .model import Segment


def seg_time(seg: Segment, beat: Fraction) -> float:
    """Seconds from the start of the segment to `beat`."""
    n = float(beat - seg.start_beat)
    a, b = seg.bpm_start, seg.bpm_end
    total = float(seg.end_beat - seg.start_beat)
    if a == b or total == 0:
        return 60.0 * n / a
    bpm = a + (b - a) * n / total
    return 60.0 * total / (b - a) * math.log(bpm / a)


def seg_duration(seg: Segment) -> float:
    return seg_time(seg, seg.end_beat)
