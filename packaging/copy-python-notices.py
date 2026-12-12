"""Include license texts from the runtime Python packages and freezing tool."""
import importlib.metadata
from pathlib import Path
import shutil
import sys

destination = Path(sys.argv[1])
for package in ("tkinterdnd2", "pyinstaller", "Pillow"):
    metadata = importlib.metadata.distribution(package)
    for relative in metadata.files or ():
        name = relative.name.lower()
        if name.startswith(("license", "copying", "copyright")):
            original = Path(metadata.locate_file(relative))
            target = destination / package / str(relative).replace("..", "_parent")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, target)
