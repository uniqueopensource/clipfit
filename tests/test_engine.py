"""ClipFit end-to-end tests. Run with python -m unittest discover -s tests."""
import hashlib
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from clipfit.engine import Cancelled, ClipFitError, encode, probe, thumbnail


def media_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_media_tool(command):
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                     "FFmpeg and FFprobe must be on PATH for fixture generation")
class CompressionIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.media_dir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.media_dir.cleanup)
        cls.source = Path(cls.media_dir.name) / "Source clip & sound.mp4"
        run_media_tool([
            "ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
            "testsrc2=size=640x360:rate=24:duration=5",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=5",
            "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast", "-crf", "12",
            "-c:a", "aac", "-shortest", str(cls.source),
        ])
        cls.original_hash = media_hash(cls.source)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name) / "exported clip.mp4"

    def tearDown(self):
        self.assertEqual(media_hash(self.source), self.original_hash)

    def test_size_limited_export_keeps_audio_and_video(self):
        cap = 160_000
        self.assertGreater(self.source.stat().st_size, cap)
        progress = []
        result = encode(self.source, self.output, cap, progress=progress.append)
        self.assertTrue(Path(result.path).samefile(self.output))
        self.assertEqual(result.size_bytes, self.output.stat().st_size)
        self.assertGreater(result.size_bytes, 0)
        self.assertLessEqual(result.size_bytes, cap)
        self.assertTrue(progress)
        self.assertTrue(all(0 <= value <= 1 for value in progress))
        self.assertEqual(progress, sorted(progress))
        exported = probe(self.output)
        self.assertTrue(exported.has_audio)
        self.assertAlmostEqual(exported.duration, 5, delta=0.3)
        streams = json.loads(run_media_tool([
            "ffprobe", "-v", "error", "-show_entries", "stream=codec_name",
            "-of", "json", str(self.output),
        ]))["streams"]
        self.assertEqual({stream["codec_name"] for stream in streams}, {"h264", "aac"})
        # Decode all frames and samples. A corrupt/truncated MP4 can pass a size check.
        run_media_tool(["ffmpeg", "-v", "error", "-xerror", "-nostdin", "-i",
                        str(self.output), "-f", "null", "-"])

    def test_trim_and_thumbnail(self):
        frame = thumbnail(self.source, at=1, width=160)
        self.assertTrue(frame.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(int.from_bytes(frame[16:20], "big"), 160)
        encode(self.source, self.output, 250_000, start=1.0, end=2.5)
        self.assertAlmostEqual(probe(self.output).duration, 1.5, delta=0.3)

    def test_input_without_audio(self):
        silent = self.output.with_name("silent.mp4")
        run_media_tool(["ffmpeg", "-v", "error", "-nostdin", "-i", str(self.source),
                        "-map", "0:v:0", "-c", "copy", str(silent)])
        encode(silent, self.output, 150_000)
        self.assertFalse(probe(self.output).has_audio)
        self.assertLessEqual(self.output.stat().st_size, 150_000)

    def test_user_cancel_preserves_existing_export(self):
        self.output.write_bytes(b"previous export")
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(Cancelled):
            encode(self.source, self.output, 160_000, overwrite=True, cancel=cancel)
        self.assertEqual(self.output.read_bytes(), b"previous export")
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])

    def test_cancel_after_progress_cleans_temporary_files(self):
        cancel = threading.Event()
        def stop_encoding(fraction):
            if 0 < fraction < 1:
                cancel.set()
        with self.assertRaises(Cancelled):
            encode(self.source, self.output, 160_000, cancel=cancel, progress=stop_encoding)
        self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_rejects_existing_output_and_same_source(self):
        self.output.write_bytes(b"keep me")
        with self.assertRaises(ClipFitError):
            encode(self.source, self.output, 160_000)
        self.assertEqual(self.output.read_bytes(), b"keep me")
        with self.assertRaises(ClipFitError):
            encode(self.source, self.source, 160_000, overwrite=True)

    def test_invalid_trim_and_tiny_target_leave_no_output(self):
        for start, end, cap in [(2, 1, 160_000), (-1, 2, 160_000),
                                (float("nan"), 2, 160_000), (0, 3, 1)]:
            with self.subTest(start=start, end=end, cap=cap):
                with self.assertRaises(ClipFitError):
                    encode(self.source, self.output, cap, start=start, end=end)
                self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_rejects_unreadable_media(self):
        invalid = self.output.with_name("broken.mp4")
        invalid.write_bytes(b"not a movie")
        with self.assertRaises(ClipFitError):
            probe(invalid)
        with self.assertRaises(ClipFitError):
            encode(invalid, self.output, 160_000)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
