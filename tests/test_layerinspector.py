"""Exercise real Tk controls for extra video and music tracks."""
from pathlib import Path
import tkinter as tk
import unittest

from clipfit.inspector import Inspector, _Slider


class InspectorTrackTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"No Tk display: {exc}")
        self.addCleanup(self.root.destroy)
        self.root.geometry("244x365")
        self.changes = []
        self.panel = Inspector(self.root, lambda *args: self.changes.append(args))
        self.panel.pack(fill="both", expand=True)
        self.clip = dict(path=Path("lecture.mp4"), start=1., end=5., duration=42.,
                         offset=1., scale=.3, x=.5, y=.5, opacity=.75)

    def input_time(self, field, text):
        field.focus_force()
        self.root.update()
        field.delete(0, "end")
        field.insert(0, text)
        field.event_generate("<Return>")
        self.root.update()

    def sliders(self):
        return [w for w in self.panel.body.winfo_children() if isinstance(w, _Slider)]

    def test_layer_placement_source_time_and_tabs(self):
        self.panel.update_selection("layer", 12, self.clip, 10.)
        self.root.update()
        self.assertEqual(self.panel.tab, "Layer")
        self.input_time(self.panel.offset_entry, "00:05.4")
        self.assertEqual(self.changes[-1], ("layer", 12, {"offset": 5.4}))
        self.input_time(self.panel.offset_entry, "00:12")
        self.assertEqual(len(self.changes), 1)
        self.input_time(self.panel.offset_entry, "5.4")
        for widget, name in zip(self.sliders(), ("scale", "x", "y", "opacity"), strict=True):
            widget._set(.8)
            self.assertEqual(self.changes[-1], ("layer", 12, {name: .8}))
        self.panel.show_tab("Clip")
        self.root.update()
        self.input_time(self.panel.time_entries[1], "00:15")
        self.assertEqual(self.changes[-1], ("layer", 12, {"end": 15.}))
        self.panel.show_tab("Adjust")
        self.sliders()[0]._set(1.2)
        self.assertEqual(self.changes[-1], ("layer", 12, {"zoom": 1.2}))
        self.panel.show_tab("Effects")
        self.root.update()
        self.assertEqual(self.panel.tab, "Effects")
        self.panel.show_tab("Layer")
        self.panel.update_selection("video", 2, self.clip, 10.)
        self.root.update()
        self.assertEqual(self.panel.tab, "Clip")
        self.assertEqual(len(self.panel.head.winfo_children()), 3)

    def test_song_keeps_its_own_index_and_primary_still_opens(self):
        data = dict(music=Path("music clip.wav"), music_start=1., music_end=4.,
                    music_offset=2., music_volume=.45)
        self.panel.update_selection("song", 17, data, 12.)
        self.root.update()
        self.input_time(self.panel.offset_entry, "00:03")
        self.assertEqual(self.changes[-1], ("song", 17, {"music_offset": 3.}))
        self.sliders()[0]._set(.95)
        self.assertEqual(self.changes[-1], ("song", 17, {"music_volume": .95}))
        self.panel.body.winfo_children()[-1].invoke()
        self.assertEqual(self.changes[-1], ("song", 17, {"edit": True}))
        self.panel.update_selection("music", 0, data, 12.)
        self.panel.body.winfo_children()[-1].invoke()
        self.assertEqual(self.changes[-1], ("music", 0, {"edit": True}))


if __name__ == "__main__":
    unittest.main()
