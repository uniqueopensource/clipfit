"""Integration checks for copying a compatible MP4 that already fits."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest

from clipfit.engine import Cancelled, encode


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "Requires FFmpeg")
class PassthroughTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.input = Path(cls.temp.name) / "input.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=160x90:rate=12:duration=2", "-c:v", "libx264",
                        "-threads", "1", "-pix_fmt", "yuv420p", str(cls.input)], check=True)

    def test_file_at_exact_limit_preserves_bytes(self):
        dest = self.input.with_name("copy.mp4")
        original = self.input.read_bytes()
        result = encode(self.input, dest, len(original))
        self.assertTrue(result.passthrough)
        self.assertEqual(dest.read_bytes(), original)
        self.assertEqual(result.size_bytes, len(original))

    def test_copy_cancel_preserves_existing_file(self):
        dest = self.input.with_name("cancel.mp4")
        dest.write_bytes(b"prior version")
        cancel = threading.Event()
        def observe(progress):
            if progress > 0:
                cancel.set()

        with self.assertRaises(Cancelled):
            encode(self.input, dest, 100_000, cancel=cancel, progress=observe, overwrite=True)
        self.assertEqual(dest.read_bytes(), b"prior version")

    def test_larger_limit_with_trim_still_encodes(self):
        result = encode(self.input, self.input.with_name("trimmed.mp4"), 100_000, end=1)
        self.assertFalse(result.passthrough)
        self.assertAlmostEqual(result.duration, 1, delta=0.1)
