"""Workspace controls, 4K sizing, and the import messages shown to editors."""
from types import SimpleNamespace
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from clipfit import studio
from clipfit.filmstrip import tile_size, visible_tiles
from clipfit.tracks import Tracks


class WorkspaceSizingTests(unittest.TestCase):
    def test_4k_timeline_sizes_keep_room_for_viewer_at_all_three_dpi_scales(self):
        for scale in (1, 1.5, 2):
            with self.subTest(scale=scale):
                minimum, window = studio.window_sizes(3840, 2160, scale)
                self.assertLessEqual(minimum[1], window[1])
                for height in (window[1], 2160 - round(94 * scale)):
                    std = studio.timeline_height(height, scale)
                    tall = studio.timeline_height(height, scale, tall=True)
                    self.assertGreater(tall, std)
                    self.assertLessEqual(tall, height * .48 + 1)
                    self.assertGreater(height - tall, round(210 * scale))
        self.assertLessEqual(studio.timeline_height(610, 1, tall=True), 293)

    def test_4k_paused_viewer_has_more_pixels_but_never_overallocates(self):
        self.assertEqual(studio.preview_edge(1024, 520, 3840, 2160), 924)
        self.assertEqual(studio.preview_edge(2900, 1250, 3840, 2160), 2048)
        self.assertEqual(studio.preview_edge(2900, 1400, 1080, 1920), 1400)
        self.assertEqual(studio.preview_edge(0, 0, 3840, 2160), 50)

    def test_4k_timeline_tiles_stay_sharp_and_show_distinct_times(self):
        self.assertEqual([tile_size(scale) for scale in (1, 1.5, 2)],
                         [(104, 58), (156, 87), (208, 116)])
        width, _ = tile_size(2)
        full = list(visible_tiles(0, 1100, 2, 1099, 1, 21, width=width, gap=4))
        cropped = list(visible_tiles(0, 1100, 200, 800, 1, 21, width=width, gap=4))
        times = {x: at for x, _, _, at in full}
        self.assertEqual([at for *_, at in cropped], [times[x] for x, *_ in cropped])
        self.assertEqual(len(set(times.values())), len(full))

    def test_frame_controls_step_one_project_frame_and_ignore_busy_jobs(self):
        app = SimpleNamespace(position=1.5, clips=[{}], busy=False, seek=Mock())
        studio.Studio.step_frame(app, -1)
        studio.Studio.step_frame(app, 1)
        self.assertAlmostEqual(app.seek.call_args_list[0].args[0], 1.5 - 1/30)
        self.assertAlmostEqual(app.seek.call_args_list[1].args[0], 1.5 + 1/30)
        app.busy = True
        studio.Studio.step_frame(app, 1)
        app.busy, app.clips = False, []
        studio.Studio.step_frame(app, -1)
        self.assertEqual(app.seek.call_count, 2)

    def test_arrow_with_timeline_focus_uses_same_frame_step(self):
        tracks = SimpleNamespace(enabled=True, duration=5., head=2., _scrub=Mock())
        self.assertEqual(Tracks._key(tracks, SimpleNamespace(keysym="Left", state=0)), "break")
        self.assertAlmostEqual(tracks._scrub.call_args.args[0], 2 - 1/30)
        Tracks._key(tracks, SimpleNamespace(keysym="Right", state=1))
        tracks._scrub.assert_called_with(3.)

    def test_all_failed_import_is_an_error_and_partial_add_is_a_warning(self):
        app = SimpleNamespace(root=Mock(), say=Mock(), report_import=Mock())
        with patch.object(studio, "messagebox") as messages:
            problems = [("broken.mp4", "Could not decode")]
            studio.Studio.report_import(app, 0, problems)
            messages.showerror.assert_called_once()
            messages.showwarning.assert_not_called()
            studio.Studio.report_import(app, 2, problems)
            messages.showwarning.assert_called_once()
            self.assertIn("Imported 2; skipped 1", messages.showwarning.call_args.args[1])

    def test_insert_is_atomic_even_when_a_sibling_file_was_read(self):
        app = SimpleNamespace(report_import=Mock())
        accept = Mock()
        clips = [({"path": "okay.mp4"}, None)]
        bad = [("unreadable.mp4", "Could not decode")]
        studio.Studio.finish_import(app, (clips, bad), accept, atomic=True)
        accept.assert_not_called()
        self.assertEqual(app.report_import.call_args.args, (0, bad))
        self.assertIn("unchanged", app.report_import.call_args.kwargs["message"])
        studio.Studio.finish_import(app, (clips, []), accept, atomic=True)
        accept.assert_called_once_with(clips)


class DesktopWorkspaceTests(unittest.TestCase):
    def test_native_views_and_fullscreen_restoration(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"A Tk display is required: {exc}")
        app = studio.Studio(root)
        self.addCleanup(app.close)
        errors = []
        root.report_callback_exception = lambda _, value, _tb: errors.append(value)
        root.update()
        self.assertTrue(app.library.winfo_viewable())
        self.assertTrue(app.inspector.winfo_viewable())
        standard = app.timeline_area.winfo_height()
        middle = app.canvas.winfo_width()
        app.view_menu.invoke("Wide preview")
        root.update()
        self.assertFalse(app.library.winfo_viewable())
        self.assertFalse(app.inspector.winfo_viewable())
        self.assertGreater(app.canvas.winfo_width(), middle)
        self.assertTrue(app.view_button.winfo_viewable())
        self.assertTrue(app.prev_frame_button.winfo_viewable())
        self.assertTrue(app.next_frame_button.winfo_viewable())
        app.fullscreen()
        root.update()
        app.fullscreen()
        root.update()
        self.assertFalse(app.library.winfo_viewable())
        self.assertFalse(app.inspector.winfo_viewable())
        app.view_menu.invoke("Tall timeline")
        root.update()
        self.assertTrue(app.library.winfo_viewable())
        self.assertTrue(app.inspector.winfo_viewable())
        self.assertGreater(app.timeline_area.winfo_height(), standard)
        app.view_menu.invoke("Editing")
        root.update()
        self.assertEqual(app.timeline_area.winfo_height(), standard)
        self.assertEqual(errors, [])
