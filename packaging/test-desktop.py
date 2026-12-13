"""Run all discovered Windows checks, giving each Tk window its own process.

Tk interpreters and their finalizers belong to the thread that created them.
Without process isolation, a later media worker may collect a window left
over from an unrelated test after that window's event loop has been destroyed.
"""
from pathlib import Path
import os
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"


def cases(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from cases(test)
        else:
            yield test


def main():
    os.chdir(ROOT)
    sys.path[:0] = [str(ROOT), str(TESTS)]
    if len(sys.argv) > 1:
        suite = unittest.defaultTestLoader.loadTestsFromNames(sys.argv[1:])
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        return 0 if result.wasSuccessful() and not result.skipped else 1
    suite = unittest.defaultTestLoader.discover(str(TESTS))
    media, windows = [], []
    for test in cases(suite):
        name = test.id()
        path = TESTS / (name.split(".")[0]+".py")
        if not path.is_file():
            raise RuntimeError("Cannot load desktop check " + name)
        if "tk.Tk(" in path.read_text(encoding="utf-8"):
            windows.append([name])
        else:
            media.append(name)
    if not media or not windows:
        raise RuntimeError("Media and desktop checks must both run")
    failed = []
    for group in [*windows, media]:
        result = subprocess.run([sys.executable, "-X", "faulthandler", __file__, *group], timeout=420)
        if result.returncode:
            failed.append(group[0] if len(group)==1 else "media tests")
    if failed:
        raise RuntimeError("Unsuccessful checks: " + ", ".join(failed))
    print(f"All {len(media)+len(windows)} Windows tests passed without skips.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
