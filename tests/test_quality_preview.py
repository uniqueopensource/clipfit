"""Check the playable preview against its proportional share of the export cap."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from clipfit.engine import probe
from clipfit.preview import make_sample


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "media tools required")
class QualityPreviewTest(unittest.TestCase):
    def test_sample_respects_duration_and_proportional_size(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            source = folder / "camera.mp4"
            preview = folder / "sample.mp4"
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                "testsrc2=size=320x240:rate=24:duration=12", "-c:v", "libx264",
                "-threads", "2", "-preset", "ultrafast", "-crf", "12", str(source),
            ], check=True)
            result = make_sample(source, preview, 250_000, start=1, end=11)
            self.assertAlmostEqual(probe(preview).duration, 5, delta=0.2)
            self.assertLessEqual(result.size_bytes, 126_024)
