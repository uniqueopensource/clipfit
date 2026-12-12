"""Verify custom logo and text watermarks through the editor, preview and export."""
from io import BytesIO
from pathlib import Path
import shutil
import subprocess
import tempfile
import tkinter as tk
import unittest

from PIL import Image

from clipfit import engine, inspector, project, sequence


class WatermarkTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.logo = self.folder / "My logo.png"
        mark = Image.new("RGBA", (80, 40), (255, 255, 255, 255))
        mark.paste((255, 255, 255, 128), (32, 0, 48, 40))
        mark.paste((0, 0, 0, 0), (60, 12, 70, 28))
        mark.save(self.logo)
        self.row = dict(watermark=True, image=self.logo, opacity=.5, x=1., y=1.,
                        start=.5, end=1.5, size=25, text="Logo")

    def test_logo_alpha_position_and_scaling(self):
        def logo(**options):
            return sequence._title_image((320, 180), [dict(self.row, **options)])
        image = logo()
        self.assertEqual(image.getbbox(), (240, 140, 320, 180))
        self.assertEqual(image.getpixel((250, 160))[3], 128)
        self.assertEqual(image.getpixel((280, 160))[3], 64)
        self.assertEqual(image.getpixel((305, 160))[3], 0)
        self.assertIsNone(logo(opacity=0).getbbox())
        # A second project can use the same logo without carrying over opacity.
        self.assertEqual(logo(opacity=1).getpixel((250, 160))[3], 255)
        self.assertEqual(logo(x=0, y=0, size=50).getbbox(), (0, 0, 160, 80))
        jpg = self.folder / "Logo.jpg"
        Image.new("RGB", (60, 60), "red").save(jpg)
        self.assertEqual(logo(image=jpg, x=.5, y=.5).getbbox(), (120, 50, 200, 130))

    def test_text_has_no_dark_backing(self):
        row = dict(watermark=True, text="ClipFit Free", opacity=.5, x=0, y=0, size=70,
                   color="#ffbb55")
        image = sequence._title_image((640, 360), [row])
        mark = image.crop(image.getbbox())
        self.assertTrue(mark.width > 100)
        self.assertEqual(mark.getchannel("A").getextrema(), (0, 128))
        self.assertTrue(all(red == 255 for red, alpha in zip(
            mark.getchannel("R").tobytes(), mark.getchannel("A").tobytes()) if alpha))

    def test_unreadable_logo_or_invalid_position_is_rejected(self):
        for changes in (dict(image=self.folder / "Missing.png"), dict(opacity=1.1),
                        dict(x=-1), dict(y=float("nan")), dict(size=200)):
            with self.subTest(changes=changes), self.assertRaises(engine.ClipFitError):
                sequence._title_image((320, 180), [dict(self.row, **changes)])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg unavailable")
    def test_timed_image_and_text_survive_export(self):
        src = self.folder / "source.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                        "color=black:s=320x180:r=30:d=2", "-c:v", "libx264", str(src)], check=True)
        clip = project.new_clip(src)
        text = dict(watermark=True, text="Studio", start=.5, end=1.5, x=0, y=0,
                    opacity=.8, size=96, color="#ffffff")
        rows = [self.row, text]
        dest = self.folder / "output.mp4"
        result = sequence.render([clip], rows, dest, 500_000)
        self.assertFalse(result.passthrough)
        self.assertLessEqual(result.size_bytes, 500_000)
        for t in (.2, .9, 1.8):
            for png in (sequence.frame(clip, rows, t, t, width=320),
                        engine.thumbnail(dest, at=t, width=320)):
                frame = Image.open(BytesIO(png)).convert("L")
                if t == .9:
                    self.assertAlmostEqual(frame.getpixel((250, 160)), 128, delta=10)
                    self.assertAlmostEqual(frame.getpixel((280, 160)), 64, delta=10)
                    self.assertLess(frame.getpixel((305, 160)), 10)
                    self.assertGreater(frame.crop((0, 0, 110, 30)).getextrema()[1], 150)
                else:
                    self.assertLess(frame.getextrema()[1], 10)

    def test_inspector_controls_and_timing(self):
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("No display available")
        self.addCleanup(root.destroy)
        root.geometry("244x400")
        updates = []
        panel = inspector.Inspector(root, lambda *args: updates.append(args))
        panel.pack(fill="both", expand=True)
        panel.update_selection("text", 0, self.row, 2.)
        root.update()
        self.assertEqual(len(panel.swatches), 1)
        sliders = [w for w in panel.body.winfo_children() if isinstance(w, inspector._Slider)]
        self.assertEqual(len(sliders), 4)
        for control, value in zip(sliders, (.4, 40, .2, .3)):
            control._set(value)
        self.assertEqual([update[-1] for update in updates],
                         [{"opacity": .4}, {"size": 40}, {"x": .2}, {"y": .3}])
        panel.time_entries[0].delete(0, "end")
        panel.time_entries[0].insert(0, "00:00.25")
        panel.time_entries[0].event_generate("<FocusOut>")
        root.update()
        self.assertEqual(updates[-1][-1]["start"], .25)
        panel.update_selection("text", 1, dict(self.row, image=None, text="Studio"), 2.)
        root.update()
        self.assertTrue(any(isinstance(w, tk.Text) for w in panel.body.winfo_children()))
