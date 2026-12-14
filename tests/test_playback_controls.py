"""Playback regressions. Tk, the monotonic clock and waveOut are test boundaries."""
from pathlib import Path
import queue
import shutil
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from clipfit import player, project, studio


class PlaybackControls(unittest.TestCase):
    def setUp(self):
        self.now = 100.
        self.enterContext(patch.object(player.time, "monotonic", side_effect=lambda: self.now))
        self.enterContext(patch.object(player.tk, "PhotoImage", side_effect=lambda **kw: kw["data"]))
        self.decode = self.enterContext(patch.object(player.threading, "Thread"))
        app = self.app = object.__new__(studio.Studio)
        app.root = Mock()
        app.draw, app.show_time, app.request_frame = Mock(), Mock(), Mock()
        app.playbtn, app.canvas = Mock(), Mock()
        app.canvas.winfo_width.return_value = app.canvas.winfo_height.return_value = 2
        app.player = player.Player(app.root, app.play_frame, app.ended, self.fail)
        self.addCleanup(app.player.stop)
        app.busy = app.closing = False
        app.clips = [dict(project.DEFAULT, path=Path("camera.mp4"), start=3., end=7.)]
        app.layers, app.songs, app.overlays, app.music = [], [], [], {}
        app.layout, app.fit = Mock(), Mock()
        app.layout.get.return_value = "Original size"
        app.fit.get.return_value = "fit"
        app.position = .25
        app.revision = 10
        app.proxy = app.request = None
        app.events = queue.SimpleQueue()

    def start(self):
        app = self.app
        app.play()
        session = app.player._session
        session.sound_ready.set()
        for x in range(4):
            session.frames.put(bytes([x]) * 12)
        app.player._tick(session)
        return session

    def test_pause_freezes_picture_and_sound_then_continues_without_reopening(self):
        app = self.app
        app.request = stale = ("slow scrub request",)
        session = self.start()
        device = session.device = Mock()
        device.pause.return_value = device.restart.return_value = 0
        self.now += .06
        app.player._tick(session)
        image = app.display_image
        app.play()
        self.assertFalse(app.player.playing)
        app.playbtn.configure.assert_called_with(text="Play")
        device.pause.assert_called_once_with(device.handle)
        self.now += 10
        app.player._tick(session)  # queued callback after pause
        app.events.put(("frame", stale, b"stale", None))
        app.poll()
        self.assertIs(app.display_image, image)
        self.assertAlmostEqual(app.position, .30)
        app.play()
        app.player._expire(session, 100.06)  # cancelled expiry after resume
        device.restart.assert_called_once_with(device.handle)
        app.playbtn.configure.assert_called_with(text="Pause")
        self.assertTrue(app.player.playing)
        self.decode.assert_called_once()
        self.now += .05
        app.player._tick(session)
        self.assertAlmostEqual(app.position, .35)
        self.assertNotEqual(app.display_image, image)

    def test_seek_releases_warm_session_and_rejects_old_ticks(self):
        app = self.app
        old = self.start()
        app.play()
        app.seek(1.5)
        self.assertTrue(old.stop.is_set())
        app.request_frame.assert_called_once()
        app.play()
        self.assertAlmostEqual(app.player._session.start, 4.5)
        app.player._tick(old)
        self.assertEqual(app.position, 1.5)

    def test_expiry_preserves_seek_point_including_final_50ms(self):
        app = self.app
        app.position = 3.98
        session = self.start()
        self.assertAlmostEqual(session.start, 6.98)
        app.play()
        self.now += 15
        app.player._expire(session, session.paused_at)
        self.assertTrue(session.stop.is_set())
        app.play()
        self.assertAlmostEqual(app.player._session.start, 6.98)
        app.seek(app.total)
        app.play()
        self.assertEqual(app.player._session.start, 3.)

    def test_pause_before_first_frame_cancels_startup(self):
        app = self.app
        app.play()
        old = app.player._session
        app.play()
        self.assertTrue(old.stop.is_set())
        self.assertFalse(app.player.playing)
        self.assertEqual(app.position, .25)

    def test_device_without_native_pause_restarts_from_displayed_time(self):
        app = self.app
        session = self.start()
        session.device = Mock()
        session.device.pause.return_value = 1
        self.now += .06
        app.player._tick(session)
        app.play()
        self.assertTrue(session.stop.is_set())
        app.play()
        self.assertAlmostEqual(app.player._session.start, 3.30)

    def test_late_cancel_or_changed_project_cannot_start_proxy(self):
        app = self.app
        app.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        app.work, app.say, app.cap = Mock(), Mock(), Mock(return_value=10)
        app.stop = threading.Event()
        for event in ("cancel", "seek", "edit", "ok"):
            with self.subTest(event=event):
                app.stop.clear()
                app.render("play")
                done = app.work.call_args.args[2]
                if event == "cancel":
                    app.stop.set()
                elif event == "seek":
                    app.seek(1.)
                elif event == "edit":
                    app.revision += 1
                done(SimpleNamespace(path=app.temp/"rendered.mp4", size_bytes=100))
                self.assertEqual(app.player.playing, event == "ok")
                if event == "ok":
                    self.assertEqual(app.player._session.start, 1.)
                else:
                    self.assertIsNone(app.proxy)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "media tools required")
class DecodeAfterSeek(unittest.TestCase):
    def test_non_keyframe_and_last_partial_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"red then blue.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "color=red:s=96x64:d=0.5:r=20", "-f", "lavfi", "-i",
                            "color=blue:s=96x64:d=0.5:r=20", "-filter_complex",
                            "[0:v][1:v]concat=n=2:v=1:a=0", "-c:v", "libx264",
                            "-sc_threshold", "0", "-g", "100", str(path)], check=True)
            for at, channel in ((.3, 0), (.6, 2), (.98, 2)):
                session = player._Session(path, at, 1., 96, 64)
                frames = []
                session.send = frames.append
                session.decode()
                self.assertIsNone(frames[-1])
                self.assertIsInstance(frames[0], bytes)
                self.assertGreater(frames[0][channel], 220)
                self.assertLess(frames[0][2-channel], 25)
