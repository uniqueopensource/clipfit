"""Original, local motion backgrounds for a six-second project."""
from __future__ import annotations

import io
from functools import lru_cache
from math import cos, sin, tau
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from .engine import ClipFitError, tool_path


STOCK = {
    "Sunset Lake": "A slow push toward a mountain sunset.",
    "Blue Tide": "Turquoise waves rolling past a bright horizon.",
    "Aurora": "Violet and mint light drifting across the night sky.",
    "Rose Glow": "Soft rose and gold lights floating out of focus.",
}
_W, _H = 640, 360
_SIZE = (_W, _H)
_FRAMES = 144


def _gradient(top, bottom):
    return ImageOps.colorize(Image.linear_gradient("L"), top, bottom).resize(_SIZE)


def _sunset():
    base = (Path(sys.executable).parent if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parents[1] / "packaging")
    with Image.open(base / "assets" / "Sample.png") as image:
        scene = image.convert("RGB")
    w, h = scene.size

    def draw(t):
        # Smooth pan and zoom with subpixel bounds.
        border = .12 * (.5 - .5 * cos(t * tau / 2))
        bounds = (w * border * .62, h * border * .46,
                  w * (1 - border * .38), h * (1 - border * .54))
        return scene.transform((1280, 720), Image.Transform.EXTENT, bounds,
                               Image.Resampling.BILINEAR)

    return draw


def _ocean():
    sky = _gradient("#3185c7", "#fffde3")
    sky.paste(_gradient("#3185c7", "#d5fff7").resize((_W, 147)), (0, 0))
    sun = ImageDraw.Draw(sky)
    sun.ellipse((392, 40, 469, 117), fill="#fff8cc")
    colors = ("#287da9", "#159eb5", "#31c9c5", "#1ca7ae", "#07849e", "#15578b")

    def draw(t):
        frame = sky.copy()
        pen = ImageDraw.Draw(frame)
        for i, color in enumerate(colors):
            a = tau * t * (1 if i % 2 else -1) + 2.3 * i
            points = [(x, 139 + i * 38 + (5 + i * 2.4) * sin(a + x / 67)
                       + 3 * sin(x / 27 + 2 * a)) for x in range(0, _W+1, 4)]
            pen.polygon(points + [(_W, _H), (0, _H)], fill=color)
            pen.line(points, fill="#a5f3e5", width=2)
            for j in range(12):
                x = (j * 173 + i * 83 + sin(a + j) * 26) % _W
                y = points[int(x / 4)][1] + 8 + (j * 7) % 21
                pen.line((x, y, x + 6 + 9 * (1 + cos(a + j)), y),
                         fill="#77ded9", width=1)
        return frame.filter(ImageFilter.GaussianBlur(0.8))

    return draw


def _aurora():
    sky = _gradient("#0c1035", "#4a228e")
    rng = random.Random(217)
    pen = ImageDraw.Draw(sky)
    for _ in range(160):
        x, y = rng.randrange(_W), rng.randrange(_H)
        pen.point((x, y), fill=rng.choice(("#9690b8", "#ffffff", "#d7ccfa")))
    for i, color in enumerate(("#2b2058", "#111536")):
        points = [(x, 289 + 32*i + 22*sin(x/111 + i) + rng.randint(-12, 13))
                  for x in range(0, _W+1, 8)]
        pen.polygon(points + [(_W, _H), (0, _H)], fill=color)

    def draw(t):
        wave = Image.new("RGB", _SIZE)
        pen = ImageDraw.Draw(wave)
        for i, color in enumerate(("#712ece", "#384fff", "#23ceb8")):
            phase = tau*t + i*.56
            rim = [(x, 119 + i*28 + 47*sin(x/124 + phase) + 16*sin(x/48 - phase))
                   for x in range(-16, _W+17, 4)]
            pen.line(rim, fill=color, width=28)
            pen.line(rim, fill="#e9e8ff", width=3)
        haze = wave.filter(ImageFilter.GaussianBlur(24))
        return ImageChops.add(sky, ImageChops.blend(haze, wave.filter(
            ImageFilter.GaussianBlur(4)), .35))

    return draw


def _glow():
    sky = _gradient("#421958", "#ed686f")
    rng = random.Random(92)
    lights = [(rng.uniform(0, _W), rng.uniform(0, _H), rng.randrange(7, 55),
               rng.random()*tau, rng.choice(("#ffad7d", "#ffd1ae", "#f687cb")))
              for _ in range(36)]

    def draw(t):
        layer = Image.new("RGB", _SIZE)
        pen = ImageDraw.Draw(layer, "RGBA")
        for x, y, radius, phase, color in lights:
            a = tau*t + phase
            cx, cy = x + 34*sin(a), y + 22*cos(a)
            pen.ellipse((cx-radius, cy-radius, cx+radius, cy+radius),
                        fill=color + f"{int(57 + 29 * sin(a)):02x}")
        blur = layer.filter(ImageFilter.GaussianBlur(4))
        return ImageChops.add(sky, blur)

    return draw


def _scene(name):
    choices = {"Sunset Lake": _sunset, "Blue Tide": _ocean,
               "Aurora": _aurora, "Rose Glow": _glow}
    if name not in choices:
        raise ClipFitError("Choose a background from the stock clips.")
    return choices[name]()


@lru_cache(maxsize=4)
def poster(name: str) -> bytes:
    """Return the actual opening frame as a small PNG for the stock picker."""
    image = _scene(name)(0).resize((104, 58), Image.Resampling.LANCZOS)
    data = io.BytesIO()
    image.save(data, format="PNG")
    return data.getvalue()


def generate(name: str, target: Path) -> None:
    """Render only the selected background, publishing the completed clip atomically."""
    draw = _scene(name)
    target = Path(target)
    if target.suffix.lower() != ".mp4" or not target.parent.is_dir():
        raise ClipFitError("Select an MP4 in an existing folder for this clip.")
    width, height = draw(0).size
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".clipfit-stock-") as folder:
        staged = Path(folder) / "background.mp4"
        cmd = [tool_path("ffmpeg"), "-nostdin", "-v", "error", "-f", "rawvideo",
               "-pix_fmt", "rgb24", "-s", f"{width}x{height}", "-r", "24",
               "-i", "pipe:0", "-an", "-vf", "scale=1280:720,format=yuv420p",
               "-c:v", "libx264", "-threads", "3", "-preset", "veryfast",
               "-crf", "18", "-movflags", "+faststart", str(staged)]
        try:
            with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
                try:
                    with proc.stdin:
                        for number in range(_FRAMES):
                            proc.stdin.write(draw(number / _FRAMES).tobytes())
                    if proc.wait(timeout=30) or not staged.stat().st_size:
                        raise ClipFitError("Could not create the selected motion clip.")
                finally:
                    if proc.poll() is None:
                        proc.kill()
            os.replace(staged, target)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ClipFitError("Could not create the selected motion clip. Check free disk space.") from exc
