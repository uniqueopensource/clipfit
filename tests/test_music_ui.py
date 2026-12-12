"""Check the local music editor with a real audio file and Tk display."""
import shutil
import tempfile
import time
import tkinter as tk
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from clipfit.music import MusicDialog


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "Media tools required")
class MusicDialogTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"No Tk display: {exc}")
        self.addCleanup(self.root.destroy)
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.track = Path(self.folder.name) / "Music clip.wav"
        with wave.open(str(self.track), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(8000)
            wav.writeframes(b"\0\0" * 8000 * 15)
        self.applied, self.played, self.dirs = [], [], []
        self.addCleanup(lambda: [shutil.rmtree(d, ignore_errors=True) for d in self.dirs])
        self.dialog = MusicDialog(self.root, {}, 14., self.applied.append,
                                  self.played.append, self.dirs)
        self.root.update()

    def ready(self):
        deadline = time.monotonic()+15
        while self.dialog.pending and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.01)
        self.assertIsNone(self.dialog.pending)

    @patch("clipfit.music.messagebox.showerror")
    def test_music_import_trim_mute_and_preview(self, error):
        d = self.dialog
        with patch("clipfit.music.filedialog.askopenfilename", return_value=str(self.track)):
            d.browse.invoke()
        self.ready()
        error.assert_not_called()
        self.assertEqual(d.source, self.track)
        d.start.set("00:02")
        self.assertEqual(d.timeline.start, 2.)
        d.timeline._change("end", 13.)
        self.assertEqual(d.end.get(), "00:13")
        d.mute.invoke()
        d.preview_button.invoke()
        self.ready()
        error.assert_not_called()
        with wave.open(str(self.played[0]), "rb") as sample:
            self.assertAlmostEqual(sample.getnframes()/sample.getframerate(), 10., delta=.05)
        d.apply_button.invoke()
        self.assertEqual(self.applied, [dict(music=self.track, music_start=2., music_end=13.,
                                             original_volume=0., music_volume=.5)])

    @patch("clipfit.music.messagebox.showerror")
    def test_reset_remove_and_cancel(self, error):
        d = self.dialog
        d.load(self.track, 2., 8.)
        self.ready()
        error.assert_not_called()
        d.start.set("00:09")
        self.assertIn("disabled", d.apply_button.state())
        d.reset_button.invoke()
        self.assertEqual(d.times(), (0., 15.))
        d.clear_button.invoke()
        self.assertIsNone(d.source)
        self.assertIn("disabled", d.preview_button.state())
        d.destroy()
        self.assertFalse(self.applied)
