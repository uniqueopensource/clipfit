"""Decode the exported picture and soundtrack to verify social presets and edits."""
import array
import hashlib
import json
import math
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import wave

from clipfit import engine
from clipfit.preview import make_sample


def ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-xerror", *args],
                          check=True, stdout=subprocess.PIPE).stdout


def audio_samples(video):
    pcm = ffmpeg("-i", str(video), "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-")
    return array.array("h", pcm)


def tone(samples, hz, at=0.2):
    """Measure one tone over 0.4 seconds, regardless of decoder phase."""
    part = samples[round(at * 8000):round((at + 0.4) * 8000)]
    phase = math.tau * hz / 8000
    x = sum(value * math.cos(i * phase) for i, value in enumerate(part))
    y = sum(value * math.sin(i * phase) for i, value in enumerate(part))
    return 2 * math.hypot(x, y) / len(part)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "media tools required")
class SocialExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        directory = Path(temp.name)
        cls.source = directory / "Wide clip.mp4"
        cls.silent = directory / "No sound.mp4"
        cls.song = directory / "Two notes & a reprise.wav"
        # A central white stripe makes an incorrect off-centre crop visible.
        ffmpeg("-f", "lavfi", "-i", "color=red:s=320x180:r=12:d=7,"
               "drawbox=x=106:y=0:w=108:h=180:color=white:t=fill",
               "-f", "lavfi", "-i", "sine=frequency=440:duration=7",
               "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast",
               "-c:a", "aac", "-shortest", str(cls.source))
        ffmpeg("-i", str(cls.source), "-map", "0:v", "-c", "copy", str(cls.silent))
        with wave.open(str(cls.song), "wb") as track:
            track.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            for hz in (330, 880, 330):
                values = array.array("h", (round(4000 * math.sin(math.tau * hz * n / 16000))
                                            for n in range(16000)))
                track.writeframes(values.tobytes())
        cls.hashes = {path: hashlib.sha256(path.read_bytes()).digest()
                      for path in (cls.source, cls.silent, cls.song)}

    def setUp(self):
        dest = tempfile.TemporaryDirectory()
        self.addCleanup(dest.cleanup)
        self.output = Path(dest.name) / "ready to share.mp4"

    def tearDown(self):
        for path, expected in self.hashes.items():
            self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), expected)

    def assert_export(self, result, cap, duration, aspect):
        self.assertFalse(result.passthrough)
        self.assertEqual(result.size_bytes, self.output.stat().st_size)
        self.assertLessEqual(result.size_bytes, cap)
        info = engine.probe(self.output)
        self.assertAlmostEqual(info.duration, duration, delta=0.12)
        w, h = map(int, aspect.split(":"))
        self.assertEqual(info.width * h, info.height * w)
        streams = json.loads(subprocess.check_output([
            "ffprobe", "-v", "error", "-show_entries", "stream=codec_name",
            "-of", "json", str(self.output)]))["streams"]
        self.assertCountEqual([s["codec_name"] for s in streams], ["h264", "aac"])
        ffmpeg("-i", str(self.output), "-f", "null", "-")

    def test_presets_and_thumbnail_match_padding_or_center_crop(self):
        for aspect, fit in [("9:16", "fit"), ("9:16", "fill"), ("16:9", "fit"),
                            ("4:5", "fit"), ("1:1", "fill"), ("2:3", "fit")]:
            with self.subTest(aspect=aspect, fit=fit):
                frame = engine.thumbnail(self.source, at=7, width=480, aspect=aspect, fit=fit)
                w, h = map(int, aspect.split(":"))
                fw = int.from_bytes(frame[16:20], "big")
                fh = int.from_bytes(frame[20:24], "big")
                self.assertGreater(min(fw, fh), 0)
                self.assertAlmostEqual(fw / fh, w / h, delta=0.01)
                result = engine.encode(self.source, self.output, 72_000, start=1, end=3,
                                       aspect=aspect, fit=fit, overwrite=True)
                self.assert_export(result, 72_000, 2, aspect)
                if aspect == "9:16":
                    thumb = self.output.with_suffix(".png")
                    thumb.write_bytes(frame)
                    for media in (self.output, thumb):
                        pixels = ffmpeg("-i", str(media), "-frames:v", "1", "-vf",
                                        "scale=18:32,format=gray", "-f", "rawvideo", "-")
                        self.assertGreater(pixels[16 * 18 + 9], 200)
                        top = pixels[2 * 18 + 9]
                        if fit == "fit":
                            self.assertLess(top, 25)
                        else:
                            self.assertGreater(top, 200)

    def test_trimmed_song_mixes_with_original_then_stops(self):
        self.assertAlmostEqual(engine.probe_music(self.song), 3, delta=0.02)
        result = engine.encode(self.source, self.output, 135_000, start=2, end=5,
                               music=self.song, music_start=1, music_end=1.8,
                               music_volume=0.65, original_volume=0.5)
        self.assert_export(result, 135_000, 3, "16:9")
        samples = audio_samples(self.output)
        self.assertGreater(tone(samples, 440), 300)
        self.assertGreater(tone(samples, 880), 500)
        self.assertLess(tone(samples, 330), 100)
        self.assertGreater(tone(samples, 440, 1.2), 300)
        self.assertLess(tone(samples, 880, 1.2), 100)
        self.assertLess(tone(samples, 330, 1.2), 100)

    def test_replacing_sound_or_adding_to_silent_video_preserves_length(self):
        for video in (self.source, self.silent):
            with self.subTest(video=video.name):
                result = engine.encode(video, self.output, 185_000, original_volume=0,
                                       music=self.song, music_start=1, music_end=2,
                                       overwrite=True)
                self.assert_export(result, 185_000, 7, "16:9")
                samples = audio_samples(self.output)
                self.assertGreaterEqual(len(samples), 6.9 * 8000)
                self.assertGreater(tone(samples, 880), 500)
                self.assertLess(tone(samples, 440), 100)
                self.assertLess(max(map(abs, samples[2*8000:])), 100)

    def test_preview_uses_selected_music_and_aspect_with_proportional_cap(self):
        result = make_sample(self.source, self.output, 180_000, start=1, end=7,
                             aspect="4:5", fit="fill", music=self.song,
                             music_start=1, music_end=2, original_volume=0)
        self.assert_export(result, 151_000, 5, "4:5")
        samples = audio_samples(self.output)
        self.assertGreater(tone(samples, 880), 500)
        self.assertLess(tone(samples, 440), 100)

    def test_invalid_music_ranges_never_replace_an_existing_export(self):
        self.output.write_bytes(b"previous export")
        for start, end in ((-1, 1), (0, 0), (2, 1), (0, 4)):
            with self.subTest(start=start, end=end):
                with self.assertRaises(engine.ClipFitError):
                    engine.encode(self.source, self.output, 250_000, overwrite=True,
                                  music=self.song, music_start=start, music_end=end)
                self.assertEqual(self.output.read_bytes(), b"previous export")

    def test_volume_controls_and_mute_bypass_original_copy(self):
        measurements = []
        for camera, song in ((1.0, 1.0), (0.5, 0.25)):
            engine.encode(self.source, self.output, 180_000, music=self.song,
                          music_start=1, music_end=2, music_volume=song,
                          original_volume=camera, overwrite=True)
            samples = audio_samples(self.output)
            measurements.append((tone(samples, 440), tone(samples, 880)))
        full, reduced = measurements
        self.assertAlmostEqual(reduced[0] / full[0], 0.5, delta=0.10)
        self.assertAlmostEqual(reduced[1] / full[1], 0.25, delta=0.08)
        result = engine.encode(self.source, self.output, 180_000,
                               overwrite=True, original_volume=0)
        self.assertFalse(result.passthrough)
        self.assertFalse(engine.probe(self.output).has_audio)

    def test_song_file_cannot_be_overwritten_as_the_export(self):
        with self.assertRaises(engine.ClipFitError):
            engine.encode(self.silent, self.source, 180_000,
                          music=self.source, overwrite=True)
