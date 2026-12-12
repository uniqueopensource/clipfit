"""Drive the real Tk editor and decode its exported picture and audio."""
import array
from io import BytesIO
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import tkinter as tk
import unittest
from unittest.mock import patch

from PIL import Image

from clipfit import engine, project, studio


def ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-xerror", *args],
                          stdout=subprocess.PIPE, check=True, timeout=15).stdout


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "media tools required")
class StudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.directory = Path(folder.name).resolve()
        cls.sources = []
        for color, duration in (("red", 1), ("lime", 1), ("blue", .5)):
            video = cls.directory / f"{color} video.mp4"
            ffmpeg("-f", "lavfi", "-i", f"color=c={color}:s=320x180:r=30:d={duration}",
                   "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast", str(video))
            cls.sources.append(video)
        cls.logo = cls.directory / "Our mark.png"
        Image.new("RGB", (100, 100), "white").save(cls.logo)
        cls.tone = cls.directory / "Music track.wav"
        ffmpeg("-f", "lavfi", "-i", "sine=f=700:duration=2", str(cls.tone))

    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"A Tk display is required: {exc}")
        self.callback_errors = []
        self.root.report_callback_exception = lambda _t, value, _tb: self.callback_errors.append(value)
        # Even unexpected events must not display blocking Windows dialogs in CI.
        for name in ("filedialog", "messagebox", "open_video"):
            replace = patch.object(studio, name)
            setattr(self, name, replace.start())
            self.addCleanup(replace.stop)
        self.messagebox.askyesnocancel.return_value = False
        self.filedialog.askopenfilename.return_value = ""
        self.filedialog.askopenfilenames.return_value = ()
        self.filedialog.asksaveasfilename.return_value = ""
        self.app = studio.Studio(self.root)
        self.addCleanup(self.shutdown)
        self.root.geometry("1100x720")
        self.root.update()

    def shutdown(self):
        if self.app.busy:
            self.app.stop.set()
        self.settle(8)
        self.app.dirty = False
        self.app.close()
        self.assertFalse(self.callback_errors)
        self.open_video.assert_not_called()

    def settle(self, timeout=15):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.root.update()
            if self.callback_errors:
                raise self.callback_errors[0]
            if not self.app.busy and not self.app.drawing:
                return
            time.sleep(.01)
        self.fail("Editor did not finish. " + self.app.status["text"])

    def choose(self, action, *sources):
        self.filedialog.askopenfilenames.return_value = tuple(map(str, sources))
        self.app.invoke(action)
        self.settle()

    def test_insert_undo_reopen_and_export_vertical_video(self):
        app = self.app
        red, green, blue = self.sources
        self.choose("import", red, green)
        self.messagebox.showerror.assert_not_called()
        self.assertEqual(len(app.items), 2)
        self.assertIsNotNone(app.display_image)
        app.seek(.5)
        self.choose("insert", blue)
        order = [red, blue, red, green]
        self.assertEqual([c["path"] for c in app.clips], order)
        self.assertEqual([(c["start"], c["end"]) for c in app.clips],
                         [(0, .5), (0, .5), (.5, 1), (0, 1)])
        self.assertEqual(app.total, 2.5)
        app.undo()
        self.assertEqual([c["path"] for c in app.clips], [red, green])
        self.assertEqual(app.total, 2)
        app.redo()
        self.assertEqual([c["path"] for c in app.clips], order)

        reel = next(name for name in project.LAYOUTS if name.startswith("Instagram Reels"))
        app.shape.set(reel)
        app.shape.event_generate("<<ComboboxSelected>>")
        self.root.update()
        app.fill_button.invoke()
        app.limit.set("0.22")
        self.filedialog.askopenfilename.return_value = str(self.logo)
        app.logo()
        app.update("text", 0, {"x": .5, "y": .5, "opacity": 1.})
        app.apply_music(dict(music=self.tone, music_start=.2, music_end=1.2,
                             music_volume=.8, original_volume=0.))
        app.move_music(.6)
        self.settle()
        self.assertEqual(app.display_image.height() * 9, app.display_image.width() * 16)

        path = self.directory / "Saved video.clipfit"
        self.filedialog.asksaveasfilename.return_value = str(path)
        self.assertTrue(app.save())
        app.new()
        self.assertFalse(app.clips or app.music or app.overlays)
        self.filedialog.askopenfilename.return_value = str(path)
        app.open_project()
        self.settle()
        self.messagebox.showerror.assert_not_called()
        self.assertFalse(app.dirty)
        self.assertEqual([c["path"] for c in app.clips], order)
        self.assertEqual((app.aspect, app.fit.get(), app.cap()), ("9:16", "fill", 220000))
        self.assertEqual(app.overlays[0]["image"], self.logo)
        self.assertEqual(app.music["music_offset"], .6)

        dest = self.directory / "Vertical edit.mp4"
        self.filedialog.asksaveasfilename.return_value = str(dest)
        app.export.invoke()
        self.settle(30)
        self.messagebox.showerror.assert_not_called()
        self.assertTrue(dest.samefile(app.result))
        self.assertLessEqual(dest.stat().st_size, 220000)
        info = engine.probe(dest)
        self.assertAlmostEqual(info.duration, 2.5, delta=.08)
        self.assertEqual(info.width * 16, info.height * 9)
        self.assertTrue(info.has_audio)
        for at, channel in ((.18, 0), (.72, 2), (1.28, 0), (2.1, 1)):
            # Crop fills the top edge, and the white logo covers the center.
            with Image.open(BytesIO(engine.thumbnail(dest, at=at, width=320))) as frame:
                rgb = frame.convert("RGB")
                self.assertGreater(rgb.getpixel((rgb.width // 2, 8))[channel], 180)
                self.assertGreater(min(rgb.getpixel((rgb.width // 2, rgb.height // 2))), 210)
        sound = array.array("h", ffmpeg("-i", str(dest), "-vn", "-ac", "1", "-ar",
                                       "8000", "-f", "s16le", "-"))
        self.assertGreater(len(sound), 18000)
        self.assertLess(max(map(abs, sound[500:3500])), 50)
        self.assertGreater(max(map(abs, sound[6400:11000])), 900)
        self.assertLess(max(map(abs, sound[14500:18000])), 50)

    def test_failed_import_and_invalid_exports_preserve_original(self):
        app = self.app
        original = self.sources[0]
        initial = original.read_bytes()
        self.choose("import", original)
        self.messagebox.showerror.assert_not_called()
        before = app.state()
        self.choose("insert", self.sources[1], self.directory / "missing.mp4")
        self.messagebox.showerror.assert_called_once()
        self.assertEqual(app.state(), before)
        self.assertFalse(app.busy)

        self.messagebox.showerror.reset_mock()
        broken = self.directory / "Broken.clipfit"
        broken.write_text('{"version": 1}', encoding="utf-8")
        self.filedialog.askopenfilename.return_value = str(broken)
        app.open_project()
        self.settle()
        self.messagebox.showerror.assert_called_once()
        self.assertEqual(app.state(), before)

        self.messagebox.showerror.reset_mock()
        app.toggle_lock()
        app.remove()
        self.assertEqual(app.state(), before)
        app.toggle_lock()
        app.limit.set("nan")
        app.export.invoke()
        self.messagebox.showerror.assert_called_once()
        self.filedialog.asksaveasfilename.assert_not_called()
        self.messagebox.showerror.reset_mock()
        app.limit.set("10")
        self.filedialog.asksaveasfilename.return_value = str(original)
        app.export.invoke()
        self.settle()
        self.messagebox.showerror.assert_called_once()
        self.assertEqual(original.read_bytes(), initial)
        self.assertIsNone(app.result)
        self.assertEqual(app.state(), before)


if __name__ == "__main__":
    unittest.main()
