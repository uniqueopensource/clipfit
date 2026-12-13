"""Verify stacked audio by measuring the actual decoded MP4 signal."""
import array
import math
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from clipfit import engine
from clipfit.preview import make_sample


def run(*args):
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", *args],
                          stdout=subprocess.PIPE, check=True).stdout


def decode(path):
    return array.array("h", run("-i", str(path), "-vn", "-ar", "8000", "-ac", "1", "-f", "s16le", "-"))


def level(samples, frequency, start):
    signal = samples[round(start*8000):round(start*8000)+1600]
    angle = math.tau*frequency/8000
    return math.hypot(sum(v*math.cos(i*angle) for i,v in enumerate(signal)),
                      sum(v*math.sin(i*angle) for i,v in enumerate(signal)))/800


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
class MultiTrackAudio(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name)
        cls.camera = cls.root/"Camera recording.mp4"
        run("-f", "lavfi", "-i", "color=s=160x90:c=red:r=15:d=6",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=6", "-c:v", "libx264",
            "-threads", "2", "-c:a", "aac", str(cls.camera))
        cls.low = cls.root/"First song.wav"
        cls.high = cls.root/"Second song.wav"
        for freq, file in ((330, cls.low), (880, cls.high)):
            run("-f", "lavfi", "-i", f"sine=frequency={freq}:duration=2", str(file))

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.out = Path(folder.name)/"My video.mp4"

    def test_overlap_retains_gain_and_cover_timing(self):
        songs = [dict(music=self.low, music_volume=.45, music_offset=.5),
                 dict(music=self.high, music_offset=1.5, music_end=1.5)]
        result = engine.encode(self.camera, self.out, 245000, songs=songs)
        self.assertFalse(result.passthrough)
        self.assertLessEqual(result.size_bytes, 245000)
        samples = decode(self.out)
        for pos in (.1, .8, 1.8, 2.7, 3.2, 5.6):
            self.assertGreater(level(samples,440,pos), 900)
            for f, audible in [(330,.5 <= pos < 2.5), (880,1.5 <= pos < 3.)]:
                self.assertEqual(level(samples,f,pos) > 250, audible, (pos,f))
        self.assertAlmostEqual(level(samples,330,.8)/level(samples,330,1.8),1.,delta=.09)

    def test_long_offset_with_camera_and_short_delay(self):
        camera = self.out.parent / "Long camera.mp4"
        run("-stream_loop", "1", "-i", str(self.camera), "-c", "copy", str(camera))
        engine.encode(camera, self.out, 490000, songs=[
            dict(music=self.low, music_offset=.25),
            dict(music=self.high, music_offset=9.125)])
        samples = decode(self.out)
        for pos in (.6, 8.8, 9.4, 11.4):
            self.assertGreater(level(samples,440,pos), 900)
            self.assertEqual(level(samples,330,pos) > 250, pos == .6)
            self.assertEqual(level(samples,880,pos) > 250, pos == 9.4)

    def test_stalled_encoder_is_stopped(self):
        spawn = subprocess.Popen
        with patch.object(engine, "tool_path", return_value=sys.executable), \
                patch.object(engine, "_STALL_SECONDS", .45), \
                patch.object(engine.subprocess, "Popen") as create:
            create.side_effect = lambda command, **kwargs: spawn(
                [sys.executable, "-c", "import time; time.sleep(15)"], **kwargs)
            with self.assertRaisesRegex(engine.ClipFitError, "progress"):
                engine._run([], self.out.parent, 1., lambda _: None, None)

    def test_preview_muted_camera_and_sped_up_video_audio(self):
        songs = [dict(music=self.camera, music_start=1., music_end=3., music_offset=1.5,
                      video_audio=True, stream_index=1, speed=2., fade=.2),
                 dict(music=self.high, music_offset=5.05),
                 dict(music=self.low, music_volume=0.)]
        result = make_sample(self.camera, self.out, 265000, songs=songs, original_volume=0,
                             music=self.low, music_end=.6)
        self.assertAlmostEqual(result.duration,5.,delta=.1)
        samples = decode(self.out)
        self.assertGreater(level(samples,330,.1), 900)
        self.assertLess(level(samples,440,.9),80)
        self.assertGreater(level(samples,440,1.9), 900)
        self.assertLess(level(samples,440,2.6),80)
        self.assertLess(level(samples,880,4.6),80)

    def test_bulk_tracks_are_batched_and_cleaned(self):
        songs = [dict(music=self.low, music_offset=.3, music_volume=.012, music_end=.9)
                 for _ in range(42)]
        songs += [dict(music=self.high, music_offset=.75, music_end=1.)]
        engine.encode(self.camera, self.out, 165000, end=2., songs=songs, original_volume=0)
        samples = decode(self.out)
        self.assertLess(max(map(abs,samples[:1300])), 100)
        self.assertGreater(level(samples,330,.45), 450)
        self.assertGreater(level(samples,330,.9), 450)
        self.assertGreater(level(samples,880,.9), 900)
        self.assertLess(level(samples,330,1.35), 80)
        self.assertGreater(level(samples,880,1.35),900)
        self.assertEqual(list(self.out.parent.iterdir()), [self.out])

    def test_track_input_is_never_overwritten(self):
        silent = self.out.with_name("Silent.mp4")
        run("-i",str(self.camera),"-c:v","copy","-an",str(silent))
        before = silent.read_bytes()
        with self.assertRaises(engine.ClipFitError):
            engine.encode(self.camera,silent,245000,overwrite=True,
                          songs=[dict(music=self.high),dict(music=silent,music_offset=20)])
        self.assertEqual(before,silent.read_bytes())
        for key, bad in (("speed",0.),("music_offset",-1.),("music_volume",2.5),("music_end",9.)):
            with self.subTest(key=key), self.assertRaises(engine.ClipFitError):
                engine.encode(self.camera,self.out,245000,songs=[{"music":self.low,key:bad}])
            self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
