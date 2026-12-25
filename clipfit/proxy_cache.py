"""Session-scoped, bounded cache of rendered playback segments, never export media."""
from collections import OrderedDict
from hashlib import sha256
import json
from pathlib import Path
import os
import shutil
import threading
from uuid import uuid4


def _fingerprint(row):
    """Include source identity and edit values; invalidate on ordinary replacement."""
    data = dict(row)
    for name in ("path", "image"):
        if data.get(name):
            path = Path(data[name]).resolve()
            s = path.stat()
            data[name] = (str(path), s.st_dev, s.st_ino, s.st_size,
                          s.st_mtime_ns, s.st_ctime_ns)
    return data


def segment_key(clip, offset, frames, fps, size, fit, audio, overlays, layers):
    end = offset + frames / fps
    active_titles = [_fingerprint(row) for row in overlays
                     if float(row["end"]) > offset and float(row["start"]) < end]
    active_layers = [_fingerprint(row) for row, _ in layers
                     if row["offset"] < end and row["offset"]+row["duration"] > offset]
    # A plain clip can be reused after moving it on the timeline.
    payload = (1, _fingerprint(clip), frames, fps, size, fit, bool(audio),
               offset if active_titles or active_layers else 0., active_titles, active_layers)
    return sha256(json.dumps(payload, sort_keys=True, default=str,
                             separators=(",", ":")).encode()).hexdigest()


def _stage(source, target):
    """Link private immutable render products when possible, copy on other filesystems."""
    try:
        os.link(source,target)
    except OSError:
        shutil.copyfile(source,target)


class ProxyCache:
    """Use only private, disposable session storage. Evict least recently used bytes."""
    def __init__(self, folder, max_bytes=256*1024*1024):
        self.root = Path(folder)
        self.max_bytes = max(0, int(max_bytes))
        self.entries = OrderedDict()
        self.bytes = 0
        self.lock = threading.Lock()
        self.hits = self.misses = 0

    def restore(self, key, target):
        with self.lock:
            entry = self.entries.get(key)
            if entry is not None:
                path, size = entry
                try:
                    if path.stat().st_size != size:
                        raise OSError("incomplete cache entry")
                    _stage(path,target)
                    self.entries.move_to_end(key)
                    self.hits += 1
                    return True
                except OSError:
                    self._discard(key)
                    try:Path(target).unlink(missing_ok=True)
                    except OSError:pass
            self.misses += 1
            return False

    def _discard(self, key):
        path, size = self.entries.pop(key)
        self.bytes -= size
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

    def remember(self, key, source):
        with self.lock:
            pending = None
            try:
                size = Path(source).stat().st_size
                if not 0 < size <= self.max_bytes:
                    return
                if key in self.entries:
                    self._discard(key)
                while self.entries and self.bytes + size > self.max_bytes:
                    self._discard(next(iter(self.entries)))
                self.root.mkdir(parents=True, exist_ok=True)
                path = self.root / (key + ".mkv")
                pending = self.root / (uuid4().hex + ".partial")
                _stage(source,pending)
                os.replace(pending, path)
                self.entries[key] = (path, size)
                self.bytes += size
            except OSError:
                # Cache is optional; never fail playback because storage is full.
                pass
            finally:
                if pending:
                    try:
                        pending.unlink(missing_ok=True)
                    except OSError:
                        pass

    def clear(self):
        with self.lock:
            for key in list(self.entries):
                self._discard(key)
