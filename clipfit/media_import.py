"""Local import classification and bounded conversion of animated images."""
from __future__ import annotations

import math
import json
from pathlib import Path
import re
import tempfile

from PIL import Image, ImageOps, UnidentifiedImageError

from . import engine

PHOTO_EXTENSIONS = {
    ".jpg", ".jpeg", ".jfif", ".jpe", ".png", ".apng", ".bmp", ".dib", ".webp",
    ".tif", ".tiff", ".avif", ".gif", ".ico", ".jp2", ".j2k",
}
IMAGE_TYPES = ("JPEG", "PNG", "BMP", "DIB", "WEBP", "TIFF", "AVIF", "GIF", "ICO", "JPEG2000")
_ANIMATED_TYPES = ("PNG", "WEBP", "AVIF", "GIF")


def local_media_path(source):
    """Reject links, device paths and network shares before opening anything."""
    def check(value):
        value = str(value).replace("\\", "/")
        drive = re.match(r"^//\?/[A-Za-z]:/", value)
        if ((value.startswith("//") and not drive)
                or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", value)):
            raise engine.ClipFitError("Choose a file stored on this computer.")
    check(source)
    path = Path(source).resolve()
    check(path)
    if not path.is_file():
        raise engine.ClipFitError("File not found. Choose a local video, photo or audio file.")
    return path


def image_kind(path):
    """Look at the decoded file header, not the user-facing extension."""
    try:
        with Image.open(path, formats=IMAGE_TYPES) as image:
            if getattr(image, "n_frames", 1) > 1:
                if image.format not in _ANIMATED_TYPES:
                    raise engine.ClipFitError(
                        "This photo has multiple pages. Export its pages as individual images first."
                    )
                # GIF already has a working native FFmpeg decoder; keep it as a video.
                return "video" if image.format == "GIF" else "animation"
            return "still"
    except (UnidentifiedImageError, FileNotFoundError, PermissionError, IsADirectoryError):
        return "video"
    except Image.DecompressionBombError as exc:
        raise engine.ClipFitError("This image is too large to import. Try a smaller copy.") from exc


def animation_clip(source, target, stop=None):
    """Make one editable playback cycle from Pillow-composited frames.

    The only concat manifest is authored here from numeric filenames in a new
    temporary folder. It never contains paths or commands from imported data.
    """
    target = Path(target)
    if target.exists() or Path(source).resolve() == target.resolve():
        raise engine.ClipFitError("Choose a new output file for the animation.")
    with tempfile.TemporaryDirectory(prefix="clipfit-animation-", dir=target.parent) as tmp:
        folder = Path(tmp)
        with Image.open(source, formats=_ANIMATED_TYPES) as animation:
            first = 1 if animation.format == "PNG" and animation.info.get("default_image") else 0
            count = animation.n_frames - first
            if not 1 <= count <= 1200:
                raise engine.ClipFitError("This animation has too many frames. Try an MP4 copy.")
            timeline = ["ffconcat version 1.0"]
            duration, staging_bytes = 0., 0
            for index in range(count):
                engine._check_cancel(stop)
                animation.seek(first + index)
                animation.load()  # Pillow loads WebP frame timing together with the pixels.
                delay = animation.info.get("duration", 100)
                if not isinstance(delay, (int, float)) or not math.isfinite(delay) or delay <= 0:
                    delay = 100
                delay = max(0.04, delay / 1000)
                duration += delay
                if duration > 180:
                    raise engine.ClipFitError("This animation is over 3 minutes. Try an MP4 copy.")
                frame = ImageOps.exif_transpose(animation).convert("RGBA")
                frame.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
                background = Image.new("RGB", frame.size, "black")
                background.paste(frame, mask=frame.getchannel("A"))
                name = f"frame-{index:04d}.png"
                target_frame = folder / name
                background.save(target_frame, compress_level=2)
                staging_bytes += target_frame.stat().st_size
                if staging_bytes > 256 * 1024 * 1024:
                    raise engine.ClipFitError("This animation needs too much working space. Try an MP4 copy.")
                timeline.extend((f"file {name}", f"duration {delay:.6f}"))
            # The concat demuxer needs a final repeated item to use the last delay.
            timeline.append(f"file {name}")
        manifest = folder / "frames.ffconcat"
        manifest.write_text("\n".join(timeline) + "\n", encoding="ascii")
        output = folder / "converted.mp4"
        engine._run(
            ["-protocol_whitelist", "file", "-f", "concat", "-safe", "1", "-i", str(manifest),
             "-t", f"{duration:.6f}", "-vf", "fps=25,pad=ceil(iw/2)*2:ceil(ih/2)*2",
             "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-pix_fmt", "yuv420p",
             "-movflags", "+faststart", str(output)],
            folder, duration, lambda _: None, stop,
        )
        engine._check_cancel(stop)
        engine._publish(output, target, overwrite=False)


def audio_only_duration(source):
    """Return audio length only when no real video stream is present."""
    try:
        path = local_media_path(source)
        raw = engine._read_tool("ffprobe", [*engine._MUSIC_INPUT, "-show_entries",
                               "stream=codec_type:stream_disposition=attached_pic",
                               "-of", "json", "-i", str(path)], 30)
        tracks = json.loads(raw).get("streams", [])
        if any(s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
               for s in tracks):
            return None
        if any(s.get("codec_type") == "audio" for s in tracks):
            return engine.probe_music(path)
    except (engine.ClipFitError, OSError, ValueError):
        return None
    return None
