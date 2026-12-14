"""Import real media even when filenames or containers are misleading."""
from io import BytesIO
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from PIL import Image, features

from clipfit import engine, media_import, studio


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "Media tools required")
class ContentImportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.stop = threading.Event()

    def ff(self, *args):
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-filter_threads", "1", *map(str, args)],
                       check=True, timeout=35)

    def test_still_image_by_contents_not_name(self):
        still = self.folder / "Scan renamed as a video.mp4"
        Image.new("RGB", (61, 39), "orange").save(still, format="TIFF")
        picture = self.folder / "Portrait without a suffix"
        Image.new("RGB", (82, 40), "purple").save(picture, format="JPEG")
        original = [(file, file.read_bytes()) for file in (still, picture)]
        clips, errors = studio.prepare_import((still, picture), self.folder, self.stop, photo_duration=1.5)
        self.assertEqual(errors, [])
        self.assertEqual(len(clips), 2)
        for clip, frame in clips:
            self.assertTrue(clip["photo"])
            self.assertAlmostEqual(clip["duration"], 1.5, delta=.06)
            self.assertEqual(frame.size, (104, 58))
        for file, data in original:
            self.assertEqual(file.read_bytes(), data)

    @unittest.skipUnless(features.check("avif"), "This Pillow installation lacks AVIF")
    def test_avif_accepts_a_still_with_a_misleading_suffix(self):
        still = self.folder / "AVIF picture.jpg"
        Image.new("RGB", (40, 22), "green").save(still, format="AVIF")
        self.assertEqual(media_import.image_kind(still), "still")
        clips, errors = studio.prepare_import((still,), self.folder, self.stop, photo_duration=1.)
        self.assertEqual(errors, [])
        self.assertTrue(clips[0][0]["photo"])

    def test_dropped_video_and_audio_are_identified_by_tracks(self):
        encoded = self.folder / "clip.mp4"
        self.ff("-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25:duration=0.8",
                "-c:v", "libx264", "-threads", "1", encoded)
        misleading = encoded.with_suffix(".ogg")
        encoded.rename(misleading)
        audio = self.folder / "audio.data"
        self.ff("-f", "lavfi", "-i", "sine=frequency=750:duration=0.6", "-f", "wav", audio)
        soundtrack = self.folder / "Audio in an MP4.mp4"
        self.ff("-f", "lavfi", "-i", "sine=frequency=650:duration=0.8", "-c:a", "aac", soundtrack)
        cover = self.folder / "Cover.jpg"
        Image.new("RGB", (42, 40), "orange").save(cover)
        album = self.folder / "Audio and cover only.m4a"
        self.ff("-i", soundtrack, "-i", cover, "-map", "0:a", "-map", "1:v", "-c", "copy",
                "-disposition:v", "attached_pic", album)
        bad = self.folder / "Broken.mov"
        bad.write_bytes(b"not media")
        clips, tracks, skipped = studio.prepare_drop((misleading, audio, bad, soundtrack, album),
                                                     self.folder, self.stop)
        self.assertEqual([clip["path"] for clip, _ in clips], [misleading])
        self.assertEqual([p for p, _ in tracks], [audio, soundtrack, album])
        self.assertEqual([n for n, _ in skipped], [bad.name])

    def _assert_animation(self, fmt, suffix):
        path = self.folder / ("Animated colors" + suffix)
        one = Image.new("RGBA", (62, 42), "red")
        two = Image.new("RGBA", (62, 42), "blue")
        one.save(path, format=fmt, save_all=True, append_images=[two], duration=[240, 360], loop=0)
        original = path.read_bytes()
        clips, errors = studio.prepare_import((path,), self.folder, self.stop)
        self.assertEqual(errors, [])
        clip = clips[0][0]
        self.assertTrue(clip["generated"])
        self.assertFalse(clip["photo"])
        self.assertAlmostEqual(clip["duration"], .6, delta=.08)
        with Image.open(BytesIO(engine.thumbnail(clip["path"], at=.12))) as earlier:
            self.assertGreater(earlier.getpixel((8, 8))[0], 160)
        with Image.open(BytesIO(engine.thumbnail(clip["path"], at=.44))) as later:
            self.assertGreater(later.getpixel((8, 8))[2], 160)
        self.assertEqual(path.read_bytes(), original)

    def test_apng_keeps_frames_and_timing(self):
        self._assert_animation("PNG", ".png")

    @unittest.skipUnless(features.check("webp"), "This Pillow installation lacks WebP")
    def test_animated_webp_keeps_frames_and_timing(self):
        self._assert_animation("WEBP", ".webp")

    def test_multipage_tiff_is_not_silently_flattened(self):
        path = self.folder / "Scan.tif"
        a = Image.new("RGB", (40, 24), "green")
        b = Image.new("RGB", (40, 24), "purple")
        a.save(path, save_all=True, append_images=[b])
        clips, skipped = studio.prepare_import((path,), self.folder, self.stop)
        self.assertEqual(clips, [])
        self.assertIn("multiple pages", skipped[0][1])


class DropRoutingTests(unittest.TestCase):
    def test_links_and_network_locations_do_not_reach_a_decoder(self):
        bad = ("https://example.invalid/sample.mp4", "//example.invalid/share/demo.mp4")
        with unittest.mock.patch.object(engine, "_read_tool") as reader:
            clips, audio, skipped = studio.prepare_drop(bad, Path("."), threading.Event())
        self.assertEqual((clips, audio), ([], []))
        self.assertTrue(all("on this computer" in reason for _, reason in skipped))
        self.assertEqual(len(skipped), 2)
        reader.assert_not_called()

    def test_audio_attaches_after_a_visual_or_explains_missing_video(self):
        empty = SimpleNamespace(clips=[], locked=Mock(return_value=False),
                                add_dropped_audio=Mock(), report_import=Mock())
        audio = [(Path("music.data"), 2)]
        studio.Studio.finish_drop(empty, ([], audio, []), 0.)
        empty.add_dropped_audio.assert_not_called()
        self.assertIn("Add a video or photo", empty.report_import.call_args.args[1][0][1])

        def accept(clips):
            empty.clips.extend(clip for clip, frame in clips)

        empty.accept = accept
        clip = {"path": Path("photo.mp4")}
        studio.Studio.finish_drop(empty, ([(clip, None)], audio, []), .4)
        self.assertEqual(empty.clips, [clip])
        empty.add_dropped_audio.assert_called_once_with(audio, .4)
        empty.report_import.assert_called_with(2, [])


if __name__ == "__main__":
    unittest.main()
