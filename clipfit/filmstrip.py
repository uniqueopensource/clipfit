"""Visible, time-based timeline thumbnails. Decoding never runs on Tk's thread."""
from collections import OrderedDict
from io import BytesIO
from math import floor
import queue
import threading

from PIL import Image, ImageOps, ImageTk

from . import engine


WIDTH, HEIGHT, GAP = 104, 58, 2


def tile_size(scale):
    scale = max(1., min(float(scale), 2.5))
    return round(WIDTH * scale), round(HEIGHT * scale)


def visible_tiles(left, right, first_visible, last_visible, start, end, *, width=WIDTH, gap=GAP):
    """Yield (tile origin, drawn left, drawn width, source timestamp).

    Positions are anchored to the full block, not the viewport. The source
    interval supplied by Tracks already accounts for trimming and speed.
    """
    span = right - left
    if span <= 0 or end <= start or last_visible <= first_visible:
        return
    origin = round(left) + 2
    stride = width + gap
    index = max(0, (first_visible - origin) // stride)
    while True:
        x = origin + index * stride
        if x >= last_visible:
            break
        x0 = max(x, first_visible)
        count = min(x + width, last_visible) - x0
        if count > 0:
            # Clip the sample footprint to the original block (not the screen).
            center = min(right, x + min(width, max(0, right - x)) / 2)
            pos = min(1, max(0, (center - left) / span))
            tick = max(.001, min(.1, (end - start) * stride / span / 8))
            at = start + floor((end - start) * pos / tick) * tick
            yield x, x0, count, max(start, min(end - min(.001, (end - start)/2), round(at, 3)))
        index += 1


def decode_tile(path, at, size=(WIDTH, HEIGHT)):
    # Decode at the correct density rather than enlarging a low-resolution tile.
    frame = engine.thumbnail(path, at=at, width=max(size)*2)
    with Image.open(BytesIO(frame)) as image:
        return ImageOps.fit(image.convert("RGB"), size, Image.Resampling.LANCZOS)


class Filmstrip:
    """One decoder, latest viewport only, and a bounded LRU of Tk images."""

    def __init__(self, tracks, size=(WIDTH, HEIGHT)):
        self.tracks = tracks
        self.size = size
        self.capacity = max(32, min(160, 8_000_000 // (size[0] * size[1] * 4)))
        self.visible = {}
        self.cache = OrderedDict()
        self.result = queue.SimpleQueue()
        self.running = None
        self.worker = None
        self.timer = None
        self.repaint = False
        self.closed = False

    def frame(self, key):
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        self.visible[key] = None
        return None

    def start(self):
        if self.closed or self.timer or self.running or self.tracks.drag:
            return
        key = next((key for key in self.visible if key not in self.cache), None)
        if key is None:
            return
        self.timer = self.tracks.after(75, self._start_latest)

    def _start_latest(self):
        self.timer = None
        if self.closed or self.tracks.drag or self.running:
            return
        key = next((key for key in self.visible if key not in self.cache), None)
        if key is None:
            return
        self.running = key
        result = self.result

        def worker():
            frame = None
            try:
                frame = decode_tile(key[0], key[1], self.size)
            except (engine.ClipFitError, OSError, ValueError, Image.DecompressionBombError):
                pass
            finally:
                result.put((key, frame))

        self.worker = threading.Thread(target=worker, daemon=True)
        self.worker.start()
        self.timer = self.tracks.after(35, self._poll)

    def _poll(self):
        self.timer = None
        if self.closed:
            return
        try:
            key, decoded = self.result.get_nowait()
        except queue.Empty:
            self.timer = self.tracks.after(35, self._poll)
            return
        self.running = None
        self.cache[key] = (ImageTk.PhotoImage(decoded, master=self.tracks)
                           if decoded is not None else None)
        while len(self.cache) > max(self.capacity, len(self.tracks._film_on_canvas) + 16):
            # Do not evict an image while the current canvas uses it.
            keep = self.tracks._film_on_canvas
            oldest = next((item for item in self.cache if item not in keep), None)
            if oldest is None:
                break
            del self.cache[oldest]
        if key in self.visible and decoded is not None:
            if self.tracks.drag:
                self.repaint = True
            else:
                self.tracks.redraw()
                return
        self.start()

    def finish_drag(self):
        if self.repaint:
            self.repaint = False
            self.tracks.redraw()
        else:
            self.start()

    def close(self):
        self.closed = True
        if self.timer:
            self.tracks.after_cancel(self.timer)
            self.timer = None
        # A decoder can still hold a source handle on Windows. The worker
        # never calls Tk; drain it before the source or window is removed.
        if self.worker is not None:
            self.worker.join()
            self.worker = None
        self.running = None
