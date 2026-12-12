"""Verify the built-in motion backgrounds using only the local media tools."""
from io import BytesIO
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from PIL import Image, ImageChops, ImageStat

from clipfit import engine, stock


class StockTests(unittest.TestCase):
    def test_picker_posters_are_small_distinct_pngs(self):
        self.assertTrue(stock.STOCK)
        posters = set()
        for name, description in stock.STOCK.items():
            self.assertTrue(description)
            png = stock.poster(name)
            with Image.open(BytesIO(png)) as image:
                self.assertEqual(image.format, "PNG")
                self.assertEqual(image.size, (104, 58))
                image.verify()
            posters.add(png)
        self.assertEqual(len(posters), len(stock.STOCK))

    def test_unknown_stock_name_cannot_change_a_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "existing.mp4"
            path.write_bytes(b"existing project")
            with self.assertRaises(engine.ClipFitError):
                stock.generate("unknown background", path)
            self.assertEqual(path.read_bytes(), b"existing project")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                         "media tools required")
    def test_all_clips_decode_and_move(self):
        with tempfile.TemporaryDirectory() as temp:
            for name in stock.STOCK:
                with self.subTest(name=name):
                    clip = Path(temp) / (name + ".mp4")
                    stock.generate(name, clip)
                    info = engine.probe(clip)
                    self.assertEqual((info.width, info.height), (1280, 720))
                    self.assertAlmostEqual(info.duration, 6, delta=0.01)
                    self.assertFalse(info.has_audio)
                    subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-nostdin",
                                    "-i", str(clip), "-f", "null", "-"], check=True)
                    with Image.open(BytesIO(engine.thumbnail(clip, at=0))) as first, \
                         Image.open(BytesIO(engine.thumbnail(clip, at=3))) as middle:
                        change = ImageChops.difference(first, middle)
                        self.assertGreater(max(ImageStat.Stat(change).mean), 1)
