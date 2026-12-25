"""Exercise the package smoke test's scoped cleanup, including locked files."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "smoke_cleanup", Path(__file__).resolve().parents[1] / "packaging" / "smoke-cleanup.py")
cleanup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)


class SmokeCleanupTests(unittest.TestCase):
    def test_stop_tree_targets_only_the_launched_process(self):
        with patch.object(cleanup.subprocess, "run") as run:
            cleanup.stop_tree(12345)
            run.assert_called_once_with(
                ["taskkill.exe", "/PID", "12345", "/T", "/F"], check=True, timeout=15)
            with self.assertRaises(ValueError):
                cleanup.stop_tree(0)
            self.assertEqual(run.call_count, 1)

    def test_stop_tree_failure_is_not_hidden(self):
        with patch.object(cleanup.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "taskkill")):
            with self.assertRaises(subprocess.CalledProcessError):
                cleanup.stop_tree(12345)

    def test_cleanup_waits_for_transient_lock_and_checks_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "fixtures"
            root.mkdir()
            (root / "sample.mp4").write_bytes(b"fixture")
            real_remove = cleanup.shutil.rmtree
            attempts = 0
            def transient_lock(path):
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise PermissionError("locked")
                real_remove(path)
            with patch.object(cleanup.shutil, "rmtree", side_effect=transient_lock) as remove:
                cleanup.remove_fixtures(root, interval=0)
                self.assertEqual(remove.call_count, 2)
            self.assertFalse(root.exists())
            cleanup.remove_fixtures(root)

    def test_persistent_lock_fails_instead_of_skipping_cleanup(self):
        with patch.object(cleanup.shutil, "rmtree", side_effect=PermissionError("locked")):
            with self.assertRaises(PermissionError):
                cleanup.remove_fixtures(Path("fixture"), timeout=0)


if __name__ == "__main__":
    unittest.main()
