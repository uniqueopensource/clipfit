"""Preference, Windows app mode and live editor theme checks."""
from pathlib import Path
import sys
import tempfile
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import MagicMock, patch

from clipfit import appearance, preferences
from clipfit.studio import Studio


class AppearanceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)/"settings"/"theme.txt"
        pref = patch.object(appearance, "preference_path", return_value=self.path)
        pref.start()
        self.addCleanup(pref.stop)
        settings = patch.object(preferences, 'preference_path', return_value=self.path.with_name('preferences.json'))
        settings.start()
        self.addCleanup(settings.stop)

    def test_atomic_save_invalid_input_and_fallback(self):
        self.assertEqual(appearance.read_mode(), "System")
        for mode in appearance.MODES:
            self.assertTrue(appearance.save_mode(mode))
            self.assertEqual(appearance.read_mode(), mode)
        with self.assertRaises(ValueError):
            appearance.save_mode("Other")
        with patch.object(Path, "replace", side_effect=PermissionError):
            self.assertFalse(appearance.save_mode("Light"))
        self.assertEqual(appearance.read_mode(), "Dark")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        for contents in (b'Broken', b'\xfe'):
            self.path.write_bytes(contents)
            self.assertEqual(appearance.read_mode(), "System")

    def test_windows_app_preference_and_unavailable_setting(self):
        registry = MagicMock(REG_DWORD=4)
        with patch.dict(sys.modules, {"winreg": registry}), patch.object(sys, "platform", "win32"):
            registry.QueryValueEx.return_value = (0, 4)
            self.assertEqual(appearance.system_theme(), "Dark")
            registry.QueryValueEx.return_value = (1, 4)
            self.assertEqual(appearance.system_theme(), "Light")
            registry.QueryValueEx.side_effect = FileNotFoundError()
            self.assertEqual(appearance.system_theme(), "Light")

    def editor(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display required: {exc}")
        errors = []
        root.report_callback_exception = lambda _t, value, _tb: errors.append(value)
        app = Studio(root)
        def close():
            app.dirty = False
            app.close()
            self.assertEqual(errors, [])
        self.addCleanup(close)
        root.update()
        return app

    def test_settings_and_system_change_recolor_live_widgets(self):
        with patch.object(appearance, "system_theme", return_value="Light") as system:
            app = self.editor()
            preview = app.canvas["bg"]
            original = app.header["bg"]
            app.limit.set("25")
            dialog = app.show_settings()
            dialog.theme_buttons["Dark"].invoke()
            dialog.apply()
            app.root.update()
            self.assertEqual(appearance.read_mode(), "Dark")
            self.assertEqual(app.appearance.effective, "Dark")
            self.assertNotEqual(app.header["bg"], original)
            self.assertEqual(app.header["bg"], app.colors.PAPER)
            self.assertEqual(app.canvas["bg"], preview)
            self.assertEqual(app.tracks.canvas["bg"], app.colors.PAPER)
            self.assertEqual(ttk.Style(app.root).lookup("TEntry", "foreground"), app.colors.INK)
            app.library.show("Audio")
            self.assertEqual(app.library.rail_items["Audio"]["fg"], app.colors.ACCENT)
            dialog = app.show_settings()
            dialog.theme_buttons["Light"].invoke()
            dialog.apply()
            app.root.update()
            self.assertEqual(app.header["bg"], original)
            system.return_value = "Dark"
            app.appearance.refresh()
            self.assertEqual(app.appearance.effective, "Light")
            dialog = app.show_settings()
            dialog.theme_buttons["System"].invoke()
            dialog.apply()
            self.assertEqual(app.appearance.effective, "Dark")
            system.return_value = "Light"
            app.appearance.refresh()
            self.assertEqual(app.appearance.effective, "Light")
            self.assertEqual(app.limit.get(), "25")
            self.assertEqual(app.library.section, "Audio")
            self.assertEqual(appearance.read_mode(), "System")

    def test_saved_theme_and_title_colors(self):
        appearance.save_mode("Dark")
        app = self.editor()
        self.assertEqual(app.appearance.effective, "Dark")
        app.inspector.update_selection("text", 0, dict(start=0., end=1., text="Title",
                                                     color="#ffffff", size=24), 2.)
        body = app.inspector.body
        editor = next(w for w in body.winfo_children() if isinstance(w, tk.Text))
        swatches = [w for frame in body.winfo_children() for w in frame.winfo_children()
                    if getattr(w, "_clipfit_swatch", False)]
        self.assertEqual(len(swatches), 5)
        for mode in ("Light", "Dark"):
            app.appearance.set(mode)
            self.assertEqual(editor["fg"], app.colors.INK)
            self.assertEqual(editor.get("1.0", "end-1c"), "Title")
            self.assertEqual(swatches[0]["bg"], "#ffffff")
            self.assertEqual(swatches[1]["bg"], "#191b32")
            self.assertEqual(app.inspector.data["color"], "#ffffff")


if __name__ == "__main__":
    unittest.main()
