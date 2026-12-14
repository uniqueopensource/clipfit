"""Drive the desktop editor's public controls through real media workflows."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch

from PIL import Image

from clipfit import captions, engine, music, project, sequence, studio


def descendants(parent):
    for widget in parent.winfo_children():
        yield widget
        yield from descendants(widget)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "Media tools required")
class DesktopWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name).resolve()
        cls.movie = cls.folder / "Camera clip.mp4"
        cls.picture = cls.folder / "Still.png"
        Image.new("RGB", (151, 99), "green").save(cls.picture)
        subprocess.run([
            "ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
            "testsrc2=size=320x180:rate=30:duration=3", "-f", "lavfi", "-i",
            "sine=frequency=440:duration=3", "-c:v", "libx264", "-threads", "2",
            "-preset", "ultrafast", "-c:a", "aac", str(cls.movie),
        ], check=True, timeout=20)

    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk desktop required: {exc}")
        self.errors = []
        self.root.report_callback_exception = lambda _, exc, tb: self.errors.append(exc)
        for name in ("filedialog", "messagebox", "open_video"):
            mock = patch.object(studio, name)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)
        self.messagebox.askyesnocancel.return_value = False
        self.filedialog.askopenfilename.return_value = ""
        self.filedialog.askopenfilenames.return_value = (str(self.movie),)
        self.filedialog.asksaveasfilename.return_value = ""
        self.app = studio.Studio(self.root)
        self.addCleanup(self.shutdown)
        self.root.geometry("1100x720")
        self.root.update()
        self.press(self.app.library.body, "+ Add videos")
        self.wait()
        self.assertEqual(self.app.clips[0]["path"], self.movie)

    def shutdown(self):
        if self.app.busy:
            self.app.stop.set()
        self.app.dirty = False
        try:
            self.wait()
        finally:
            self.app.close()

    def wait(self, ready=None):
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            self.root.update()
            if self.errors:
                raise self.errors[0]
            self.messagebox.showerror.assert_not_called()
            if not self.app.busy and not self.app.drawing and (ready is None or ready()):
                return
            time.sleep(.01)
        self.fail("Editor remained busy: " + self.app.status["text"])

    def press(self, parent, label):
        for button in descendants(parent):
            if isinstance(button, (tk.Button, ttk.Button)) and str(button.cget("text")).strip() == label:
                button.invoke()
                return
        self.fail("Missing button: " + label)

    def test_import_batch_keeps_valid_media_and_names_unreadable_file(self):
        unreadable = self.folder / "Incomplete recording.mp4"
        unreadable.write_bytes(b"This is not a complete MP4.")
        original = list(self.app.clips)
        self.filedialog.askopenfilenames.return_value = (str(unreadable), str(self.movie))
        self.press(self.app.library.body, "+ Add videos")
        self.wait()
        self.assertEqual(self.app.clips[:1], original)
        self.assertEqual(self.app.clips[1]["path"], self.movie)
        self.messagebox.showwarning.assert_called_once()
        self.assertIn("Incomplete recording.mp4", self.messagebox.showwarning.call_args.args[1])
        self.assertIn("Imported 1", self.app.status.cget("text"))
        self.assertIn(("All files", "*"), self.filedialog.askopenfilenames.call_args.kwargs["filetypes"])

    def test_tool_rail_filters_transitions_captions_and_snapshot(self):
        app = self.app
        rail = app.library.rail_items
        for section, control in rail.items():
            control.invoke()
            self.assertEqual(app.library.section, section)
        rail["Effects"].invoke()
        self.press(app.library.body, "Browse effects")
        for effect in sequence.EFFECTS:
            self.press(app.inspector.body, effect)
            self.assertEqual(app.clips[0]["effect"], effect)
        self.press(app.inspector.body, "Reset effects")
        self.press(app.library.body, "Adjust picture")
        self.press(app.inspector.body, "Flip horizontal")
        self.assertTrue(app.clips[0]["flip"])
        self.press(app.inspector.body, "Rotate  0°")
        self.assertEqual(app.clips[0]["rotate"], 90)
        rail["Transition"].invoke()
        for name in sequence.TRANSITIONS:
            if name != "Cut":
                self.press(app.library.body, name)
                self.assertEqual(app.clips[0]["transition"], name)
        app.more.invoke("Reset selected clip")
        self.assertTrue(all(app.clips[0][k] == v for k, v in project.DEFAULT.items()))
        for label, ratio in project.LAYOUTS.items():
            app.shape.set(label)
            app.shape.event_generate("<<ComboboxSelected>>")
            self.assertEqual(app.aspect, ratio)
        rail["Text"].invoke()
        self.press(app.library.body, "Watch next")
        self.assertEqual(app.overlays[0]["text"], "Watch next")
        self.press(app.timeline_area, "Delete")
        rail["Stickers"].invoke()
        self.press(app.library.body, "★")
        self.assertTrue(app.overlays[0]["sticker"])
        rail["Captions"].invoke()
        vtt = self.folder / "Words.vtt"
        vtt.write_text("WEBVTT\n\n00:00.200 --> 00:01.500\nHello editor\n", encoding="utf-8")
        self.filedialog.askopenfilename.return_value = str(vtt)
        self.press(app.library.body, "Import SRT or VTT…")
        self.assertEqual(app.overlays[-1]["text"], "Hello editor")
        srt = self.folder / "Words.srt"
        self.filedialog.asksaveasfilename.return_value = str(srt)
        self.press(app.library.body, "Save subtitles as SRT…")
        cues = captions.read_captions(srt, app.total)
        self.assertEqual([x["text"] for x in cues], ["Hello editor"])
        txt = self.folder / "Transcript.txt"
        self.filedialog.asksaveasfilename.return_value = str(txt)
        self.press(app.library.body, "Save transcript as text…")
        self.assertEqual(txt.read_text(encoding="utf-8").strip(), "Hello editor")
        frame = self.folder / "Frame.png"
        self.filedialog.asksaveasfilename.return_value = str(frame)
        app.menu.invoke("Save current frame…")
        self.wait()
        with Image.open(frame) as picture:
            self.assertGreater(picture.height, picture.width)
            picture.verify()

    def test_individual_track_locks_follow_songs_across_delete_and_undo(self):
        app = self.app
        self.filedialog.askopenfilenames.return_value = (str(self.movie), str(self.movie))
        self.press(app.timeline_area, "+ Video track")
        self.wait()
        self.assertEqual(len(app.layers), 2)
        app.select("layer", 0)
        app.more.invoke("Lock or unlock selected track")
        app.move_extra("layer", 0, .75)
        self.assertAlmostEqual(app.layers[0]["offset"], 0.)
        app.select("layer", 1)
        app.move_extra("layer", 1, .75)
        self.assertAlmostEqual(app.layers[1]["offset"], .75)

        audio = self.folder / "Short song.wav"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
                        "-i", "sine=frequency=660:duration=0.5", str(audio)],
                       check=True, timeout=15)
        app.apply_music(dict(music=audio, music_start=0., music_end=.5,
                             music_volume=.5, original_volume=1.))
        self.press(app.timeline_area, "Duplicate")
        self.press(app.timeline_area, "Duplicate")
        self.assertEqual([s["music_offset"] for s in app.songs], [.5, 1.])
        app.select("song", 1)
        app.more.invoke("Lock or unlock selected track")
        app.select("song", 0)
        self.press(app.timeline_area, "Delete")
        self.assertEqual(len(app.songs), 1)
        app.select("song", 0)
        app.move_extra("song", 0, 1.5)
        self.assertAlmostEqual(app.songs[0]["music_offset"], 1.)
        self.press(app.timeline_area, "Undo")
        self.assertEqual([s["music_offset"] for s in app.songs], [.5, 1.])
        app.select("song", 1)
        self.press(app.timeline_area, "Delete")
        self.assertEqual(len(app.songs), 2)
        app.select("song", 0)
        app.move_extra("song", 0, .25)
        self.assertEqual([s["music_offset"] for s in app.songs], [.25, 1.])
        self.wait(lambda: not app.tracks._wave_running)

    @patch("clipfit.music.messagebox.showerror")
    def test_detach_music_dialog_split_layers_and_project_roundtrip(self, error):
        app = self.app
        audio = self.folder / "Detached.wav"
        self.filedialog.asksaveasfilename.return_value = str(audio)
        app.more.invoke("Detach audio…")
        self.wait()
        self.assertAlmostEqual(engine.probe_music(audio), 3, delta=.05)
        self.assertEqual(app.clips[0]["volume"], 0.)
        app.seek(.25)
        with patch("clipfit.music.filedialog.askopenfilename", return_value=str(audio)):
            self.press(app.timeline_area, "+ Music track")
            dialog = next(w for w in self.root.winfo_children() if isinstance(w, music.MusicDialog))
            self.wait(lambda: dialog.pending is None)
        error.assert_not_called()
        dialog.start.set("0.2")
        dialog.end.set("2.2")
        dialog.original.set(33)
        dialog.apply_button.invoke()
        self.assertAlmostEqual(app.music["music_offset"], .25)
        app.more.invoke("Mute or restore sound")
        self.assertEqual(app.music["original_volume"], 0.)
        app.library.rail_items["Audio"].invoke()
        self.press(app.library.body, "Mute / unmute")
        self.assertAlmostEqual(app.music["original_volume"], .33)
        self.press(app.timeline_area, "+")
        self.assertGreater(app.tracks.factor, 1.)
        self.press(app.timeline_area, "Fit")
        self.assertEqual(app.tracks.factor, 1.)
        app.seek(1.)
        self.press(app.timeline_area, "Split")
        self.assertAlmostEqual(app.music["music_end"], .95)
        self.assertAlmostEqual(app.songs[0]["music_start"], .95)
        app.move_extra("song", 0, 1.25)
        self.press(app.timeline_area, "Duplicate")
        self.assertEqual(len(app.songs), 2)
        self.press(app.timeline_area, "Undo")
        self.assertEqual(len(app.songs), 1)
        app.seek(.4)
        self.filedialog.askopenfilenames.return_value = (str(self.picture),)
        self.press(app.timeline_area, "+ Video track")
        self.wait()
        self.assertAlmostEqual(app.layers[0]["offset"], .4)
        app.seek(1.4)
        self.press(app.timeline_area, "Split")
        self.assertAlmostEqual(app.layers[1]["start"], 1.)
        self.assertAlmostEqual(app.layers[1]["offset"], 1.4)
        path = self.folder / "Multitrack.clipfit"
        self.filedialog.asksaveasfilename.return_value = str(path)
        app.menu.invoke("Save project")
        self.assertTrue(path.is_file())
        app.menu.invoke("New project")
        self.assertFalse(app.songs or app.layers)
        self.filedialog.askopenfilename.return_value = str(path)
        app.menu.invoke("Open project…")
        self.wait()
        self.assertEqual(len(app.layers), 2)
        self.assertAlmostEqual(app.songs[0]["music_offset"], 1.25)
        self.assertTrue(app.layers[0]["path"].is_file())
        target = self.folder / "Final.mp4"
        self.filedialog.asksaveasfilename.return_value = str(target)
        app.limit.set("0.48")
        app.export.invoke()
        self.wait()
        self.assertTrue(target.samefile(app.result))
        self.assertLessEqual(target.stat().st_size, 480000)
        info = engine.probe(target)
        self.assertTrue(info.has_audio)
        self.assertAlmostEqual(info.duration, 3., delta=.08)
        app.open_result.invoke()
        self.open_video.assert_called_once_with(target)
