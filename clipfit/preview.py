"""Encode a short example using a proportional share of the selected size limit."""
import math
from pathlib import Path
from threading import Event

from .engine import ClipFitError, EncodeResult, encode, probe


def make_sample(source: Path, destination: Path, max_bytes: int, *,
                start: float = 0, end: float | None = None,
                aspect: str = "original", fit: str = "fit",
                music: str | Path | None = None, music_start: float = 0,
                music_end: float | None = None, music_volume: float = 1.0,
                original_volume: float = 1.0, music_offset: float = 0, songs=None,
                cancel: Event | None = None, quality: str = "balanced", max_edge: int | None = None,
                frame_rate: int | None = None, preserve_resolution: bool = False,
                hardware_encoding: bool = False) -> EncodeResult:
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
    return encode(source, destination, cap, start=start, end=start + sample,
                  aspect=aspect, fit=fit, music=music, music_start=music_start,
                  music_end=music_end, music_volume=music_volume,
                  original_volume=original_volume, music_offset=music_offset, songs=songs, cancel=cancel, quality=quality, max_edge=max_edge, frame_rate=frame_rate,preserve_resolution=preserve_resolution,hardware_encoding=hardware_encoding)
