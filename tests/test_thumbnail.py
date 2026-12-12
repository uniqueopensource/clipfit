"""Timeline thumbnails should display the frame active at the playhead."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from clipfit.engine import thumbnail


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                     "FFmpeg and FFprobe must be on PATH for fixture generation")
class ThumbnailTests(unittest.TestCase):
    def test_slow_video_shows_last_frame_through_end(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "one frame per second.mp4"
            subprocess.run([
                "ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                "testsrc2=size=160x90:rate=1:duration=3", "-c:v", "libx264",
                "-threads", "2", str(source),
            ], check=True)
            first = thumbnail(source, at=0)
            last = thumbnail(source, at=2)
            self.assertTrue(last.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertNotEqual(first, last)
            self.assertEqual(first, thumbnail(source, at=0.9))
            self.assertEqual(last, thumbnail(source, at=2.99))
            self.assertEqual(last, thumbnail(source, at=3))
