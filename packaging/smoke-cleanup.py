"""Release only the frozen smoke test's own process tree and fixtures."""
import argparse
from pathlib import Path
import shutil
import subprocess
import time


def stop_tree(pid):
    if type(pid) is not int or pid <= 0:
        raise ValueError("Expected the smoke test's process ID.")
    subprocess.run(["taskkill.exe", "/PID", str(pid), "/T", "/F"],
                   check=True, timeout=15)


def remove_fixtures(root, *, timeout=10, interval=.2):
    """Windows can briefly hold a file after a process terminates."""
    root = Path(root)
    deadline = time.monotonic() + timeout
    while True:
        try:
            shutil.rmtree(root)
            return
        except FileNotFoundError:
            if not root.exists():
                return
            raise
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(interval)


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    stop = commands.add_parser("stop-tree")
    stop.add_argument("pid", type=int)
    remove = commands.add_parser("remove-fixtures")
    remove.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.command == "stop-tree":
        stop_tree(args.pid)
    else:
        remove_fixtures(args.path)


if __name__ == "__main__":
    main()
