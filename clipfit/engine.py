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
import time
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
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
    encoder: str = "cpu"


@dataclass(frozen=True)
class _Source:
    info: MediaInfo
    video: int
    audio: int | None
    copy_compatible: bool


# These are picker hints, not an extension gate. All files still go through
# the same local, content-based probe and frame decode.
VIDEO_EXTENSIONS = (
    ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".wmv", ".mpg", ".mpeg",
    ".mts", ".m2ts", ".ts", ".3gp", ".3g2", ".flv", ".f4v", ".asf", ".ogv",
    ".mxf", ".vob", ".dv", ".ivf", ".gif", ".nut", ".rm", ".rmvb", ".wtv",
)
MUSIC_EXTENSIONS = (
    ".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac", ".opus", ".oga", ".wma",
    ".aif", ".aiff", ".caf", ".ac3", ".eac3", ".wv", ".ape", ".mka",
)
VIDEO_PATTERNS = " ".join("*" + ext for ext in VIDEO_EXTENSIONS)
MUSIC_PATTERNS = " ".join("*" + ext for ext in MUSIC_EXTENSIONS)

# Only accept self-contained media containers. In particular, never load URLs
# or follow playlists when a dropped file turns out to contain text.
_INPUT = ["-protocol_whitelist", "file", "-format_whitelist",
          "mov,matroska,webm,avi,flv,mpeg,mpegts,asf,ogg,hevc,h264,m4v,"
          "mxf,dv,ivf,gif,nut,rm,wtv"]
_MUSIC_INPUT = ["-protocol_whitelist", "file", "-format_whitelist",
                "wav,mp3,flac,aac,aiff,caf,ac3,eac3,wv,ape," + _INPUT[-1]]
_SHAPES = {"9:16": (9, 16), "16:9": (16, 9), "4:5": (4, 5), "1:1": (1, 1), "2:3": (2, 3)}
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_STALL_SECONDS = 120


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
        raise ClipFitError("Reading took too long. Copy the complete file to a local folder and try again.") from exc
    except OSError as exc:
        raise ClipFitError(f"Could not start {name}: {exc}") from exc
    if proc.returncode:
        # Never show a raw tool log: it can contain local folder names or metadata.
        error = proc.stderr.lower()
        if b"av1" in error and (b"hardware accelerated" in error or b"decoder" in error):
            raise ClipFitError("Could not decode AV1. Update ClipFit or try an H.264 MP4 copy.")
        if b"not on whitelist" in error or b"not on the whitelist" in error:
            raise ClipFitError("Choose a local video file, not a playlist or link. Try an MP4 or MOV.")
        if b"permission denied" in error:
            raise ClipFitError("ClipFit can't read this file. Check access or try a copy in Downloads.")
        if name == "ffmpeg":
            raise ClipFitError("Could not decode a frame. Check the file plays or try an H.264 MP4 copy.")
        raise ClipFitError("Could not read this file. Check the download is complete or try an H.264 MP4 copy.")
    return proc.stdout


@lru_cache(maxsize=32)
def _recorded_duration(path: Path, index: int, size: int, modified_ns: int) -> float:
    """Recover the exact end of timestamped recordings without a duration header.

    Browser recordings can omit both duration fields. Read packet timestamps,
    not decoded pixels. Keep the scan bounded; never treat a partial scan as a
    complete clip. Size and mtime invalidate the cached result on replacement.
    """
    limit = 250_000
    raw = _read_tool("ffprobe", [*_INPUT, "-select_streams", str(index),
                                 "-read_intervals", f"%+#{limit + 1}",
                                 "-show_entries", "packet=pts_time,duration_time",
                                 "-of", "compact=p=0:nk=1", "-i", str(path)], 30)
    first, last, final_length = math.inf, -math.inf, 0.
    for n, line in enumerate(BytesIO(raw), 1):
        if n > limit:
            raise ValueError("recording has no duration and exceeds packet scan limit")
        pts, length, *_ = line.split(b"|", 2)
        start = float(pts)
        if not math.isfinite(start):
            raise ValueError("missing packet timestamp")
        first = min(first, start)
        if start >= last:
            last = start
            final_length = 0. if length.strip() == b"N/A" else float(length)
    if not math.isfinite(final_length) or final_length <= 0:
        raise ValueError("missing final frame duration")
    return last - first + final_length


def _inspect(path: Path) -> _Source:
    if not path.is_file():
        raise ClipFitError("File not found. Choose a local video file or download it first.")
    try:
        stat = path.stat()
    except OSError as exc:
        raise ClipFitError("Cannot read the file. Check access and try again.") from exc
    if not stat.st_size:
        raise ClipFitError("This file is empty. Finish downloading or recording it first.")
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
            raise ClipFitError("No video track found. To add audio, choose Music track.")
        video = max(videos, key=lambda s: s.get("disposition", {}).get("default", 0))
        audio = max((s for s in streams if s["codec_type"] == "audio"),
                    key=lambda s: s.get("disposition", {}).get("default", 0), default=None)
        width, height = int(video["width"]), int(video["height"])
        for seconds in (video.get("duration"), meta.get("format", {}).get("duration")):
            if seconds not in (None, "N/A") and math.isfinite(float(seconds)) and float(seconds) > 0:
                duration = float(seconds)
                break
        else:
            duration = _recorded_duration(path, int(video["index"]), stat.st_size, stat.st_mtime_ns)
        if not math.isfinite(duration) or duration <= 0 or min(width, height) <= 0:
            raise ValueError("invalid dimensions or duration")
        rotation = next((int(s["rotation"]) for s in video.get("side_data_list", [])
                         if "rotation" in s), 0)
        if rotation % 180 == 90:
            width, height = height, width
        info = MediaInfo(duration, width, height, audio is not None, stat.st_size)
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
        raise ClipFitError("Cannot read the video size or timing. Save a complete MP4 and add it again.") from exc


def probe(source: str | Path) -> MediaInfo:
    return _inspect(Path(source).resolve()).info


def probe_music(source: str | Path) -> float:
    """Return the duration of the first audio track in a local file."""
    path = Path(source).resolve()
    if not path.is_file():
        raise ClipFitError("Choose a music file on this computer.")
    try:
        raw = _read_tool("ffprobe", [*_MUSIC_INPUT, "-select_streams", "a:0",
                                     "-show_entries", "stream=duration:format=duration",
                                     "-of", "json", "-i", str(path)], 45)
        meta = json.loads(raw)
        seconds = meta["streams"][0].get("duration")
        if seconds in (None, "N/A", "0.000000"):
            seconds = meta["format"]["duration"]
        length = float(seconds)
        if not math.isfinite(length) or length <= 0:
            raise ValueError
        return length
    except (ClipFitError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise ClipFitError("Could not read an audio track. Try a complete MP3, WAV, M4A, FLAC or Opus file.") from exc


def _shape_filter(aspect: str, fit: str, edge: int, *, preview: bool = False, max_edge: int = 1920) -> str:
    """Use the same composition for the timeline, quality sample and final file."""
    if fit not in ("fit", "fill"):
        raise ClipFitError("Choose Fit or Fill for the frame.")
    if aspect == "original":
        if preview:
            return f"scale={edge}:{edge}:force_original_aspect_ratio=decrease"
        return (f"scale=w='min(iw,{edge})':h='min(ih,{edge})':"
                "force_original_aspect_ratio=decrease:force_divisible_by=2")
    if aspect not in _SHAPES:
        raise ClipFitError("Choose a supported video shape.")
    x, y = _SHAPES[aspect]
    # Even integer multiples keep the exact requested shape in 4:2:0.
    factor = edge // max(x, y)
    if not preview:
        factor = min(factor, max_edge // x if x > y else (max_edge*9//16) // x)
    factor = max(2, factor // 2 * 2)
    w, h = x * factor, y * factor
    if fit == "fill":
        # Crop before scaling so even an extremely wide input remains bounded.
        # The crop filter centers its window by default. Account for non-square pixels.
        return (f"crop=w='max(2,2*floor(min(iw,ih*{x}/({y}*sar))/2))':"
                f"h='max(2,2*floor(min(ih,iw*sar*{y}/{x})/2))',scale={w}:{h},setsar=1")
    return (f"scale=w='max(2,2*floor(min({w},{h}*dar)/2))':"
            f"h='max(2,2*floor(min({h},{w}/dar)/2))',setsar=1,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black")


def _seek(seconds: float, *, keyframe: bool = False) -> list[str]:
    # Seeking to 0 can return EOF on FLV files whose audio starts before
    # the first video keyframe. At the beginning, just read from the start.
    if seconds == 0:
        return []
    return ["-ss", f"{seconds:.6f}"] + (["-noaccurate_seek"] if keyframe else [])


def thumbnail(source: str | Path, *, at: float = 0, width: int = 320,
              aspect: str = "original", fit: str = "fit") -> bytes:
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
    scale = _shape_filter(aspect, fit, width, preview=True)
    data = _read_tool("ffmpeg", ["-nostdin", *_INPUT, *_seek(at, keyframe=True), "-i", str(path),
                                  "-map", f"0:{stream.video}", "-frames:v", "1", "-vf", f"{sample},{scale}",
                                  "-threads", "1", "-c:v", "png", "-f", "image2pipe", "pipe:1"], 30)
    if not data:
        raise ClipFitError("No preview is available at this time.")
    return data


def _check_cancel(event: threading.Event | None) -> None:
    if event is not None and event.is_set():
        raise Cancelled("Export cancelled.")


def _run(args: list[str], work: Path, duration: float, update: Callable[[float], None],
         cancel: threading.Event | None, *, executable: str | None = None) -> None:
    command = [executable or tool_path("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error",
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
                best = -1
                deadline = time.monotonic() + _STALL_SECONDS
                while True:
                    _check_cancel(cancel)
                    if time.monotonic() >= deadline:
                        raise ClipFitError("Processing stopped making progress. Check your clips and free disk space, then try again.")
                    try:
                        stamp = events.get(timeout=0.12)
                    except queue.Empty:
                        continue
                    if stamp is None:
                        break
                    if stamp.isdigit() and int(stamp) > best:
                        best = int(stamp)
                        deadline = time.monotonic() + _STALL_SECONDS
                        update(min(1.0, best / (1_000_000 * duration)))
                while proc.poll() is None:
                    _check_cancel(cancel)
                    if time.monotonic() >= deadline:
                        raise ClipFitError("The encoder could not finish. Check available disk space and try again.")
                    time.sleep(.025)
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


@dataclass(frozen=True)
class _Sound:
    path: Path
    start: float
    duration: float             # Seconds on the project timeline after speed adjustment.
    offset: float
    volume: float
    speed: float = 1.
    fade: float = 0.
    stream: str = "a:0"
    fade_out_at: float = 0.


def _control(value, low, high):
    if not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise ClipFitError("Check the audio position, trim, speed and volume.")
    return float(value)


def _track_paths(songs, destination):
    """Do not let any imported audio or layer media become the export destination."""
    for row in songs or ():
        if not isinstance(row, dict) or not isinstance(row.get("music"), (Path, str)):
            raise ClipFitError("Choose a music file for each track.")
        if destination.exists():
            path = Path(row["music"]).resolve()
            if path.exists() and path.samefile(destination):
                raise ClipFitError("Save to a new file, separate from your media.")


def _sounds(rows, duration, cancel):
    lengths = {}
    for row in rows:
        _check_cancel(cancel)
        if not isinstance(row, dict) or not isinstance(row.get("music"), (str, Path)):
            raise ClipFitError("Choose a music file for each track.")
        volume = _control(row.get("music_volume", 1.), 0., 2.)
        position = _control(row.get("music_offset", 0.), 0., math.inf)
        if not volume or position >= duration:
            continue
        source = Path(row["music"]).resolve()
        start = _control(row.get("music_start", 0.), 0., math.inf)
        speed = _control(row.get("speed", 1.), .5, 2.)
        fade = _control(row.get("fade", 0.), 0., math.inf)
        stream = row.get("stream_index")
        if stream is not None and (type(stream) is not int or stream < 0):
            raise ClipFitError("Choose an audio stream.")
        # Overlay videos can have embedded sound shorter than their picture.
        # Their streams and video trim have already been checked by the compositor.
        if row.get("video_audio") and row.get("music_end") is not None:
            stop = _control(row["music_end"], start, math.inf)
        else:
            if source not in lengths:
                lengths[source] = probe_music(source)
            length = lengths[source]
            stop = min(length, _control(row["music_end"], start, length+.001)) if row.get("music_end") is not None else length
        if stop <= start:
            raise ClipFitError("Choose a music start and end within the song.")
        length = (stop-start)/speed
        yield _Sound(source, start, min(length, duration-position), position, volume,
                     speed, min(fade, length/2), "a:0" if stream is None else str(stream),
                     length-min(fade, length/2))


_STEREO = "aformat=sample_fmts=fltp:channel_layouts=stereo"


def _mix_graph(sounds, duration, *, camera=None, gain=1., origin=0., stem=False):
    inputs, filters, labels = [], [], []
    if camera is not None:
        filters.append(f"[0:{camera}]aresample=48000:async=1:first_pts=0,{_STEREO},"
                       f"volume={gain:.6f}[camera]")
        labels.append("[camera]")
    for i, sound in enumerate(sounds, 0 if stem else 1):
        length = sound.duration
        inputs.extend([*_MUSIC_INPUT, "-ss", f"{sound.start:.6f}", "-t", f"{length*sound.speed:.6f}",
                       "-threads", "1", "-vn", "-i", str(sound.path)])
        chain = (f"[{i}:{sound.stream}]asetpts=PTS-STARTPTS,aresample=48000,{_STEREO},"
                 f"volume={sound.volume:.6f}")
        if sound.speed != 1:
            chain += f",atempo={sound.speed:.6f}"
        if sound.fade:
            # Place fades in output seconds. A preview may end before fade-out.
            chain += (f",afade=t=in:st=0:d={sound.fade:.6f},"
                      f"afade=t=out:st={sound.fade_out_at:.6f}:d={sound.fade:.6f}")
        filters.append(chain+f",atrim=duration={length:.6f}[song{i}]")
        delay = sound.offset-origin
        if 1/48000 <= delay <= 8:
            # Short delays fit in a bounded sample buffer and need no second
            # source or concat queue. Use sample units for exact placement.
            filters.append(f"[song{i}]adelay={round(delay*48000)}S:all=1[placed{i}]")
            labels.append(f"[placed{i}]")
        elif delay > 8:
            # Stream a silent lead-in instead of holding delayed samples in memory.
            filters.append(f"anullsrc=r=48000:cl=stereo:d={delay:.6f},{_STEREO}[lead{i}]")
            filters.append(f"[lead{i}][song{i}]concat=n=2:v=0:a=1[placed{i}]")
            labels.append(f"[placed{i}]")
        else:
            labels.append(f"[song{i}]")
    mix = "".join(labels)
    if len(labels) > 1:
        mix += f"amix=inputs={len(labels)}:duration=longest:normalize=0,"
    if not stem:
        # Do not change gain when a song ends, or clip before summing every source.
        mix += "alimiter=limit=0.97:level=0:latency=1,"
    mix += f"apad=whole_dur={duration:.6f},atrim=duration={duration:.6f}[sound]"
    return inputs, ["-filter_complex_threads", "2", "-filter_complex", ";".join([*filters, mix]), "-map", "[sound]"]


def _reduce_tracks(sounds, work, cancel):
    """Bound active decoders and Windows command length by mixing in batches."""
    generation = 0
    while len(sounds) > 20 or sum(len(str(s.path))+700 for s in sounds) > 21000:
        merged = []
        # Neighboring time ranges minimize temporary silence in each batch.
        sources = iter(sorted(sounds, key=lambda s: s.offset))
        sound = next(sources, None)
        while sound is not None:
            _check_cancel(cancel)
            batch = [sound]
            size = len(str(sound.path))+700
            sound = next(sources, None)
            while sound and len(batch)<20 and size+len(str(sound.path))+700 <= 21000:
                batch.append(sound)
                size += len(str(sound.path))+700
                sound = next(sources, None)
            if len(batch)==1:
                merged.extend(batch)
                continue
            origin = batch[0].offset
            length = max(s.offset+s.duration for s in batch)-origin
            target = work / f"audio-{generation}-{len(merged)}.mka"
            inputs, graph = _mix_graph(batch, length, origin=origin, stem=True)
            _run([*inputs, *graph, "-c:a", "pcm_f32le", str(target)], work, length, lambda _: None, cancel)
            merged.append(_Sound(target, 0., length, origin, 1.))
        if len(merged) >= len(sounds):
            raise ClipFitError("The audio paths are too long. Move the files to a shorter folder path.")
        sounds = merged
        generation += 1
    return sounds


def _audio_plan(details: _Source, duration: float, music: Path | None,
                music_start: float, music_end: float | None,
                music_volume: float, original_volume: float,
                music_offset: float = 0, songs=None, *, work=None,
                cancel=None) -> tuple[list[str], list[str]]:
    """Mix arbitrary overlapping tracks in project seconds, including legacy music."""
    _control(original_volume, 0., 2.)
    _control(music_volume, 0., 2.)
    _control(music_offset, 0., math.inf)
    rows = list(songs or ())
    if music is not None:
        rows.insert(0, dict(music=music, music_start=music_start, music_end=music_end,
                            music_volume=music_volume, music_offset=music_offset))
    sounds = list(_sounds(rows, duration, cancel))
    camera = details.audio if original_volume else None
    if not sounds and camera is None:
        return [], []
    if not sounds and original_volume == 1:
        return [], ["-map", f"0:{camera}"]
    if work is not None:
        sounds = _reduce_tracks(sounds, work, cancel)
    return _mix_graph(sounds, duration, camera=camera, gain=original_volume)


def _prepare_mix(video_input, inputs, audio_map, work, duration, rate, update, cancel):
    """Keep camera audio and delayed songs out of the video muxer's queues."""
    codec = ["-c:a", "aac", "-ac", "2", "-b:a", str(rate)]
    if not audio_map:
        return inputs, ["-an"]
    if not inputs or "-filter_complex" not in audio_map:
        return inputs, [*audio_map, *codec]
    # On Windows, a full video queue can block the same demuxer that amix
    # needs for its next audio packet. Mix once, then copy the final AAC on
    # every encoding attempt. This also avoids a large uncompressed file.
    mixed = work / "soundtrack.m4a"
    _run([*video_input, *inputs, "-vn", *audio_map, "-t", f"{duration:.6f}",
          *codec, str(mixed)], work, duration, update, cancel)
    return [*_INPUT, "-i", str(mixed)], ["-map", "1:a:0", "-c:a", "copy"]


def _hardware_tool_path():
    if os.name != "nt":
        return None
    if getattr(sys,"frozen",False):
        for root in (Path(sys.executable).parent,Path(getattr(sys,"_MEIPASS",sys.executable)).resolve()):
            p=root/"bin"/"ffmpeg-hw.exe"
            if p.is_file():return str(p)
        return None
    return shutil.which("ffmpeg-hw.exe")


def _mf_encoder_available():
    """Only a successful forced-hardware probe qualifies a Windows encoder."""
    if os.name != "nt":
        return False
    try:
        executable=_hardware_tool_path()
        if executable is None:return False
        result=subprocess.run([executable,"-nostdin","-v","error","-f","lavfi","-i",
                               "color=size=128x128:rate=30:duration=0.1","-c:v","h264_mf",
                               "-hw_encoding","1","-b:v","200000","-frames:v","2",
                               "-f","null",os.devnull],stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                              timeout=8,creationflags=_NO_WINDOW)
        return result.returncode==0
    except (OSError,subprocess.SubprocessError,ClipFitError):
        return False


def encode(source: str | Path, destination: str | Path, max_bytes: int, *,
           start: float = 0, end: float | None = None,
           aspect: str = "original", fit: str = "fit",
           music: str | Path | None = None, music_start: float = 0,
           music_end: float | None = None, music_volume: float = 1.0,
           original_volume: float = 1.0, music_offset: float = 0, songs=None,
           progress: Callable[[float], None] | None = None,
           cancel: threading.Event | None = None, overwrite: bool = False,
           quality: str = "balanced", max_edge: int | None = None,
           frame_rate: int | None = None, preserve_resolution: bool = False,
           hardware_encoding: bool = False) -> EncodeResult:
    """Export an H.264 MP4 within max_bytes. progress receives values from 0 to 1."""
    _check_cancel(cancel)
    if max_edge is not None and (type(max_edge) is not int or max_edge not in (1280,1920,3840)):
        raise ClipFitError("Choose Auto, 720p, 1080p or 4K export resolution.")
    if frame_rate is not None and (type(frame_rate) is not int or frame_rate not in (24,30,60)):
        raise ClipFitError("Choose Auto, 24, 30 or 60 fps.")
    if type(preserve_resolution) is not bool or type(hardware_encoding) is not bool:
        raise ClipFitError("Choose valid export options.")
    ceiling = max_edge or (3840 if preserve_resolution else 1920)
    presets = {"fast": "fast", "balanced": "medium", "detail": "slow"}
    if not isinstance(quality,str) or quality not in presets:
        raise ClipFitError("Choose Fast, Balanced, or Detail export quality.")
    path = Path(source).resolve()
    track = Path(music).resolve() if music is not None else None
    # Resolve the directory only. Replacing a destination symlink must never
    # overwrite an unrelated file at its target.
    requested = Path(destination)
    dest = requested.parent.resolve() / requested.name
    if dest.suffix.lower() != ".mp4" or not dest.parent.is_dir():
        raise ClipFitError("Select an MP4 file in an existing output folder.")
    if dest.is_symlink() or (dest.exists() and path.exists() and dest.samefile(path)):
        raise ClipFitError("Save to a new file, separate from your original video.")
    if track is not None and dest.exists() and track.exists() and dest.samefile(track):
        raise ClipFitError("Save to a new file, separate from your music.")
    songs = list(songs or ())
    _track_paths(songs, dest)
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
            extra_inputs, audio_map = _audio_plan(details, duration, track, music_start, music_end,
                                                  music_volume, original_volume, music_offset, songs,
                                                  work=work, cancel=cancel)
            budget = int((max_bytes * 0.96 - 2048) * 8 / duration)
            audio_rate = min(128000, max(24000, int(budget * 0.15))) if audio_map else 0
            video_rate = min(50_000_000, budget - audio_rate)
            if (details.copy_compatible and start == 0 and end >= info.duration and info.size_bytes <= max_bytes
                    and aspect == "original" and fit in ("fit", "fill") and not extra_inputs and original_volume == 1
                    and frame_rate is None and (max_edge is None or max(info.width,info.height) <= max_edge)):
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
                return EncodeResult(dest, copied, info.duration, passthrough=True, encoder="copy")
            if video_rate < 24_000:
                raise ClipFitError("This clip is too long for the selected limit. Trim it or use a larger size.")
            video_input = [*_INPUT, *_seek(start), "-i", str(path)]
            mixing = bool(extra_inputs)
            extra_inputs, audio = _prepare_mix(
                video_input, extra_inputs, audio_map, work, duration, audio_rate,
                lambda f: report(.08*f), cancel)
            if hardware_encoding and _mf_encoder_available():
                _check_cancel(cancel)
                edge = min(ceiling,max(info.width,info.height)) if preserve_resolution else min(ceiling,max(320,int(math.sqrt(video_rate/.85))))
                vf = _shape_filter(aspect,fit,edge,max_edge=ceiling)+",format=nv12"
                if frame_rate is not None:
                    vf=f"fps={frame_rate},"+vf
                try:
                    _run([*video_input,*extra_inputs,"-t",f"{duration:.6f}","-map",f"0:{details.video}",
                          "-vf",vf,"-c:v","h264_mf","-hw_encoding","1","-b:v",str(video_rate),
                          *audio,"-map_metadata","-1","-map_chapters","-1","-movflags","+faststart",str(staged)],
                         work,duration,lambda f:report(.08+.19*f),cancel,executable=_hardware_tool_path())
                    verified=_inspect(staged).info
                    if (0 < verified.size_bytes <= max_bytes and verified.has_audio==bool(audio_map)
                            and abs(verified.duration-duration)<=max(.5,duration*.01)
                            and (aspect=="original" or verified.width*_SHAPES[aspect][1]==verified.height*_SHAPES[aspect][0])):
                        # Read the complete output, including both streams, before replacing a user's destination.
                        _run([*_INPUT,"-i",str(staged),"-map","0:v:0",*(["-map","0:a:0"] if verified.has_audio else []),
                              "-xerror","-f","null",os.devnull],work,duration,lambda _:None,cancel)
                        _check_cancel(cancel)
                        _publish(staged,dest,overwrite)
                        report(1)
                        return EncodeResult(dest,verified.size_bytes,verified.duration,encoder="gpu")
                except Cancelled:
                    raise
                except (ClipFitError,OSError):
                    pass
                # No partial or oversized GPU result can escape. Retry with the existing CPU encoder.
                staged.unlink(missing_ok=True)
            for attempt in range(3):
                # Reduce dimensions when there are too few bits to represent
                # all source pixels. Preserve portrait/landscape orientation.
                edge = min(ceiling, max(info.width,info.height)) if preserve_resolution else min(ceiling, max(320, int(math.sqrt(video_rate / 0.85))))
                vf = _shape_filter(aspect, fit, edge, max_edge=ceiling) + ",format=yuv420p"
                if frame_rate is not None:
                    vf = f"fps={frame_rate}," + vf
                common = ["-t", f"{duration:.6f}", "-map", f"0:{details.video}", "-vf", vf,
                          "-c:v", "libx264", "-threads", "4", "-preset", presets[quality],
                          "-b:v", str(video_rate), "-passlogfile", "clipfit-pass",
                          "-map_metadata", "-1", "-map_chapters", "-1"]
                base = 1 - (.92 if mixing else 1.) * 0.15 ** attempt
                span = 0.85 * (1 - base)
                _run([*video_input, *common, "-an", "-pass", "1", "-f", "null", os.devnull],
                     work, duration, lambda f: report(base + span * 0.30 * f), cancel)
                _run([*video_input, *extra_inputs, *common, *audio,
                      "-pass", "2", "-movflags", "+faststart", str(staged)],
                     work, duration, lambda f: report(base + span * (0.30 + 0.70 * f)), cancel)
                size = staged.stat().st_size
                if 0 < size <= max_bytes:
                    verified = _inspect(staged).info
                    if verified.has_audio != bool(audio_map):
                        raise ClipFitError("Could not save the selected audio. Check the clip and music times.")
                    if aspect != "original":
                        x, y = _SHAPES[aspect]
                        if verified.width * y != verified.height * x:
                            raise ClipFitError("Could not save the chosen video shape.")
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
