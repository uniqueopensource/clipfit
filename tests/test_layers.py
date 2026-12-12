"""Exercise a stacked timeline with actual decoded video and audio."""
import array
from io import BytesIO
import math
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from PIL import Image

from clipfit import engine, project, sequence


def ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", *args],
                          check=True, stdout=subprocess.PIPE).stdout


def tone(samples, frequency, at):
    n = 1200
    sample = samples[round(at*8000):round(at*8000)+n]
    return 2/n * math.hypot(sum(v*math.sin(i*math.tau*frequency/8000) for i, v in enumerate(sample)),
                           sum(v*math.cos(i*math.tau*frequency/8000) for i, v in enumerate(sample)))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg unavailable")
class LayerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        def clip(name, color, tone=None):
            path = folder / (name+".mp4")
            audio = ["-f", "lavfi", "-i", f"sine=frequency={tone}:duration=2.4", "-c:a", "aac"] if tone else []
            ffmpeg("-f", "lavfi", "-i", f"color=c={color}:s=320x180:r=30:d=2.4",
                   *audio, "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast", str(path))
            return project.new_clip(path)
        cls.main = clip("Background film", "blue")
        cls.red = clip("Red layer", "red", 440)
        cls.green = clip("Green layer", "lime", 880)
        cls.layers = [
            dict(cls.red, offset=.2, scale=.5, x=0, y=0, start=.2, end=2.3, speed=1.5),
            dict(cls.green, offset=.6, scale=.5, x=1, y=1, start=.2, end=1.4, volume=.8)]
        cls.song = folder / "Tone.wav"
        ffmpeg("-f", "lavfi", "-i", "sine=frequency=1320:duration=2", str(cls.song))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name)/"Stacked film.mp4"

    def check_colors(self, get):
        for at, top, bottom in ((.1, 2, 2), (.4, 0, 2), (.8, 0, 1), (1.3, 0, 1), (1.7, 2, 1), (2., 2, 2)):
            rgb = Image.open(BytesIO(get(at))).convert("RGB")
            for pos, channel in [((30, 24), top), ((248, 144), bottom)]:
                color = rgb.getpixel(pos)
                self.assertGreater(color[channel], 185, (at, pos, color))
                self.assertLess(sum(color)-color[channel], 65, (at, pos, color))

    def test_timeline_preview_proxy_and_final_audio_video(self):
        clips = [dict(self.main, end=1.1), dict(self.main, end=1.3)]
        self.check_colors(lambda t: sequence.frame(self.main, [], t, t, layers=self.layers, width=320))
        for kwargs in [dict(proxy=True), dict(sample=True), {}]:
            result = sequence.render(clips, [], self.dest, 250000, overwrite=True, layers=self.layers,
                                     songs=[dict(music=self.song, music_offset=.9, music_end=1.4)],
                                     **kwargs)
            if not kwargs.get("proxy"):
                self.assertLessEqual(result.size_bytes, 250000)
            self.assertAlmostEqual(result.duration, 2.4, delta=.08)
            self.check_colors(lambda t: engine.thumbnail(self.dest, at=t, width=320))
            out = array.array("h", ffmpeg("-i", str(self.dest), "-vn", "-ac", "1", "-ar", "8000",
                                          "-f", "s16le", "-"))
            for freq, start, end in [(440, .2, 1.6), (880, .6, 1.8), (1320, .9, 2.3)]:
                for at in [.01, .3, .7, 1., 1.3, 1.9]:
                    value = tone(out, freq, at)
                    if start <= at < end:
                        self.assertGreater(value, 450, (kwargs, freq, at))
                    else:
                        self.assertLess(value, 100, (kwargs, freq, at))

    def test_opacity_effect_order_caption_and_large_stack(self):
        layers = [dict(self.red, offset=.01, scale=1, volume=0) for _ in range(8)]
        layers += [dict(self.green, offset=.1, scale=1, opacity=.5, volume=0,
                        effect="Mono", intensity=.65)]
        title = dict(text="CLIP", position="Center", size=90, start=.2, end=.8)
        preview = sequence.frame(self.main, [title], .35, .35, width=320, layers=layers)
        result = sequence.render([dict(self.main, end=.95)], [title], self.dest, 100000,
                                 layers=layers, proxy=True)
        self.assertFalse(engine.probe(self.dest).has_audio)
        for im in [preview,engine.thumbnail(result.path, at=.35,width=320)]:
            rgb = Image.open(BytesIO(im)).convert("RGB")
            r,g,b = rgb.getpixel((36,32))
            self.assertTrue(145<r<225 and 62<g<150 and 20<b<85,(r,g,b))
            self.assertGreater(rgb.getchannel("B").getextrema()[1],195)

    def test_invalid_layer_never_overwrites_input(self):
        dest = self.red["path"]
        before = dest.read_bytes()
        with self.assertRaises(engine.ClipFitError):
            sequence.render([self.main], [], dest, 200000, overwrite=True, layers=self.layers)
        self.assertEqual(dest.read_bytes(), before)
        for edit in (dict(x=-.1),dict(opacity=2),dict(offset=-1),dict(scale=0)):
            with self.assertRaises(engine.ClipFitError):
                sequence.render([self.main], [], self.dest, 200000, layers=[dict(self.green,**edit)])
            self.assertFalse(self.dest.exists())


if __name__=="__main__":
    unittest.main()
