"""Exercise the editor's real filters, timeline timing and rendered MP4 files."""
from io import BytesIO
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest

from PIL import Image, ImageChops, ImageStat

from clipfit import engine, inspector, project, sequence


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg unavailable")
class EditingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.folder = Path(cls.temp.name)
        cls.input = cls.folder / "Original footage.mp4"
        subprocess.run([
            "ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
            "testsrc2=duration=2:size=320x180:rate=24", "-f", "lavfi", "-i",
            "sine=frequency=421:duration=2", "-c:v", "libx264", "-threads", "2",
            "-pix_fmt", "yuv420p", "-c:a", "aac", str(cls.input),
        ], check=True)
        cls.clip = project.new_clip(cls.input)

    def test_effect_names_swatches_and_final_multiclip_export(self):
        self.assertEqual(inspector.EFFECTS, tuple(sequence._EFFECTS))
        first = Image.open(BytesIO(engine.thumbnail(self.input, width=96))).convert("RGB")
        clips = []
        for i, name in enumerate(inspector.EFFECTS):
            with self.subTest(effect=name):
                self.assertEqual(inspector._preview(first, name).size, first.size)
                # Include both direct filters and filters blended with original frames.
                clips.append(dict(self.clip, start=.2, end=.6, effect=name,
                                  intensity=.6 if i % 2 else 1.,
                                  transition=sequence.TRANSITIONS[i % len(sequence.TRANSITIONS)]))
        dest = self.folder / "Effect reel.mp4"
        progress = []
        result = sequence.render(clips, [], dest, 2_000_000, progress=progress.append)
        self.assertFalse(result.passthrough)
        self.assertLessEqual(result.size_bytes, 2_000_000)
        self.assertAlmostEqual(result.duration, .4*len(clips), delta=.12)
        self.assertTrue(engine.probe(dest).has_audio)
        self.assertAlmostEqual(progress[-1], 1.)
        subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(dest), "-f", "null", "-"],
                       check=True)

    def test_transition_preview_and_single_clip_export(self):
        for name in sequence.TRANSITIONS:
            if name == "Cut":
                continue
            with self.subTest(transition=name):
                clip = dict(self.clip, transition=name)
                for t in (0., .225, .5):
                    image = Image.open(BytesIO(sequence.frame(clip, [], t, t, width=320)))
                    brightness = ImageStat.Stat(image.convert("L")).mean[0]
                    if t == 0.:
                        self.assertLess(brightness, 4)
                    elif t < .45:
                        self.assertTrue(12 < brightness < 100, (name, brightness))
                    else:
                        self.assertGreater(brightness, 100)
                # The original MP4 fits the cap, but its intro must still be rendered.
                dest = self.folder / (name + ".mp4")
                result = sequence.render([clip], [], dest, 1_000_000)
                self.assertFalse(result.passthrough)
                first = Image.open(BytesIO(engine.thumbnail(dest, at=0., width=160)))
                self.assertLess(ImageStat.Stat(first.convert("L")).mean[0], 5)
                self.assertAlmostEqual(result.duration, self.clip["duration"], delta=.1)

    def test_title_stickers_speed_and_rotation(self):
        overlays = [dict(text="★ ♥ ✓ →", start=.2, end=.65, position="Center",
                         size=75, color="#ffffff")]
        clip = dict(self.clip, rotate=90, flip=True, speed=2., zoom=1.25,
                    brightness=.1, contrast=1.25, volume=.5, fade=.1)
        for t, visible in ((.1, False), (.4, True), (.8, False)):
            def render_frame(rows):
                return Image.open(BytesIO(sequence.frame(clip, rows, t, t*2, width=320))).convert("RGB")
            photo = render_frame(overlays)
            self.assertEqual(photo.size, (180, 320))
            self.assertEqual(bool(ImageChops.difference(photo, render_frame([])).getbbox()), visible)
        dest = self.folder / "Portrait.mp4"
        result = sequence.render([clip], overlays, dest, 1_000_000)
        self.assertAlmostEqual(result.duration, 1., delta=.1)
        info = engine.probe(dest)
        self.assertEqual((info.width, info.height), (180, 320))
        self.assertTrue(info.has_audio)

    def test_cancellation_invalid_settings_and_original_file_protection(self):
        dest = self.folder / "Keep this.mp4"
        dest.write_bytes(b"previous export")
        event = threading.Event()
        with self.assertRaises(engine.Cancelled):
            sequence.render([dict(self.clip, effect="Blur")], [], dest, 450_000, overwrite=True,
                            progress=lambda _: event.set(), cancel=event)
        self.assertEqual(dest.read_bytes(), b"previous export")
        for option in (dict(speed=0), dict(effect="Other"), dict(transition="Other")):
            with self.assertRaises(engine.ClipFitError):
                sequence.render([dict(self.clip, **option)], [], dest, 450_000, overwrite=True)
        original = self.input.read_bytes()
        with self.assertRaises(engine.ClipFitError):
            sequence.render([self.clip, self.clip], [], self.input, 450_000, overwrite=True)
        self.assertEqual(self.input.read_bytes(), original)
