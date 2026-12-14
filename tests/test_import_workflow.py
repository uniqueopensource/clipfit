"""Local editor import tests that run without a desktop display."""
from pathlib import Path
import shutil
import tempfile
import threading
import unittest

from PIL import Image

from clipfit import engine, studio


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "Media tools required")
class ImportWorkflow(unittest.TestCase):
    def test_bad_selection_does_not_discard_good_still_or_default_duration(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            good = folder / "A photo with spaces.png"
            bad = folder / "Incomplete MP4.mp4"
            Image.new("RGB", (67, 33), "teal").save(good)
            bad.write_bytes(b"Incomplete MP4.")
            original = good.read_bytes()
            clips, errors = studio.prepare_import((bad, good), folder, threading.Event(), photo_duration=2.5)
            self.assertEqual(len(clips), 1)
            self.assertEqual(errors[0][0], bad.name)
            clip, thumbnail = clips[0]
            self.assertTrue(clip["photo"])
            self.assertAlmostEqual(clip["duration"], 2.5, delta=.05)
            self.assertEqual(thumbnail.size, (104, 58))
            self.assertEqual(good.read_bytes(), original)

    def test_cancelling_before_import_keeps_sources_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            good = folder / "Still.png"
            Image.new("RGB", (18, 18)).save(good)
            stop = threading.Event()
            stop.set()
            with self.assertRaises(engine.Cancelled):
                studio.prepare_import((good,), folder, stop)
            self.assertEqual(list(folder.iterdir()), [good])


if __name__ == "__main__":
    unittest.main()
