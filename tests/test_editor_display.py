"""Check native text/graphics, palette readability and compact editor controls."""
import ctypes
import sys
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PIL import ImageColor

from clipfit import appearance, studio


def luminance(rgb):
    channels = [n / 255 for n in ImageColor.getrgb(rgb)]
    linear = [c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4 for c in channels]
    return sum(w * c for w, c in zip((.2126, .7152, .0722), linear))


class DisplayTests(unittest.TestCase):
    def test_windows_requests_system_dpi_before_root_creation(self):
        user = MagicMock()
        session = MagicMock()
        dlls = SimpleNamespace(user32=user)
        with patch.object(sys, "platform", "win32"), patch.object(ctypes, "windll", dlls, create=True), \
                patch.dict(sys.modules, {"tkinterdnd2": None}), patch.object(studio, "Studio") as editor:
            def create_root():
                user.SetProcessDPIAware.assert_called_once_with()
                return session
            with patch.object(studio.tk, "Tk", side_effect=create_root):
                studio.main()
            editor.assert_called_once_with(session)
            session.mainloop.assert_called_once_with()

    def test_initial_window_reserves_space_at_each_scale(self):
        for dpi, monitor in ((96, (1024, 768)), (120, (1366, 768)), (144, (1920, 1080)),
                             (192, (3840, 2160))):
            with self.subTest(dpi=dpi):
                root = SimpleNamespace(winfo_fpixels=lambda unit: dpi)
                scale = appearance.display_scale(root)
                self.assertEqual(scale, dpi / 96)
                minimum, initial = studio.window_sizes(*monitor, scale)
                self.assertLessEqual(minimum[0], initial[0])
                self.assertLessEqual(minimum[1], initial[1])
                self.assertLessEqual(initial[0], monitor[0] - round(36 * scale))
                self.assertLessEqual(initial[1], monitor[1] - round(94 * scale))
                self.assertGreaterEqual(minimum[0] - round(588 * scale), 300 * scale)
                self.assertGreaterEqual(minimum[1], 500 * scale)

    def test_text_contrast_and_reversible_colors(self):
        for mode in ("Light", "Dark"):
            colors = appearance._palette(mode)
            self.assertEqual(len(set(colors.values())), len(colors))
            for foreground, background in (
                    ("INK", "PAPER"), ("MUTED", "SOFT"), ("MUTED", "PAPER"),
                    ("MUTED", "BG"), ("MUTED", "LANE"), ("ACCENT", "LAVENDER"),
                    ("TICK", "LANE"), ("white", "ACTION"), ("white", "HOVER")):
                with self.subTest(mode=mode, text=foreground, surface=background):
                    a, b = sorted(luminance(colors.get(c, c)) for c in (foreground, background))
                    self.assertGreaterEqual((b + .05) / (a + .05), 4.5)

    def test_button_styles_preserve_the_toolkit_label_and_focus(self):
        layout = [("Button.border", {"children": [("Button.focus", {
            "children": [("Button.label", {})]
        })]})]
        handle = MagicMock()
        handle.layout.side_effect = lambda *args: layout if len(args) == 1 else None
        root = MagicMock()
        with patch.object(appearance.ttk, "Style", return_value=handle):
            appearance._styles(root, SimpleNamespace(**appearance._palette("Dark")))
        for style in ("Action", "White", "Tool", "Primary"):
            handle.layout.assert_any_call(style + ".TButton", layout)
        handle.element_create.assert_not_called()

    def test_rail_and_toolbar_remain_accessible_after_resize(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"A Tk display is required: {exc}")
        errors = []
        root.report_callback_exception = lambda _, value, _tb: errors.append(value)
        app = studio.Studio(root)
        self.addCleanup(app.close)
        root.update()
        for logical in (934, 1120, 934, 1120):
            width = round(logical * app.scale)
            root.geometry(f"{width}x{round(610 * app.scale)}")
            root.update()
            self.assertFalse(errors)
            self.assertGreater(app.canvas.winfo_width(), 180)
            for widget in (app.export, app.preview_btn, app.settings_button, app.shape,
                           app.playbtn, app.bigbutton, app.more_btn, *app.library.rail_items.values()):
                self.assertTrue(widget.winfo_viewable(), widget)
                self.assertGreater(widget.winfo_width(), 8)
            for control, _ in app.extra_tools:
                if app.compact_tools:
                    self.assertIsNotNone(app.more.index(control["text"]))
                    self.assertFalse(control.winfo_ismapped())
                else:
                    self.assertTrue(control.winfo_ismapped())
            entries = [app.more.entrycget(i, "label") for i in range(app.more.index("end") + 1)
                       if app.more.type(i) != "separator"]
            expected = ["Snap layer and audio to edit points", "Insert videos here…",
                        "Lock or unlock selected track", "Mute or restore sound",
                        "Edit selected music…", "Audio mixer…", "Record voice-over…",
                        "Layer motion keyframes…", "Add or rename timeline marker…",
                        "Remove marker near playhead", "Previous edit point", "Next edit point",
                        "Trim main clip start to playhead", "Trim main clip end to playhead",
                        "Detach audio…", "Reset selected clip", "Save frame…"]
            if app.compact_tools:
                expected = [str(control["text"]) for control, _ in app.extra_tools] + expected
            self.assertEqual(entries, expected)
            self.assertEqual(app.more.index("end"), len(expected) - 1 + (2 if app.compact_tools else 1))
            self.assertFalse(root.overrideredirect())
