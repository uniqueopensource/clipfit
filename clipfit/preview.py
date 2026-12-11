"""Encode a short example using a proportional share of the selected size limit."""
import math
from pathlib import Path
from threading import Event

from .engine import ClipFitError, EncodeResult, encode, probe


def make_sample(source: Path, destination: Path, max_bytes: int, *,
                start: float = 0, end: float | None = None,
                cancel: Event | None = None) -> EncodeResult:
    """Preview up to five seconds. Scene complexity can change final quality."""
    duration = probe(source).duration
    end = duration if end is None else end
    if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end <= duration + 0.001):
        raise ClipFitError("Choose valid trim times before previewing quality.")
    length = min(end, duration) - start
    if length <= 0 or max_bytes < 8192:
        raise ClipFitError("Increase the maximum size or choose a longer clip.")
    sample = min(5., length)
    # Keep the encoded bit budget proportional, allowing for a small MP4 header.
    cap = min(max_bytes, max(8192, round(2048 + (max_bytes - 2048) * sample / length)))
    return encode(source, destination, cap, start=start, end=start + sample, cancel=cancel)
