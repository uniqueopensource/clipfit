"""Exercise the editor's import path with the same tools shipped to users.

The 241-byte synthetic fixture is four teal frames. To regenerate with libaom:
ffmpeg -f lavfi -i color=teal:size=3840x2160:rate=4:duration=1 -c:v libaom-av1 \
  -threads 4 -cpu-used 8 -crf 35 -pix_fmt yuv420p10le -f ivf teal.ivf
base64 teal.ivf > tests/fixtures/av1-4k.ivf.b64

The Windows bundle needs only an AV1 *decoder*, not an encoder.
"""
import array
import base64
import hashlib
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clipfit import engine, sequence, studio


def ffmpeg(*args):
    return subprocess.run([engine.tool_path("ffmpeg"), "-nostdin", "-v", "error", *args],
                          check=True, capture_output=True, timeout=40).stdout


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "media tools required")
class ImportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.folder = Path(tmp.name)
        cls.ivf = cls.folder / "teal.ivf"
        fixture = Path(__file__).parent / "fixtures" / "av1-4k.ivf.b64"
        cls.ivf.write_bytes(base64.b64decode(fixture.read_bytes()))
        cls.source = cls.folder / "தமிழ் & 夏  [clip] (2160p, av1).MP4"
        ffmpeg("-i", cls.ivf, "-f", "lavfi", "-i", "sine=frequency=670:duration=1",
               "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-t", "1",
               cls.source)

    def test_av1_4k_import_preview_and_vertical_export_with_sound(self):
        original = hashlib.sha256(self.source.read_bytes()).digest()
        (clip, image), = studio.prepare([self.source], self.folder)
        self.assertEqual((clip["width"], clip["height"]), (3840, 2160))
        self.assertTrue(clip["has_audio"])
        self.assertAlmostEqual(clip["duration"], 1, delta=.03)
        self.assertGreater(image.width, 0)
        frame = sequence.frame(clip, [], .5, .5, aspect="9:16", width=288)
        self.assertTrue(frame.startswith(b"\x89PNG"))
        target = self.folder / "short.mp4"
        result = sequence.render([clip], [], target, 250_000, aspect="9:16")
        self.assertFalse(result.passthrough)
        self.assertLessEqual(result.size_bytes, 250_000)
        exported = engine.probe(target)
        self.assertEqual(exported.width * 16, exported.height * 9)
        self.assertTrue(exported.has_audio)
        self.assertAlmostEqual(exported.duration, 1, delta=.1)
        pcm = ffmpeg("-xerror", "-i", target, "-map", "0:a:0", "-ac", "1", "-ar", "8000",
                     "-f", "s16le", "-")
        self.assertGreater(max(map(abs, array.array("h", pcm))), 500)
        self.assertEqual(original, hashlib.sha256(self.source.read_bytes()).digest())

    def test_self_contained_files_are_detected_by_content(self):
        for suffix in (".mov", ".mkv", ".webm", ".ivf", ".unusual", ""):
            with self.subTest(suffix=suffix):
                path = self.folder / ("a clip" + suffix)
                if suffix == ".mov":
                    ffmpeg("-i", self.source, "-map", "0:v:0", "-vf", "scale=320:180",
                           "-pix_fmt", "yuv420p", "-c:v", "libx264", "-threads", "2", path)
                elif suffix in (".mkv", ".webm"):
                    ffmpeg("-i", self.source, "-map", "0:v:0", "-c:v", "copy", path)
                else:
                    shutil.copyfile(self.ivf if suffix == ".ivf" else self.source, path)
                (clip, image), = studio.prepare([path], self.folder)
                expected = (320, 180) if suffix == ".mov" else (3840, 2160)
                self.assertEqual((clip["width"], clip["height"]), expected)
                self.assertGreater(image.height, 0)

    def test_flv_with_audio_before_first_video_keyframe(self):
        src = self.folder / "intro.flv"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=224x126:rate=24:duration=1.5",
               "-f", "lavfi", "-i", "sine=frequency=700:sample_rate=44100:duration=1.5",
               "-c:v", "flv1", "-threads", "2", "-c:a", "aac", src)
        (clip, _), = studio.prepare([src], self.folder)
        self.assertTrue(sequence.frame(clip, [], 0, 0).startswith(b"\x89PNG"))
        target = self.folder / "intro.mp4"
        sequence.render([clip], [], target, 250_000, aspect="9:16")
        self.assertTrue(engine.probe(target).has_audio)

    def test_browser_recording_with_no_duration_header(self):
        src = self.folder / "recording.mkv"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25:duration=2.4",
               "-c:v", "libx264", "-threads", "2", "-f", "matroska", "-live", "1", src)
        self.assertAlmostEqual(engine.probe(src).duration, 2.4, delta=.005)
        self.assertTrue(engine.thumbnail(src, at=2.28).startswith(b"\x89PNG"))

    def test_animated_gif_and_aiff(self):
        gif = self.folder / "frames.gif"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=128x72:rate=4:duration=1", gif)
        self.assertAlmostEqual(engine.probe(gif).duration, 1, delta=.05)
        self.assertNotEqual(engine.thumbnail(gif), engine.thumbnail(gif, at=.75))
        song = self.folder / "music.aiff"
        ffmpeg("-f", "lavfi", "-i", "sine=frequency=360:duration=1", song)
        self.assertAlmostEqual(engine.probe_music(song), 1., delta=.01)
        self.assertIn("*.aiff", engine.MUSIC_PATTERNS)
        self.assertIn("*.gif", engine.VIDEO_PATTERNS)

    def test_invalid_local_files_do_not_change_the_source_or_expose_paths(self):
        missing = self.folder / "gone.mp4"
        with self.assertRaisesRegex(engine.ClipFitError, "not found"):
            engine.probe(missing)
        for content, message in ((b"", "empty"), (b"not a movie", "complete"),
                                 (b"#EXTM3U\n#EXTINF:1,\nmissing.ts\n", "playlist|complete")):
            path = self.folder / "broken.mp4"
            path.write_bytes(content)
            with self.assertRaisesRegex(engine.ClipFitError, message) as caught:
                studio.prepare([path], self.folder)
            self.assertNotIn(str(self.folder), str(caught.exception))
            self.assertEqual(path.read_bytes(), content)
        self.assertEqual(engine._INPUT[:2], ["-protocol_whitelist", "file"])
        for fmt in ("hls", "concat", "dash", "image2"):
            self.assertNotIn(fmt, engine._INPUT[-1].split(","))

    def test_native_av1_failure_explains_how_to_retry(self):
        failed = subprocess.CompletedProcess([], 69, b"",
            b"[av1] Your platform doesn't support hardware accelerated AV1 decoding. /private/file")
        with patch.object(subprocess, "run", return_value=failed):
            with self.assertRaisesRegex(engine.ClipFitError, "AV1.*H.264") as caught:
                engine._read_tool("ffmpeg", [], 1)
        self.assertNotIn("/private", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
