"""Local video inspection and capped MP4 export. Sizes are decimal bytes."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from typing import Callable


class ClipFitError(Exception):
    """An error whose message can be shown directly to the user."""


class Cancelled(ClipFitError):
    """The user cancelled the export."""


@dataclass(frozen=True)
class MediaInfo:
    duration: float
    width: int
    height: int
    has_audio: bool
    size_bytes: int


@dataclass(frozen=True)
class EncodeResult:
    path: Path
    size_bytes: int
    duration: float
    passthrough: bool = False


@dataclass(frozen=True)
class _Source:
    info: MediaInfo
    video: int
    audio: int | None
    copy_compatible: bool


# Only accept self-contained media containers. In particular, never load URLs
# or follow playlists when a dropped file turns out to contain text.
_INPUT = ["-protocol_whitelist", "file", "-format_whitelist",
          "mov,matroska,webm,avi,flv,mpeg,mpegts,asf,ogg,hevc,h264,m4v"]
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def tool_path(name: str) -> str:
    if name not in ("ffmpeg", "ffprobe"):
        raise ValueError("Unknown media tool")
    executable = name + (".exe" if os.name == "nt" else "")
    if getattr(sys, "frozen", False):
        roots = [Path(sys.executable).parent, Path(getattr(sys, "_MEIPASS", sys.executable)).resolve()]
    else:
        roots = [Path(__file__).resolve().parent.parent]
    for root in roots:
        candidate = root / "bin" / executable
        if candidate.is_file():
            return str(candidate)
    if not getattr(sys, "frozen", False):
        installed = shutil.which(executable)
        if installed:
            return installed
    raise ClipFitError(f"ClipFit cannot find {name}. Please reinstall the complete app.")


def _read_tool(name: str, args: list[str], timeout: float) -> bytes:
    try:
        proc = subprocess.run([tool_path(name), "-v", "error", *args],
                              stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=timeout, creationflags=_NO_WINDOW)
    except subprocess.TimeoutExpired as exc:
        raise ClipFitError("Reading the video took too long. Try another local video.") from exc
    except OSError as exc:
        raise ClipFitError(f"Could not start {name}: {exc}") from exc
    if proc.returncode:
        raise ClipFitError("Could not read this video. Check that the file is complete and supported.")
    return proc.stdout


def _inspect(path: Path) -> _Source:
    if not path.is_file():
        raise ClipFitError("Choose a video file on this computer.")
    fields = ("format=duration:format_tags=major_brand:stream=index,codec_type,codec_name,pix_fmt,width,height,duration:"
              "stream_disposition=attached_pic,default:stream_side_data=rotation")
    raw = _read_tool("ffprobe", [*_INPUT, "-show_entries", fields,
                                 "-of", "json", "-i", str(path)], 45)
    try:
        meta = json.loads(raw)
        streams = meta["streams"]
        videos = [s for s in streams if s["codec_type"] == "video"
                  and not s.get("disposition", {}).get("attached_pic")]
        if not videos:
            raise ClipFitError("This file has no playable video track.")
        video = max(videos, key=lambda s: s.get("disposition", {}).get("default", 0))
        audio = max((s for s in streams if s["codec_type"] == "audio"),
                    key=lambda s: s.get("disposition", {}).get("default", 0), default=None)
        seconds = video.get("duration")
        if seconds in (None, "N/A", "0.000000"):
            seconds = meta["format"]["duration"]
        duration = float(seconds)
        width, height = int(video["width"]), int(video["height"])
        if not math.isfinite(duration) or duration <= 0 or min(width, height) <= 0:
            raise ValueError("invalid dimensions or duration")
        rotation = next((int(s["rotation"]) for s in video.get("side_data_list", [])
                         if "rotation" in s), 0)
        if rotation % 180 == 90:
            width, height = height, width
        info = MediaInfo(duration, width, height, audio is not None, path.stat().st_size)
        brand = meta.get("format", {}).get("tags", {}).get("major_brand", "").strip()
        copy_compatible = (
            brand in {"isom", "iso2", "iso3", "iso4", "iso5", "iso6", "mp41", "mp42", "avc1"}
            and video.get("codec_name") == "h264"
            and video.get("pix_fmt") in {"yuv420p", "yuvj420p"}
            and (audio is None or audio.get("codec_name") == "aac")
            and len(streams) == (1 if audio is None else 2)
        )
        return _Source(info, int(video["index"]), None if audio is None else int(audio["index"]), copy_compatible)
    except (KeyError, ValueError, TypeError, OSError) as exc:
        raise ClipFitError("Could not determine the video dimensions or duration.") from exc


def probe(source: str | Path) -> MediaInfo:
    return _inspect(Path(source).resolve()).info


def thumbnail(source: str | Path, *, at: float = 0, width: int = 320) -> bytes:
    path = Path(source).resolve()
    stream = _inspect(path)
    if not math.isfinite(at) or at < 0 or not 1 <= width <= 2048:
        raise ClipFitError("Choose a valid preview time and size.")
    at = min(at, max(0, stream.info.duration - 0.001))
    # Keep the preceding keyframe and decode through the seek point. Sampling
    # at time zero on the shifted timeline returns the frame visible there,
    # even if no frame begins in the remaining fraction of a second.
    sample = "fps=1000:start_time=0:round=up:eof_action=pass"
    # Cap both dimensions to avoid a huge allocation on an unusually tall video.
    scale = f"scale={width}:{width}:force_original_aspect_ratio=decrease"
    data = _read_tool("ffmpeg", ["-nostdin", *_INPUT, "-ss", f"{at:.6f}", "-noaccurate_seek", "-i", str(path),
                                  "-map", f"0:{stream.video}", "-frames:v", "1", "-vf", f"{sample},{scale}",
                                  "-threads", "1", "-c:v", "png", "-f", "image2pipe", "pipe:1"], 30)
    if not data:
        raise ClipFitError("No preview is available at this time.")
    return data


def _check_cancel(event: threading.Event | None) -> None:
    if event is not None and event.is_set():
        raise Cancelled("Export cancelled.")


def _run(args: list[str], work: Path, duration: float, update: Callable[[float], None],
         cancel: threading.Event | None) -> None:
    command = [tool_path("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error",
               "-nostats", "-progress", "pipe:1", "-y", *args]
    _check_cancel(cancel)
    with (work / "ffmpeg.log").open("wb") as log:
        with subprocess.Popen(command, cwd=work, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=log, creationflags=_NO_WINDOW) as proc:
            events: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()
            def read_progress():
                try:
                    for line in proc.stdout:
                        if line.startswith(b"out_time_us="):
                            events.put(line.partition(b"=")[2].strip())
                finally:
                    events.put(None)

            reader = threading.Thread(target=read_progress, daemon=True)
            reader.start()
            try:
                while True:
                    _check_cancel(cancel)
                    try:
                        stamp = events.get(timeout=0.12)
                    except queue.Empty:
                        continue
                    if stamp is None:
                        break
                    if stamp.isdigit():
                        update(min(1.0, int(stamp) / (1_000_000 * duration)))
                proc.wait()
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                reader.join()
            _check_cancel(cancel)
            if proc.returncode:
                raise ClipFitError("Encoding failed. Check the video, available disk space, and output folder.")


def _publish(staged: Path, destination: Path, overwrite: bool) -> None:
    if overwrite:
        os.replace(staged, destination)
    elif os.name == "nt":
        # On Windows rename refuses to replace an existing file, including FAT
        # drives where hard links are unavailable.
        os.rename(staged, destination)
    else:
        os.link(staged, destination)


def encode(source: str | Path, destination: str | Path, max_bytes: int, *,
           start: float = 0, end: float | None = None,
           progress: Callable[[float], None] | None = None,
           cancel: threading.Event | None = None, overwrite: bool = False) -> EncodeResult:
    """Export an H.264 MP4 within max_bytes. progress receives values from 0 to 1."""
    _check_cancel(cancel)
    path = Path(source).resolve()
    # Resolve the directory only. Replacing a destination symlink must never
    # overwrite an unrelated file at its target.
    requested = Path(destination)
    dest = requested.parent.resolve() / requested.name
    if dest.suffix.lower() != ".mp4" or not dest.parent.is_dir():
        raise ClipFitError("Select an MP4 file in an existing output folder.")
    if dest.is_symlink() or (dest.exists() and path.exists() and dest.samefile(path)):
        raise ClipFitError("Save to a new file, separate from your original video.")
    if os.path.lexists(dest) and (not overwrite or not dest.is_file()):
        raise ClipFitError("The output already exists. Choose a different file name.")
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise ClipFitError("The size limit is too small. Increase the limit or shorten the clip.")

    details = _inspect(path)
    info = details.info
    end = info.duration if end is None else end
    if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end <= info.duration + 0.001):
        raise ClipFitError("Trim times must be inside the video, with the end after the start.")
    duration = min(info.duration, end) - start
    if duration <= 0:
        raise ClipFitError("Select a longer clip.")
    budget = int((max_bytes * 0.96 - 2048) * 8 / duration)
    audio_rate = min(128000, max(24000, int(budget * 0.15))) if info.has_audio else 0
    video_rate = min(50_000_000, budget - audio_rate)
    last_value = -1.0

    def report(value: float):
        nonlocal last_value
        if progress and value > last_value:
            last_value = value
            progress(value)

    report(0)
    try:
        with tempfile.TemporaryDirectory(prefix=".clipfit-", dir=dest.parent) as temp:
            work = Path(temp)
            staged = work / "encoded.mp4"
            if details.copy_compatible and start == 0 and end >= info.duration and info.size_bytes <= max_bytes:
                with path.open("rb") as src, staged.open("wb") as out:
                    copied = 0
                    while chunk := src.read(1024 * 1024):
                        _check_cancel(cancel)
                        out.write(chunk)
                        copied += len(chunk)
                        if copied > info.size_bytes:
                            raise ClipFitError("The source video changed during export. Please try again.")
                        report(0.98 * copied / info.size_bytes)
                _check_cancel(cancel)
                verify = _inspect(staged)
                if verify.info != info or not verify.copy_compatible:
                    raise ClipFitError("The source video changed during export. Please try again.")
                _check_cancel(cancel)
                _publish(staged, dest, overwrite)
                report(1)
                return EncodeResult(dest, copied, info.duration, passthrough=True)
            if video_rate < 24_000:
                raise ClipFitError("This clip is too long for the selected limit. Trim it or use a larger size.")
            for attempt in range(3):
                # Reduce dimensions when there are too few bits to represent
                # all source pixels. Preserve portrait/landscape orientation.
                edge = min(1920, max(320, int(math.sqrt(video_rate / 0.85))))
                vf = (f"scale=w='min(iw,{edge})':h='min(ih,{edge})':"
                      "force_original_aspect_ratio=decrease:force_divisible_by=2,format=yuv420p")
                common = [*_INPUT, "-ss", f"{start:.6f}", "-i", str(path),
                          "-t", f"{duration:.6f}", "-map", f"0:{details.video}", "-vf", vf,
                          "-c:v", "libx264", "-threads", "4", "-preset", "fast",
                          "-b:v", str(video_rate), "-passlogfile", "clipfit-pass",
                          "-map_metadata", "-1", "-map_chapters", "-1"]
                base = 1 - 0.15 ** attempt
                span = 0.85 * (1 - base)
                _run([*common, "-an", "-pass", "1", "-f", "null", os.devnull],
                     work, duration, lambda f: report(base + span * 0.30 * f), cancel)
                audio = (["-map", f"0:{details.audio}", "-c:a", "aac", "-ac", "2",
                          "-b:a", str(audio_rate)] if info.has_audio else ["-an"])
                _run([*common, *audio, "-pass", "2", "-movflags", "+faststart", str(staged)],
                     work, duration, lambda f: report(base + span * (0.30 + 0.70 * f)), cancel)
                size = staged.stat().st_size
                if 0 < size <= max_bytes:
                    verified = _inspect(staged).info
                    if abs(verified.duration - duration) > max(0.5, duration * 0.01):
                        raise ClipFitError("The exported duration did not match the selected clip.")
                    _check_cancel(cancel)
                    _publish(staged, dest, overwrite)
                    report(1)
                    return EncodeResult(dest, size, verified.duration)
                video_rate = int((video_rate + audio_rate) * (max_bytes / max(size, 1)) * 0.90 - audio_rate)
                if video_rate < 24_000:
                    break
            raise ClipFitError("The clip could not fit this limit. Trim it or increase the maximum size.")
    except OSError as exc:
        raise ClipFitError(f"Could not save the export. Check the output folder and free space. {exc.strerror or ''}") from exc
