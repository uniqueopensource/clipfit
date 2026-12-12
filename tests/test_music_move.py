"""Real encoded audio and Tk gestures must agree about song placement."""
import array
import math
from pathlib import Path
import shutil
import subprocess
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch

from clipfit import engine
from clipfit.preview import make_sample
from clipfit.tracks import Tracks


def _ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", *args],
                          stdout=subprocess.PIPE, check=True).stdout


def _level(samples, frequency, second):
    i = round(second * 8000)
    part = samples[i:i+1600]
    omega = math.tau * frequency / 8000
    return abs(sum(v*complex(math.cos(j*omega), math.sin(j*omega))
                   for j, v in enumerate(part)) / 800)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "media tools required")
class SongPlacementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        folder = Path(temp.name)
        cls.video, cls.music = folder / "video.mp4", folder / "music.wav"
        cls.output = folder / "positioned.mp4"
        _ffmpeg("-f", "lavfi", "-i", "color=c=orange:s=160x90:r=15:d=7", "-f", "lavfi",
                "-i", "sine=frequency=440:duration=7", "-c:v", "libx264",
                "-c:a", "aac", str(cls.video))
        _ffmpeg("-f", "lavfi", "-i", "sine=frequency=330:duration=1", "-f", "lavfi",
                "-i", "sine=frequency=880:duration=1", "-filter_complex",
                "[0:a][1:a]concat=n=2:v=0:a=1", str(cls.music))

    def setUp(self):
        self.output.unlink(missing_ok=True)

    def test_delayed_excerpt_keeps_camera_sound(self):
        result = engine.encode(self.video, self.output, 165_000, start=2, end=6, music=self.music,
                               music_start=1, music_end=1.8, music_offset=1.25)
        self.assertLessEqual(result.size_bytes, 165_000)
        samples = array.array("h", _ffmpeg("-i", str(self.output), "-vn", "-ac", "1", "-ar",
                                           "8000", "-f", "s16le", "-"))
        for t in (.1, 1.0, 1.35, 1.8, 2.15, 3.7):
            self.assertGreater(_level(samples, 440, t), 350)
            self.assertLess(_level(samples, 330, t), 80)
            if 1.25 <= t < 2.05:
                self.assertGreater(_level(samples, 880, t), 350)
            else:
                self.assertLess(_level(samples, 880, t), 80)

    def test_preview_clips_song_at_end_and_preserves_silent_lead(self):
        result = make_sample(self.video, self.output, 200_000, music=self.music,
                             original_volume=0, music_offset=4.5)
        self.assertAlmostEqual(result.duration, 5, delta=.10)
        samples = array.array("h", _ffmpeg("-i", str(self.output), "-vn", "-ac", "1", "-ar",
                                           "8000", "-f", "s16le", "-"))
        self.assertLess(max(map(abs, samples[:35000])), 50)
        self.assertGreater(_level(samples, 330, 4.7), 350)
        self.assertLess(_level(samples, 880, 4.7), 80)

    def test_offset_after_sample_is_silent(self):
        make_sample(self.video, self.output, 200_000, music=self.music, original_volume=0,
                    music_offset=5.1)
        self.assertFalse(engine.probe(self.output).has_audio)

    def test_invalid_offset_is_rejected(self):
        for offset in (-1, math.inf, math.nan):
            with self.subTest(offset=offset), self.assertRaises(engine.ClipFitError):
                engine.encode(self.video, self.output, 200_000, music=self.music, music_offset=offset)
        self.assertFalse(self.output.exists())


class MoveTrackTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"No Tk display: {exc}")
        self.addCleanup(self.root.destroy)
        self.root.geometry("970x200")
        self.music = dict(music=Path("example.wav"), music_start=1., music_end=5., music_offset=0.)
        self.clips = [dict(path=Path("video.mp4"), start=0., end=10., duration=10.)]
        self.track = Tracks(self.root, lambda *args: None, lambda t: None, self.trim_music,
                            lambda *args: None, on_music_move=self.move_music)
        self.track.pack(fill="both", expand=True)
        pending = patch("clipfit.tracks._waveform", return_value=(.25, .50, .75))
        pending.start()
        self.addCleanup(pending.stop)
        self.refresh()
        self.root.update()

    def refresh(self):
        self.track.update_project(self.clips, [], self.music, ("music", 0), {})

    def trim_music(self, kind, index, start, end):
        self.assertEqual((kind, index), ("music", 0))
        self.music["music_offset"] += start-self.music["music_start"]
        self.music.update(music_start=start, music_end=end)
        self.refresh()

    def move_music(self, offset):
        self.music["music_offset"] = offset
        self.refresh()

    def drag(self, origin, endpoint):
        block = self.track.blocks[-1]
        y = (block.top+block.bottom)//2
        for name, at in (("<ButtonPress-1>", origin), ("<B1-Motion>", endpoint),
                         ("<ButtonRelease-1>", endpoint)):
            self.track.canvas.event_generate(name, x=round(self.track.xpos(at)), y=y)
            self.root.update()

    def test_drag_trim_move_and_recover_offscreen_tail(self):
        self.drag(2, 5)
        self.assertAlmostEqual(self.music["music_offset"], 3., delta=.02)
        self.assertEqual(self.music["music_start"], 1.)
        self.assertEqual(self.music["music_end"], 5.)
        self.drag(3.04, 4.04)
        self.assertAlmostEqual(self.music["music_start"], 2., delta=.02)
        self.assertAlmostEqual(self.music["music_offset"], 4., delta=.02)
        self.assertEqual(self.music["music_end"], 5.)
        self.drag(5, 9.5)
        self.assertAlmostEqual(self.music["music_offset"], 8.5, delta=.03)
        self.assertEqual(self.music["music_end"], 5.)
        self.assertAlmostEqual(self.track.blocks[-1].right, self.track.xpos(10))
        self.drag(9, 2)
        self.assertAlmostEqual(self.music["music_offset"], 1.5, delta=.03)
        self.assertEqual(self.music["music_end"], 5.)
        self.drag(4.47, 3.47)
        self.assertAlmostEqual(self.music["music_end"], 4., delta=.03)
        self.assertAlmostEqual(self.music["music_offset"], 1.5, delta=.03)

    def test_zoom_and_keyboard_trim(self):
        self.track.zoom(2.)
        self.drag(2, 2.5)
        self.assertAlmostEqual(self.music["music_offset"], .5, delta=.01)
        self.track.canvas.focus_force()
        self.track.seek(1.5)
        self.track.canvas.event_generate("<KeyPress-i>")
        self.root.update()
        self.assertAlmostEqual(self.music["music_offset"], 1.5, delta=.01)
        self.assertAlmostEqual(self.music["music_start"], 2., delta=.01)
        self.assertEqual(self.music["music_end"], 5.)

    def test_tail_near_project_end_is_still_draggable(self):
        self.move_music(9.99)
        self.drag(9.9, 3.9)
        self.assertAlmostEqual(self.music["music_offset"], 3.99, delta=.02)
        self.assertEqual(self.music["music_end"], 5.)


if __name__ == "__main__":
    unittest.main()
