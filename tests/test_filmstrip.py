"""Check that timeline tiles describe real clip times, not the poster frame."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from clipfit.filmstrip import Filmstrip, decode_tile, visible_tiles
from clipfit.tracks import Tracks


class FilmstripTests(unittest.TestCase):
    def test_cropped_and_uncropped_tiles_refer_to_same_source_times(self):
        all_tiles = list(visible_tiles(20, 520, 22, 519, 3, 13))
        window = list(visible_tiles(20, 520, 155, 392, 3, 13))
        times = {x: at for x, _, _, at in all_tiles}
        self.assertGreater(len(window), 1)
        for x, left, count, at in window:
            self.assertEqual(at, times[x])
            self.assertGreaterEqual(left, 155)
            self.assertLessEqual(left + count, 392)
        self.assertEqual(sorted(set(times.values())), list(times.values()))
        self.assertTrue(all(3 <= at < 13 for at in times.values()))

    def test_tile_count_is_bounded_by_visible_width_not_clip_length(self):
        tiles = list(visible_tiles(-500000, 500000, 85, 1400, .1, 1000))
        self.assertLessEqual(len(tiles), 14)
        self.assertEqual(list(visible_tiles(20, 22, 24, 24, 0, 1)), [])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "Media tools required")
    def test_red_green_and_blue_segments_have_distinct_tiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "Changing colors.mp4"
            subprocess.run([
                "ffmpeg", "-nostdin", "-v", "error",
                "-f", "lavfi", "-i", "color=red:s=160x90:r=25:d=1",
                "-f", "lavfi", "-i", "color=lime:s=160x90:r=25:d=1",
                "-f", "lavfi", "-i", "color=blue:s=160x90:r=25:d=1",
                "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0",
                "-c:v", "libx264", "-threads", "1", str(clip),
            ], check=True, timeout=20)
            cells = list(visible_tiles(0, 318, 2, 317, 0, 3))
            self.assertEqual(len(cells), 3)
            for channel, (_, _, _, at) in enumerate(cells):
                tile = decode_tile(clip, at)
                self.assertEqual(tile.size, (104, 58))
                pixel = tile.getpixel((52, 29))
                self.assertGreater(pixel[channel], 200)
                self.assertTrue(all(value < 60 for i, value in enumerate(pixel) if i != channel))

    def test_close_drains_active_decoder_before_source_cleanup(self):
        tracks = SimpleNamespace(drag=None, after=Mock(return_value="timer"), after_cancel=Mock())
        strip = Filmstrip(tracks)
        entered, release, closed = threading.Event(), threading.Event(), threading.Event()
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.mp4"
            source.write_bytes(b"fixture")
            def hold_file(path, *_):
                with path.open("rb"):
                    entered.set()
                    if not release.wait(3):
                        raise RuntimeError("test decoder stalled")
                return None
            strip.visible[(source, 0)] = None
            with patch("clipfit.filmstrip.decode_tile", side_effect=hold_file):
                strip._start_latest()
                self.assertTrue(entered.wait(2))
                closer = threading.Thread(target=lambda: (strip.close(), closed.set()))
                closer.start()
                try:
                    self.assertFalse(closed.wait(.05))
                finally:
                    release.set()
                    closer.join(3)
                self.assertTrue(closed.is_set())
                self.assertIsNone(strip.worker)
                self.assertIsNone(strip.running)
                tracks.after_cancel.assert_called_once_with("timer")
                source.unlink()
                strip.start()
                self.assertIsNone(strip.timer)

    def test_scrubbing_updates_head_but_only_decodes_latest_pointer_position(self):
        track = SimpleNamespace(
            head=0., enabled=True, _scrub_timer=None, _scrub_time=None,
            after=Mock(return_value="timer"), after_cancel=Mock(), on_seek=Mock(),
        )
        track.seek = lambda t: setattr(track, "head", t)
        track._deliver_scrub = lambda: Tracks._deliver_scrub(track)
        track._cancel_scrub = lambda: Tracks._cancel_scrub(track)
        for t in (.2, .8, 1.5):
            Tracks._scrub(track, t, coalesce=True)
        self.assertEqual(track.head, 1.5)
        track.after.assert_called_once()
        track.on_seek.assert_not_called()
        track._deliver_scrub()
        track.on_seek.assert_called_once_with(1.5)
        Tracks._scrub(track, 1.8, coalesce=True)
        Tracks._scrub(track, 2.1)
        track.after_cancel.assert_called_once_with("timer")
        self.assertEqual(track.on_seek.call_args_list[-1].args, (2.1,))


if __name__ == "__main__":
    unittest.main()
