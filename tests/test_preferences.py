"""Editor settings: storage, invalid input, staged edits and actual controls."""
from pathlib import Path
import json
import tempfile
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from clipfit import appearance, preferences, project
from clipfit.preferences import Preferences, SettingsDialog, load_preferences, save_preferences


class PreferencesTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.theme = Path(folder.name) / "editor" / "theme.txt"
        paths = patch.object(appearance, "preference_path", return_value=self.theme)
        paths.start()
        self.addCleanup(paths.stop)
        self.path = self.theme.with_name("preferences.json")
        self.custom = Preferences(show_thumbnails=False, layout=list(project.LAYOUTS)[2],
                                  fit="fill", limit_mb="24.5", photo_seconds=12)

    def test_default_settings_and_separate_round_trip(self):
        self.assertEqual(load_preferences(), Preferences())
        self.assertFalse(self.theme.parent.exists())
        self.assertTrue(appearance.save_mode("Dark"))
        self.assertTrue(save_preferences(self.custom))
        self.assertEqual(load_preferences(), self.custom)
        self.assertNotIn("theme", json.loads(self.path.read_text()))
        self.assertTrue(save_preferences(Preferences()))
        self.assertEqual(load_preferences(), Preferences())
        self.assertEqual(appearance.read_mode(), "Dark")

    def test_invalid_fields_do_not_erase_valid_choices(self):
        self.path.parent.mkdir()
        for broken in (b"null", b"[]", b"truncated", b"\xfe", b"{", b"[" * 2000):
            self.path.write_bytes(broken)
            self.assertEqual(load_preferences(), Preferences())
            self.assertEqual(self.path.read_bytes(), broken)
        data = dict(show_thumbnails="false", layout=[], fit="fill", limit_mb="25",
                    unknown_option=2, photo_seconds=False)
        self.path.write_text(json.dumps(data))
        self.assertEqual(load_preferences(), Preferences(fit="fill", limit_mb="25"))
        self.assertEqual(json.loads(self.path.read_text()), data)

    def test_reject_invalid_settings(self):
        for field, values in (
            ("layout", (None, "5:5", {})), ("show_thumbnails", (1, "no", None)),
            ("photo_seconds", (True, 0, -1, 31, 5.5)), ("fit", ("crop", [])),
            ("limit_mb", ("-4", "0", "0.0000001", "100001", "nan", "inf", "", "25MB", 5)),
        ):
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    Preferences(**{field: value})
        for value in (".25", "0.000001", "100000"):
            self.assertEqual(Preferences(limit_mb=value).limit_mb, value)
        for duration in (1, 30):
            self.assertEqual(Preferences(photo_seconds=duration).photo_seconds, duration)

    def test_failed_save_preserves_previous_file_and_cleans_temp(self):
        self.assertTrue(save_preferences(self.custom))
        with patch.object(Path, "replace", side_effect=PermissionError):
            self.assertFalse(save_preferences(Preferences()))
        with patch.object(json, "dump", side_effect=OSError):
            self.assertFalse(save_preferences(Preferences()))
        self.assertEqual(load_preferences(), self.custom)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_theme_previews_are_distinct_at_multiple_scales(self):
        for width in (111, 167, 222):
            previews = [preferences._preview(mode, width) for mode in appearance.MODES]
            self.assertEqual(len({image.tobytes() for image in previews}), 3)
            self.assertTrue(all(image.width == width for image in previews))

    def window(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display required: {exc}")
        self.addCleanup(root.destroy)
        root.geometry("1024x734")
        root.update()
        errors = []
        root.report_callback_exception = lambda _, error, tb: errors.append(error)
        self.addCleanup(self.assertEqual, errors, [])
        return root

    def test_apply_and_cancel_through_dialog(self):
        root = self.window()
        callback = Mock()
        dialog = SettingsDialog(root, Preferences(), "System", callback)
        root.update()
        dialog.theme_buttons["Dark"].invoke()
        dialog.tabs["Editing"].invoke()
        root.update()
        self.assertTrue(dialog.pages["Editing"].winfo_ismapped())
        self.assertFalse(dialog.pages["Appearance"].winfo_ismapped())
        dialog.thumbnail_buttons[False].invoke()
        dialog.photo_seconds.set("12")
        dialog.tabs["Export"].invoke()
        dialog.layout.set(self.custom.layout)
        dialog.fit_buttons["fill"].invoke()
        dialog.limit_mb.set("bad")
        dialog.apply_button.invoke()
        root.update()
        self.assertIn("MB", dialog.status["text"])
        self.assertFalse(self.path.exists())
        dialog.limit_mb.set("24.5")
        with patch.object(Path, "replace", side_effect=PermissionError):
            dialog.apply()
        callback.assert_not_called()
        self.assertTrue(dialog.winfo_exists())
        self.assertIn("Could not save", dialog.status["text"])
        dialog.apply_button.invoke()
        callback.assert_called_once_with(self.custom, "Dark")
        self.assertEqual(load_preferences(), self.custom)

        dialog = SettingsDialog(root, self.custom, "Dark", callback)
        dialog.reset()
        self.assertTrue(dialog.show_thumbnails.get())
        self.assertEqual(dialog.theme.get(), "System")
        self.assertEqual(dialog.photo_seconds.get(), "5")
        self.assertEqual(dialog.limit_mb.get(), "10")
        dialog.cancel()
        self.assertEqual(dialog.theme.trace_info(), [])
        self.assertEqual(dialog.show_thumbnails.trace_info(), [])
        self.assertEqual(dialog.fit.trace_info(), [])
        self.assertEqual(load_preferences(), self.custom)
        callback.assert_called_once()

    def test_apply_reset_and_keep_dialog_geometry_stable(self):
        root = self.window()
        save_preferences(self.custom)
        callback = Mock()
        dialog = SettingsDialog(root, self.custom, "Dark", callback)
        root.update()
        size = (dialog.winfo_width(), dialog.winfo_height())
        for name, page in dialog.pages.items():
            dialog.tabs[name].invoke()
            root.update()
            self.assertEqual(size, (dialog.winfo_width(), dialog.winfo_height()))
            self.assertGreaterEqual(page.winfo_height(), page.winfo_reqheight())
            self.assertGreaterEqual(page.winfo_width(), page.winfo_reqwidth())
        dialog.reset()
        dialog.apply_button.invoke()
        self.assertEqual(load_preferences(), Preferences())
        callback.assert_called_once_with(Preferences(), "System")



class EditorPreferenceWiring(unittest.TestCase):
    def test_saving_defaults_does_not_change_the_open_projects_settings(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from clipfit.studio import Studio

        selected = preferences.Preferences(False, "Original size", "fill", "25", 7)
        editor = SimpleNamespace(
            track_has_frames=True, tracks=Mock(), appearance=Mock(mode="System"),
            limit=Mock(), layout=Mock(), fit=Mock(),
            confirm=Mock(return_value=True), clear=Mock(), reframe=Mock(), library=Mock(),
            say=Mock(), dirty=True,
        )
        Studio.apply_settings(editor, selected, "Dark")
        editor.tracks.set_thumbnails_visible.assert_called_once_with(False)
        editor.appearance.set.assert_called_once_with("Dark")
        for control in (editor.limit, editor.layout, editor.fit):
            control.set.assert_not_called()
        Studio.new(editor)
        editor.limit.set.assert_called_once_with("25")
        editor.layout.set.assert_called_once_with("Original size")
        editor.fit.set.assert_called_once_with("fill")
        self.assertFalse(editor.dirty)

    def test_hiding_framing_controls_does_not_discard_crop_preference(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from clipfit.studio import Studio

        editor = SimpleNamespace(aspect="original", fit=Mock(), fit_button=Mock(), fill_button=Mock())
        editor.fit.get.return_value = "fill"
        Studio._show_framing(editor)
        editor.fit.set.assert_not_called()
        editor.fit_button.pack_forget.assert_called_once()
        editor.aspect = "9:16"
        Studio._show_framing(editor)
        editor.fill_button.configure.assert_called_once_with(style="Action.TButton")

if __name__ == "__main__":
    unittest.main()
