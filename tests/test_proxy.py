"""Verify the low-latency playback path independently of size-limited export."""
import array
from io import BytesIO
import math
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from PIL import Image

from clipfit import engine, project, sequence


def ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", *args],
                          check=True, stdout=subprocess.PIPE).stdout


def sound_file(path):
    return array.array("h", ffmpeg("-i", str(path), "-vn", "-ac", "1", "-ar", "8000",
                                   "-f", "s16le", "-"))


def tone(samples, frequency, at):
    count = 1600
    start = round(at * 8000)
    data = samples[start:start + count]
    step = math.tau * frequency / 8000
    return 2/count * math.hypot(sum(sample * math.sin(i*step) for i, sample in enumerate(data)),
                                sum(sample * math.cos(i*step) for i, sample in enumerate(data)))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg unavailable")
class PlaybackProxyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        cls.music = folder / "Extra music.wav"
        src = folder / "Original footage.mp4"
        silent = folder / "Closing shot.mp4"
        ffmpeg("-f", "lavfi", "-i", "color=red:s=960x540:r=24:d=2",
               "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
               "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast", "-c:a", "aac", str(src))
        ffmpeg("-f", "lavfi", "-i", "color=blue:s=320x180:r=24:d=1",
               "-c:v", "libx264", "-threads", "2", str(silent))
        ffmpeg("-f", "lavfi", "-i", "sine=frequency=880:duration=2", str(cls.music))
        cls.opening, cls.closing = project.new_clip(src), project.new_clip(silent)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name) / "Playback cache.mp4"

    def test_playback_skips_second_encode_and_rescales_plain_video(self):
        with patch.object(engine, "encode", side_effect=AssertionError("Two-pass export used")):
            result = sequence.render([self.opening], [], self.dest, 1, proxy=True)
        self.assertGreater(result.size_bytes, 1)
        self.assertFalse(result.passthrough)
        info = engine.probe(self.dest)
        self.assertEqual((info.width, info.height), (640, 360))
        self.assertAlmostEqual(info.duration, 2., delta=.08)
        self.assertGreater(tone(sound_file(self.dest), 440, .4), 1000)
        self.assertEqual(list(self.dest.parent.iterdir()), [self.dest])

    def test_picture_effects_music_timing_and_progress(self):
        # One second of grayscale footage followed by a silent blue shot.
        clips = [dict(self.opening, effect="Mono", speed=2.), self.closing]
        music = dict(music=self.music, music_start=.4, music_end=1.2, music_offset=.6,
                     music_volume=.6, original_volume=.45)
        rows = [dict(text="Preview", start=1.2, end=1.8, position="Center", size=72)]
        progress = []
        sequence.render(clips, rows, self.dest, 1, proxy=True, aspect="9:16", fit="fill",
                        progress=progress.append, **music)
        self.assertEqual(progress, sorted(progress))
        self.assertEqual((progress[0], progress[-1]), (0., 1.))
        info = engine.probe(self.dest)
        self.assertEqual((info.width, info.height), (360, 640))
        self.assertAlmostEqual(info.duration, 2., delta=.08)
        picture = lambda t: Image.open(BytesIO(engine.thumbnail(self.dest, at=t, width=640))).convert("RGB")
        rgb = picture(.5).getpixel((110, 130))
        self.assertLess(max(rgb)-min(rgb), 10)
        blue = picture(1.5)
        self.assertGreater(blue.getpixel((110, 130))[2], 200)
        self.assertGreater(blue.getchannel("R").getextrema()[1], 200)
        self.assertLess(picture(1.9).getchannel("R").getextrema()[1], 40)
        samples = sound_file(self.dest)
        self.assertGreater(tone(samples, 440, .1), 500)
        self.assertLess(tone(samples, 880, .1), 100)
        self.assertGreater(tone(samples, 440, .7), 500)
        self.assertGreater(tone(samples, 880, .7), 500)
        self.assertLess(tone(samples, 440, 1.1), 100)
        self.assertGreater(tone(samples, 880, 1.1), 500)
        self.assertLess(tone(samples, 880, 1.6), 100)
        # A standard export still respects the requested cap and the same mix.
        output = self.dest.with_name("Full quality.mp4")
        export = sequence.render(clips, rows, output, 160_000, aspect="9:16", fit="fill", **music)
        self.assertLessEqual(export.size_bytes, 160_000)
        final = sound_file(output)
        for t, hz in ((.1, 440), (.7, 440), (.7, 880), (1.1, 880)):
            self.assertAlmostEqual(tone(samples, hz, t), tone(final, hz, t), delta=250)

    def test_silent_and_replaced_sound(self):
        sequence.render([self.closing], [], self.dest, 1, proxy=True)
        self.assertFalse(engine.probe(self.dest).has_audio)
        sequence.render([self.opening], [], self.dest, 1, proxy=True, overwrite=True,
                        music=self.music, music_offset=.5, original_volume=0.)
        audio = sound_file(self.dest)
        self.assertLess(tone(audio, 440, .8), 100)
        self.assertLess(tone(audio, 880, .1), 100)
        self.assertGreater(tone(audio, 880, .8), 1000)

    def test_cancel_does_not_replace_an_existing_proxy(self):
        self.dest.write_bytes(b"previous playback")
        cancel = threading.Event()
        with self.assertRaises(engine.Cancelled):
            sequence.render([self.opening], [], self.dest, 1, proxy=True, cancel=cancel,
                            overwrite=True, progress=lambda f: cancel.set() if f >= .88 else None)
        self.assertEqual(self.dest.read_bytes(), b"previous playback")
        self.assertEqual(list(self.dest.parent.iterdir()), [self.dest])
