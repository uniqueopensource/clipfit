"""Exercise the real Tk timeline when a desktop display is available."""
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from clipfit.engine import MediaInfo
from clipfit.ui import ClipFitApp, seconds


class TimelineTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"No Tk display: {exc}")
        self.addCleanup(self.destroy_window)
        self.app = ClipFitApp(self.root)
        self.root.geometry("710x560")
        self.root.update()
        self.app.source = Path("example.mp4")
        self.app.info = MediaInfo(12.0, 640, 360, True, 10_000_000)
        self.track = self.app.timeline
        self.track.set_clip(12.)
        self.app.end.set("00:12")
        self.root.update()

    def destroy_window(self):
        for callback in self.root.tk.call("after", "info"):
            self.root.after_cancel(callback)
        self.root.destroy()

    def drag(self, start, end, y=20):
        self.track.event_generate("<ButtonPress-1>", x=round(start), y=y)
        self.track.event_generate("<B1-Motion>", x=round(end), y=y)
        self.track.event_generate("<ButtonRelease-1>", x=round(end), y=y)
        self.root.update()

    def test_pointer_keyboard_and_typed_times_stay_in_sync(self):
        self.track.on_seek = lambda _: None
        self.drag(self.track.xpos(0)-4, self.track.xpos(2)-4)
        self.drag(self.track.xpos(12)+4, self.track.xpos(8)+4)
        _, a, b = self.app.settings()
        self.assertAlmostEqual(a, 2, delta=.06)
        self.assertAlmostEqual(b, 8, delta=.06)
        self.drag(self.track.xpos(5), self.track.xpos(6), y=45)
        self.assertAlmostEqual(self.track.head, 6, delta=.06)
        self.track.focus_force()
        self.track.event_generate("<KeyPress-o>")
        self.root.update()
        self.assertAlmostEqual(seconds(self.app.end.get()), self.track.head, places=3)
        self.app.start.set("00:03.120")
        self.assertEqual(self.track.start, 3.12)
        self.app.reset.invoke()
        self.assertEqual((self.track.start, self.track.end, self.track.head), (0., 12., 0.))
        self.assertTrue(self.app.trim_entries[-1].winfo_viewable())
        self.assertLessEqual(self.app.trim_entries[-1].winfo_rooty()+self.app.trim_entries[-1].winfo_height(),
                             self.root.winfo_rooty()+self.root.winfo_height())

    def test_drag_keeps_nonempty_range_at_both_ends(self):
        self.track.on_seek = lambda _: None
        self.drag(self.track.xpos(0)-4, self.track.xpos(12)+20)
        self.assertLess(self.track.start, self.track.end)
        self.assertEqual(self.app.settings()[2], 12.)
        self.app.reset.invoke()
        self.drag(self.track.xpos(12)+4, self.track.xpos(0)-20)
        self.assertEqual(self.app.settings()[1], 0.)
        self.assertGreater(self.track.end, self.track.start)

    def test_scrub_coalesces_intermediate_requests_and_ignores_stale_result(self):
        gate = threading.Event()
        called = []
        def thumbnail(source, *, at, width):
            called.append(at)
            gate.wait(1)
            return None
        with patch("clipfit.ui.engine.thumbnail", thumbnail):
            self.app.request_frame(0.)
            for i in range(1, 11):
                self.app.request_frame(i)
            gate.set()
            deadline = time.monotonic()+3
            while time.monotonic() < deadline and self.app.frame_running is not None:
                self.root.update()
                time.sleep(.01)
            self.assertEqual(called, [0., 10.])
            self.assertEqual(self.app.frame_shown[-1], 10.)


if __name__ == "__main__":
    unittest.main()
