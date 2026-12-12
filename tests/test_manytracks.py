"""Exercise additional video and music lanes with real Tk gestures."""
from pathlib import Path
import tkinter as tk
import unittest
from unittest.mock import patch

from clipfit.tracks import Tracks


class LayerGestureTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"No Tk display: {exc}")
        self.addCleanup(self.root.destroy)
        self.root.geometry("990x178")
        self.clip = dict(path=Path("clip.mp4"), start=0., end=12., duration=12.)
        self.layers = [dict(self.clip, start=1., end=9., speed=2., offset=2.)]
        self.songs = [dict(music=Path("music.wav"), music_start=1., music_end=5., music_offset=2.)]
        self.selected = ("video", 0)
        self.changes = []
        self.moves = []
        self.track = Tracks(self.root, self.select, lambda *_: None, self.trim,
                            lambda i, j: self.moves.append((i, j)), on_offset=self.move)
        self.track.pack(fill="both", expand=True)
        self.canvas = self.track.canvas
        photo = tk.PhotoImage(width=104, height=58)
        photo.put("#bbd3fa", to=(0, 0, 104, 58))
        self.photos = {self.clip["path"]: photo}
        worker = patch("clipfit.tracks._waveform", return_value=(.25, .50, .75))
        self.wave = worker.start()
        self.addCleanup(worker.stop)
        self.refresh()

    def select(self, kind, index):
        self.selected = kind, index

    def refresh(self):
        self.track.update_project([self.clip], [], {}, self.selected, self.photos,
                                  layers=self.layers, songs=self.songs)
        self.root.update()

    def move(self, kind, index, offset):
        if kind == "layer":
            self.layers[index]["offset"] = offset
        else:
            self.songs[index]["music_offset"] = offset
        self.changes.append((kind, index, offset))
        self.refresh()

    def trim(self, kind, index, start, end):
        if kind == "layer":
            row = self.layers[index]
            row["offset"] += (start-row["start"])/row["speed"]
            row.update(start=start, end=end)
        else:
            row = self.songs[index]
            row["music_offset"] += start-row["music_start"]
            row.update(music_start=start, music_end=end)
        self.refresh()

    def drag(self, key, a, b):
        block = next(block for block in self.track.blocks if block.key == key)
        y = (block.top + block.bottom) // 2
        for event, t in (("<ButtonPress-1>", a), ("<B1-Motion>", b), ("<ButtonRelease-1>", b)):
            self.canvas.event_generate(event, x=round(self.track.xpos(t)), y=y)
            self.root.update()
        self.assertEqual(self.selected, key)

    def test_independent_overlay_drag_and_source_time_trim(self):
        self.drag(("layer", 0), 3., 6.)
        self.assertAlmostEqual(self.layers[0]["offset"], 5., delta=.025)
        self.assertEqual(self.songs[0]["music_offset"], 2.)
        self.drag(("layer", 0), 5.04, 6.04)
        self.assertAlmostEqual(self.layers[0]["start"], 3., delta=.04)
        self.assertAlmostEqual(self.layers[0]["offset"], 6., delta=.03)
        self.drag(("layer", 0), 8.94, 7.94)
        self.assertAlmostEqual(self.layers[0]["end"], 7., delta=.04)
        self.assertEqual(self.clip["end"], 12.)

    def test_song_visible_after_selection_and_zoomed_drag(self):
        self.songs.append(dict(self.songs[0], music=Path("track2.wav")))
        self.selected = ("song", 1)
        self.refresh()
        self.track.seek(4.)
        self.track.zoom(2)
        self.drag(self.selected, 3., 4.)
        self.assertAlmostEqual(self.songs[1]["music_offset"], 3., delta=.025)
        self.drag(self.selected, 3.015, 4.015)
        self.assertAlmostEqual(self.songs[1]["music_start"], 2., delta=.025)
        self.assertAlmostEqual(self.songs[1]["music_offset"], 4., delta=.025)
        self.assertEqual(self.songs[0]["music_offset"], 2.)
        self.assertEqual(self.layers[0]["offset"], 2.)

    def test_virtual_rows_and_visible_waveforms(self):
        self.layers = [dict(self.layers[0]) for _ in range(600)]
        self.songs = [dict(self.songs[0], music=Path(str(i)+".wav")) for i in range(600)]
        self.selected = ("song", 599)
        self.refresh()
        self.assertTrue(self.track.scroll.winfo_ismapped())
        self.assertIn(self.selected, [b.key for b in self.track.blocks])
        self.assertLess(len(self.track.blocks), 8)
        self.assertLess(len(self.track._visible_waves), 8)
        self.assertIn(("video", 0), [b.key for b in self.track.blocks])
        self.track._vertical("moveto", 0)
        self.assertIn(("layer", 0), [b.key for b in self.track.blocks])
        self.assertFalse(self.track._visible_waves)
        self.canvas.focus_force()
        self.root.update()
        self.canvas.event_generate("<KeyPress-Next>")
        self.root.update()
        self.assertGreater(self.track._first, 0)
        self.layers.clear()
        self.songs.clear()
        self.selected = ("video", 0)
        self.refresh()
        self.assertFalse(self.track.scroll.winfo_ismapped())
        self.assertEqual(self.track._first, 0)

    def test_layer_label_seeks_to_offscreen_layer(self):
        self.track.zoom(9.)
        layer = next(b for b in self.track.blocks if b.kind == "layer")
        y = (layer.top+layer.bottom)//2
        for event in ("<ButtonPress-1>", "<ButtonRelease-1>"):
            self.canvas.event_generate(event, x=33, y=y)
            self.root.update()
        self.assertEqual(self.selected, ("layer", 0))
        self.assertEqual(self.track.head, 2.)
        self.assertGreater(self.track.offset, 0.)

    def test_main_sequence_reorders_while_scrolled(self):
        clips = [dict(self.clip, end=1.) for _ in range(120)]
        self.track.update_project(clips, [], {}, self.selected, self.photos,
                                  layers=self.layers, songs=self.songs)
        self.track.zoom(12.)
        self.track.seek(85.)
        self.root.update()
        self.assertLess(len(self.track.blocks), 20)
        self.drag(("video", 84), 84.5, 87.5)
        self.assertEqual(self.moves, [(84, 87)])


if __name__ == "__main__":
    unittest.main()
