"""Interactive, horizontally zoomable video, title and music tracks."""
import array
from bisect import bisect_right
from collections import OrderedDict
from dataclasses import dataclass
import math
from pathlib import Path
import queue
import sys
import threading
import tkinter as tk
from tkinter import font, ttk

from . import engine
from .appearance import colors, display_scale
from .filmstrip import WIDTH, Filmstrip, tile_size, visible_tiles
from .sequence import FPS
from .timeline import stamp


def _waveform(path, start, length):
    """Sample the rectified signal, keeping the display independent of pitch."""
    raw = engine._read_tool("ffmpeg", [
        "-nostdin", *engine._MUSIC_INPUT, "-ss", str(start), "-i", str(Path(path).resolve()),
        "-t", str(length), "-map", "0:a:0", "-vn", "-af",
        "aformat=channel_layouts=mono,aeval=abs(val(0))", "-ar", "100", "-ac", "1",
        "-f", "s16le", "pipe:1",
    ], 30)
    data = array.array("h", raw)
    if sys.byteorder != "little":
        data.byteswap()
    # Keep memory bounded even for a long soundtrack.
    block = max(1, math.ceil(len(data) / 4096))
    peaks = [max(0, max(data[i:i+block])) for i in range(0, len(data), block)]
    scale = max(1, max(peaks, default=0))
    return tuple(math.sqrt(v / scale) for v in peaks)


def snap_offset(value, length, points, pixels_per_second, threshold=8):
    """Snap either clip edge to a visible edit point within a pixel tolerance."""
    if pixels_per_second <= 0:
        return value
    candidates = (p-edge for p in points for edge in (0.,length))
    nearest = min(candidates, key=lambda option: abs(option-value), default=value)
    return nearest if abs(nearest-value)*pixels_per_second <= threshold else value


@dataclass
class _Block:
    kind: str
    index: int
    left: float
    right: float
    top: int
    bottom: int
    start: float
    end: float
    maximum: float
    speed: float = 1.0

    @property
    def key(self):
        return self.kind, self.index


class Tracks(tk.Frame):
    """Gestures report edits to the project owner, never mutating source media."""

    left = 102
    right = 17
    ruler = 29

    def __init__(self, parent, on_select, on_seek, on_trim, on_move, on_music_move=None, on_offset=None):
        self.colors = colors(parent)
        super().__init__(parent, bg=self.colors.PAPER)
        self.on_select, self.on_seek = on_select, on_seek
        self.on_trim, self.on_move = on_trim, on_move
        self.on_music_move = on_music_move
        self.on_offset = on_offset
        self.scroll = ttk.Scrollbar(self, orient="vertical", command=self._vertical)
        self._first = 0
        self._visible = 2
        self._bring_into_view = False
        self.layers, self.songs = [], []
        self._starts = [0.]
        self._caption_rows = {}
        self.markers = []
        self.canvas = tk.Canvas(self, bg=self.colors.PAPER, width=380, height=182, takefocus=1,
                                highlightthickness=0, borderwidth=0)
        self.canvas.pack(fill="both", expand=True)
        self.labels = font.Font(self, family="Segoe UI", size=9, weight="bold")
        self.tiny = font.Font(self, family="Segoe UI", size=9)
        self.left = max(106, self.labels.measure("Music 99") + 52)
        self.ruler = max(31, self.tiny.metrics("linespace") + 15)
        self.ruler_base=self.ruler
        self.tick_spacing = max(96, self.tiny.measure("00:00:00.0") + 25)
        self.clips, self.overlays = [], []
        self.music, self.photos, self._tiles = {}, {}, {}
        self.selected = None
        self.head = self.duration = self.offset = 0.
        self.factor = 1.
        self.enabled = True
        self.blocks = []
        self.drag = None
        self._scrub_timer = None
        self._scrub_time = None
        self._film_on_canvas = set()
        self.scale = display_scale(self)
        self.tile_size = tile_size(self.scale)
        self.tile_gap = max(2, round(2 * self.scale))
        self.filmstrip = Filmstrip(self, self.tile_size)
        self.thumbnails_visible = True
        self.snap_enabled = False
        # Fetch waveforms only when their tracks are on screen. A single
        # worker and bounded cache avoid bursts of processes while scrolling.
        self._wave_running = None
        self._wave_worker = None
        self._pending_wave_redraw = False
        self._visible_waves = {}
        self._cache = OrderedDict()
        self._wave_queue = queue.SimpleQueue()
        self._audio_length = {}
        self._poll_id = None
        events = {
            "<ButtonPress-1>": self._press, "<ButtonRelease-1>": self._release,
            "<B1-Motion>": self._drag, "<Motion>": self._cursor,
            "<Leave>": lambda _: self.canvas.delete("hover"),
            "<MouseWheel>": self._wheel, "<Button-4>": self._wheel, "<Button-5>": self._wheel,
            "<KeyPress>": self._key, "<Configure>": lambda _: self.redraw(),
        }
        for event, action in events.items():
            self.canvas.bind(event, action)

    def refresh_theme(self):
        self.redraw()

    def set_markers(self, markers):
        self.markers=list(markers)
        self.ruler=self.ruler_base+(16 if self.markers else 0)
        self.redraw()

    def set_thumbnails_visible(self, enabled):
        if self.thumbnails_visible != bool(enabled):
            self.thumbnails_visible = bool(enabled)
            self.redraw()

    def destroy(self):
        self.filmstrip.close()
        self._cancel_scrub()
        if self._poll_id:
            self.after_cancel(self._poll_id)
            self._poll_id = None
        if self._wave_worker is not None:
            self._wave_worker.join()
            self._wave_worker = None
        self._wave_running = None
        super().destroy()

    def update_project(self, clips, overlays, music, selected, photos, layers=None, songs=None, markers=None):
        if selected != self.selected:
            self._bring_into_view = True
        self.clips, self.overlays = clips, overlays
        self.layers, self.songs = layers or [], songs or []
        self.music, self.selected, self.photos = music or {}, selected, photos or {}
        self.markers = list(markers or ())
        self.ruler=self.ruler_base+(16 if self.markers else 0)
        starts = [0.]
        for c in clips:
            starts.append(starts[-1] + (c["end"] - c["start"]) / c.get("speed", 1.))
        self._starts, self.duration = starts, starts[-1]
        self.head = min(self.head, self.duration)
        if not self.duration:
            self.factor, self.offset = 1., 0.
        # Preserve the two familiar caption lanes for overlapping titles.
        rows, stops = {}, [-1., -1.]
        for i in sorted(range(len(overlays)), key=lambda j: overlays[j]["start"]):
            row = 0 if stops[0] <= overlays[i]["start"] else 1
            rows[i] = row
            stops[row] = overlays[i]["end"]
        self._caption_rows = rows
        self.redraw()

    @property
    def _count(self):
        # The main sequence remains pinned. Below it, separate image layers,
        # captions and audio clips scroll in their own viewport.
        return len(self.layers) + 2 + len(self.songs)

    def _vertical(self, command, fraction, units=None):
        if not self.enabled:
            return
        if command == "moveto":
            self._first = round(float(fraction) * self._count)
        else:
            self._first += int(fraction) * (self._visible if units == "pages" else 1)
        self.redraw()

    def _layout_rows(self, available):
        self._visible = min(self._count, max(1,
            (available - round(35 * self.scale)) // round(31 * self.scale)))
        limit = self._count-self._visible
        if limit and not self.scroll.winfo_manager():
            self.scroll.pack(side="right", fill="y", before=self.canvas, pady=(self.ruler, 14))
        elif not limit and self.scroll.winfo_manager():
            self.scroll.pack_forget()
        if self._bring_into_view and self.selected:
            kind, i = self.selected
            index = {"layer": i, "text": len(self.layers), "music": len(self.layers)+1,
                     "song": len(self.layers)+2+i}.get(kind)
            if index is not None:
                self._first = min(index, max(self._first, index-self._visible+1))
            self._bring_into_view = False
        self._first = min(limit, max(0, self._first))
        self.scroll.set(self._first / self._count, (self._first+self._visible) / self._count)

    def _start_wave(self):
        if self._wave_running:
            return
        key = next((k for k in self._visible_waves.values() if k not in self._cache), None)
        if key is None:
            return
        self._wave_running = key
        results = self._wave_queue

        def worker():
            try:
                peaks = _waveform(*key)
            except (OSError, ValueError, engine.ClipFitError):
                peaks = ()
            results.put((key, peaks))
        self._wave_worker = threading.Thread(target=worker, daemon=True)
        self._wave_worker.start()
        self._poll_id = self.after(70, self._poll)

    def _poll(self):
        try:
            key, peaks = self._wave_queue.get_nowait()
        except queue.Empty:
            self._poll_id = self.after(70, self._poll)
            return
        self._poll_id = self._wave_running = None
        self._cache[key] = peaks
        while len(self._cache) > max(32, len(self._visible_waves)):
            self._cache.popitem(last=False)
        if key in self._visible_waves.values():
            if not self.drag:
                self.redraw()
                return
            self._pending_wave_redraw = True
        self._start_wave()

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)
        if not enabled:
            self.drag = None
            self._cancel_scrub()
            self.canvas.delete("ghost")
            self.canvas.configure(cursor="")

    @property
    def _width(self):
        return max(1, self.canvas.winfo_width() - self.left - self.right)

    @property
    def _span(self):
        return (self.duration or 30.) / self.factor

    @property
    def _scale(self):
        return self._width / self._span

    def xpos(self, t):
        return self.left + (t - self.offset) * self._scale

    def _time(self, x):
        return max(0., min(self.duration, self.offset + (x-self.left)/self._scale))

    def _pan(self, offset):
        self.offset = max(0., min(self.duration-self._span, offset))
        self.redraw()

    def zoom(self, factor):
        if not self.duration or not self.enabled:
            return
        # Anchor at the playhead where possible, or the middle of the scrolled view.
        fraction = (self.head - self.offset) / self._span
        if not 0 <= fraction <= 1:
            fraction = .5
        fixed = self.offset + fraction * self._span
        self.factor = max(1., min(256., self.factor * factor)) if factor else 1.
        self._pan(fixed - fraction * self._span)

    def seek(self, t):
        self.head = max(0., min(float(t), self.duration))
        if self.head < self.offset or self.head > self.offset + self._span + 1e-7:
            self._pan(self.head - self._span / 2)
        else:
            self._draw_head()

    def _scrub(self, t, *, coalesce=False):
        self.seek(t)
        if not coalesce:
            self._cancel_scrub()
            self.on_seek(self.head)
            return
        self._scrub_time = self.head
        if self._scrub_timer is None:
            self._scrub_timer = self.after(24, self._deliver_scrub)

    def _deliver_scrub(self):
        self._scrub_timer = None
        target, self._scrub_time = self._scrub_time, None
        if target is not None and self.enabled:
            self.on_seek(target)

    def _cancel_scrub(self):
        if self._scrub_timer is not None:
            self.after_cancel(self._scrub_timer)
            self._scrub_timer = None
        self._scrub_time = None

    def _draw_head(self):
        c = self.canvas
        x = round(self.xpos(self.head))
        if not self.duration or not self.left <= x <= self.left+self._width:
            c.delete("head")
            return
        y = c.winfo_height()-13
        if c.find_withtag("head-shadow"):
            c.coords("head-shadow", x,11,x,y)
            c.coords("head-line", x,11,x,y)
            c.coords("head-cap", x-6,1,x+6,1,x+6,10,x,17,x-6,10)
            c.tag_raise("head")
        else:
            c.create_line(x, 11, x, y, fill=self.colors.PAPER, width=3, tags=("head","head-shadow"))
            c.create_line(x, 11, x, y, fill=self.colors.INK, width=1.5, tags=("head","head-line"))
            c.create_polygon(x-6, 1, x+6, 1, x+6, 10, x, 17, x-6, 10,
                             fill=self.colors.INK, outline=self.colors.PAPER, tags=("head","head-cap"))

    def _ruler(self):
        c = self.canvas
        spacing = self._span / max(2, self._width // self.tick_spacing)
        power = 10 ** math.floor(math.log10(spacing))
        major = next(n * power for n in (1, 2, 5, 10) if n*power >= spacing)
        minor = major / 5
        for i in range(math.ceil(self.offset/minor), int((self.offset+self._span)/minor)+1):
            x = round(self.xpos(i*minor))
            c.create_line(x, self.ruler - (11 if i % 5 == 0 else 6), x, self.ruler-2,
                          fill=self.colors.TICK if i % 5 == 0 else self.colors.BORDER)
            if i % 5 == 0 and x+12+self.tiny.measure(stamp(i*minor)) < self.left+self._width:
                c.create_text(x+8, (self.ruler-11)//2, text=stamp(i*minor), anchor="w", font=self.tiny, fill=self.colors.MUTED)
        # Keep marker labels out of the media lanes; draw only visible markers.
        last_label=-1e9
        for row in self.markers:
            t=row["time"]
            if not self.offset <= t <= min(self.duration,self.offset+self._span):
                continue
            x=round(self.xpos(t))
            y=8
            c.create_polygon(x-4,y,x,y-5,x+4,y,x,y+5, fill=self.colors.TEAL,
                             outline=self.colors.PAPER,tags="timeline-marker")
            # A minimum gap keeps dense marker groups readable.
            label=row["label"]
            tw=self.tiny.measure(label)
            if x>=last_label+6 and x+tw+8<self.left+self._width:
                c.create_text(x+6,y-4,text=label,font=self.tiny,fill=self.colors.TEAL,
                              anchor="w",tags="timeline-marker")
                last_label=x+tw+6
        if self.factor > 1:
            y = c.winfo_height()-8
            l, r = self._thumb()
            c.create_line(self.left, y, self.left+self._width, y, fill=self.colors.LANE, width=6, capstyle="round")
            c.create_line(l, y, r, y, fill=self.colors.TICK, width=6, capstyle="round")

    def _thumb(self):
        size = max(34., self._width/self.factor)
        pos = (self.offset / (self.duration-self._span)) if self.factor > 1 else 0.
        left = self.left + pos * (self._width - size)
        return left, left+size

    def _lane(self, y, h, kind, name, empty=None):
        c = self.canvas
        cy = y + h//2
        color = {"video": self.colors.ACCENT, "text": self.colors.TEAL, "music": self.colors.PINK}[kind]
        if kind == "video":
            c.create_rectangle(16, cy-5, 26, cy+5, outline=color, width=1.5)
            c.create_polygon(28, cy-3, 33, cy-6, 33, cy+6, 28, cy+3, fill=color)
        elif kind == "text":
            c.create_line(18, cy-3, 18, cy-6, 30, cy-6, 30, cy-3, fill=color, width=2)
            c.create_line(24, cy-6, 24, cy+6, fill=color, width=2)
            c.create_line(21, cy+6, 27, cy+6, fill=color, width=2)
        else:
            c.create_line(21, cy+4, 21, cy-5, 31, cy-7, 31, cy+2, fill=color, width=2)
            for x, oy in ((18, 5), (28, 3)):
                c.create_oval(x-3, cy+oy-2, x+3, cy+oy+2, fill=color, width=0)
        c.create_text(41, cy, text=name, font=self.labels, fill=self.colors.INK, anchor="w")
        c.create_rectangle(self.left, y, self.left+self._width, y+h, fill=self.colors.LANE, width=0)
        if empty:
            c.create_text(self.left+14, cy, text=empty, anchor="w", fill=self.colors.MUTED, font=self.tiny)

    def _caption(self, x, y, limit, text, fg="white"):
        if limit < 19:
            return
        txt = " ".join(str(text).split())[:180]
        if self.labels.measure(txt) > limit:
            lo, hi = 0, len(txt)
            while lo < hi:
                mid = (lo+hi+1)//2
                if self.labels.measure(txt[:mid]+"…") <= limit:
                    lo = mid
                else:
                    hi = mid-1
            txt = txt[:lo]+"…"
        self.canvas.create_text(x, y, text=txt, anchor="w", font=self.labels, fill=fg)

    def _film(self, block, a, b):
        c = self.canvas
        clip = (self.layers if block.kind == "layer" else self.clips)[block.index]
        path = clip["path"]
        poster = self.photos.get(path)
        top, bottom = block.top + 2, block.bottom - 2
        height = bottom - top
        if height < 1:
            return
        if not self.thumbnails_visible:
            self._caption(a+10, (top+bottom)//2, b-a-20, Path(path).name, self.colors.INK)
            return
        for x, x0, count, at in visible_tiles(
                block.left, block.right, a + 1, b - 1, block.start, block.end,
                width=self.tile_size[0], gap=self.tile_gap):
            if clip.get("photo") and self.tile_size[0] == WIDTH:
                source = poster
            else:
                # Reuse one crisp tile for a photo; videos use the actual time.
                key = path, 0. if clip.get("photo") else at, str(poster)
                source = self.filmstrip.frame(key)
                if source is not None:
                    self._film_on_canvas.add(key)
            if source is None:
                # Leave a placeholder rather than showing the wrong moment.
                continue
            h = min(source.height(), height)
            count = min(count, source.width() - (x0 - x))
            if h < 1 or count < 1:
                continue
            fragment = str(source), x0 - x, count, h
            if fragment not in self._tiles:
                tile = tk.PhotoImage(master=self, width=count, height=h)
                sy = (source.height() - h) // 2
                tile.tk.call(str(tile), "copy", str(source), "-from", x0 - x, sy,
                             x0 - x + count, sy + h, "-to", 0, 0)
                self._tiles[fragment] = tile
            c.create_image(x0, top + (height - h) // 2, image=self._tiles[fragment], anchor="nw")
        if b-a > 112:
            name = Path(path).name
            width = min(b-a-17, self.labels.measure(name)+16, 185)
            c.create_rectangle(a+7, bottom-21, a+7+width, bottom, fill="#29294a", width=0)
            self._caption(a+12, bottom-11, width-10, name)

    def _signal(self, block, a, b):
        c = self.canvas
        key = self._visible_waves[block.key]
        peaks = self._cache.get(key, ())
        n = len(peaks)
        height = block.bottom - block.top
        if n:
            # Batch the entire waveform into one canvas operation, even when a
            # full-width clip spans thousands of pixels.
            points = []
            ny = block.bottom-2
            span = key[2]*self._scale
            for x in range(a+3, b-2, 4):
                # Moving the music later clips the tail without stretching the
                # same waveform to fit the smaller visible portion.
                i = min(n-1, max(0, int(n*(x-block.left)/span)))
                points.extend((x, ny, x, ny-1-peaks[i]*(height-5), x, ny))
            if points:
                c.create_line(*points, fill="#9586e6", width=2, joinstyle="round")
        self._caption(a+11, (block.top+block.bottom)//2, b-a-21, Path(key[0]).name)

    def _block(self, block):
        self.blocks.append(block)
        a = max(self.left, round(block.left))
        b = min(self.left+self._width, round(block.right))
        small = self._small_music_handle(block)
        if small:
            # A tiny audible tail at the far right must still be grabbable.
            a, b = small
        if b <= a:
            return
        c = self.canvas
        t, d = block.top, block.bottom
        color = {"video": self.colors.FILM, "layer": self.colors.FILM, "music": "#743463", "song": "#743463",
                 "text": "#00687c" if block.index % 2 == 0 else "#8d355f"}[block.kind]
        c.create_rectangle(a, t, b-1, d, fill=color, width=0)
        if block.kind in ("video", "layer"):
            self._film(block, a, b)
        elif block.kind in ("music", "song"):
            self._signal(block, a, b)
        else:
            self._caption(a+11, (t+d)//2, b-a-22, self.overlays[block.index]["text"])
        if block.kind in ("video", "layer") and b-a > 79 and d-t >= 36:
            clip = (self.layers if block.kind == "layer" else self.clips)[block.index]
            edits = []
            if clip.get("speed", 1.) != 1:
                edits.append(f"{clip['speed']:g}×")
            if clip.get("effect", "None") not in ("None", None):
                edits.append(clip["effect"])
            if clip.get("transition", "Cut") != "Cut":
                edits.append(clip["transition"])
            elif clip.get("fade"):
                edits.append("Fade")
            if clip.get("volume") == 0:
                edits.append("Muted")
            if clip.get("motion"):
                edits.append("Motion")
            if edits:
                text = "  ·  ".join(edits)
                width = min(b-a-17, self.labels.measure(text)+15)
                c.create_rectangle(b-7-width, t+2, b-7, t+20, fill=self.colors.ACTION, width=0)
                self._caption(b-2-width, t+11, width-9, text)
        if block.kind=="layer":
            clip=self.layers[block.index]
            for point in clip.get("motion",[]):
                if not block.start<=point["time"]<=block.end:continue
                x=round(block.left+(point["time"]-block.start)/block.speed*self._scale)
                y=d-7
                if a+3<=x<=b-3:
                    c.create_polygon(x-4,y,x,y-4,x+4,y,x,y+4,
                                     fill=self.colors.TEAL,outline=self.colors.PAPER,tags="motion-keyframe")
        if block.key == self.selected:
            c.create_rectangle(a, t, b-1, d-1, outline=self.colors.ACCENT, width=2)
            for x, edge in ((a+3, block.left), (b-4, block.right)):
                if self.left-0.1 <= edge <= self.left+self._width+0.1 and b-a >= 16:
                    c.create_rectangle(x-3, t, x+4, d-1, fill=self.colors.ACCENT, width=0)
                    c.create_line(x, (t+d)//2-5, x, (t+d)//2+5, fill=self.colors.PAPER, width=2)

    def redraw(self):
        c = self.canvas
        self._pending_wave_redraw = False
        c.delete("all")
        self.blocks.clear()
        self._film_on_canvas.clear()
        self.filmstrip.visible.clear()
        self.offset = max(0., min(self.duration-self._span, self.offset))
        if c.winfo_width() < self.left+self.right or c.winfo_height() < 85:
            return
        # Limit the number of cached image fragments after resizing or scrolling.
        if len(self._tiles) > 240:
            self._tiles.clear()
        self._ruler()
        c.create_text(16, self.ruler//2, text="Timeline", font=self.labels,
                      fill=self.colors.INK, anchor="w")
        gap = round(4 * self.scale)
        available = c.winfo_height()-self.ruler-15
        self._layout_rows(available)
        height = available-gap*self._visible
        vid_h = (round(height*.42) if self._visible == 2 else
                 min(round(60 * self.scale), round(height*1.38/(self._visible+1.38))))
        vt = self.ruler
        self._lane(vt, vid_h, "video", "Video", None if self.clips else "Import a video to start editing")
        first = max(0, bisect_right(self._starts, self.offset)-1)
        for i in range(first, len(self.clips)):
            if self._starts[i] >= self.offset + self._span:
                break
            clip = self.clips[i]
            self._block(_Block("video", i, self.xpos(self._starts[i]), self.xpos(self._starts[i+1]),
                               vt, vt+vid_h, clip["start"], clip["end"], clip["duration"],
                               clip.get("speed", 1.)))
        self._visible_waves.clear()
        top = vt+vid_h+gap
        space = height-vid_h
        for index in range(self._first, self._first+self._visible):
            row = index-self._first
            end = round((row+1)*space/self._visible)
            h = end-round(row*space/self._visible)
            if self._count == 2 and self._visible == 2:
                h = round(height*.26) if row else space-round(height*.26)
            track = index-len(self.layers)
            if track < 0:
                self._video_layer(index, top, h)
            elif track == 0:
                self._captions(top, h)
            elif track == 1:
                self._audio("music", 0, self.music, top, h)
            else:
                self._audio("song", track-2, self.songs[track-2], top, h)
            top += h+gap
        self._start_wave()
        self._draw_head()
        self.filmstrip.start()

    def _captions(self, top, height):
        self._lane(top, height, "text", "Text", None if self.overlays else "Add a title or captions")
        rows = self._caption_rows
        two = any(rows.values()) and height >= 33
        for i in sorted(rows, key=lambda j: self.selected == ("text", j)):
            item = self.overlays[i]
            if item["end"] <= self.offset or item["start"] >= self.offset+self._span:
                continue
            y = top + (height//2+1 if two and rows[i] else 0)
            end = top+height if not two or rows[i] else top+height//2-1
            self._block(_Block("text", i, self.xpos(item["start"]), self.xpos(item["end"]),
                               y, end, item["start"], item["end"], self.duration))

    def _video_layer(self, i, top, height):
        data = self.layers[i]
        self._lane(top, height, "video", f"Video {i+2}")
        speed = data.get("speed", 1.)
        start = data.get("offset", 0.)
        if start >= self.duration:
            return
        stop = min(data["end"], data["start"]+(self.duration-start)*speed)
        self._block(_Block("layer", i, self.xpos(start), self.xpos(start+(stop-data["start"])/speed),
                           top, top+height, data["start"], stop,
                           min(data["duration"], data["start"]+(self.duration-start)*speed), speed))

    def _audio(self, kind, index, item, top, height):
        self._lane(top, height, "music", "Music" if kind == "music" else f"Music {index+2}",
                   None if item.get("music") else "Add a soundtrack or keep the video’s audio")
        offset = item.get("music_offset", 0.)
        if not item.get("music") or offset >= self.duration:
            return
        start = item.get("music_start", 0.)
        end = item.get("music_end") or start+self.duration
        length = min(self.duration, end-start)
        if length <= 0:
            return
        key = (item["music"], start, length)
        self._audio_length[key[0]] = max(end, self._audio_length.get(key[0], 0.))
        visible = min(length, self.duration-offset)
        self._visible_waves[(kind, index)] = key
        if key in self._cache:
            self._cache.move_to_end(key)
        self._block(_Block(kind, index, self.xpos(offset), self.xpos(offset+visible),
                           top, top+height, start, start+visible,
                           min(self._audio_length[key[0]], start+self.duration-offset)))

    def _item(self, block):
        if block.kind == "layer":
            return self.layers[block.index]
        if block.kind == "song":
            return self.songs[block.index]
        return self.music

    def _origin(self, block):
        return self._item(block).get("offset" if block.kind == "layer" else "music_offset", 0.)

    def _destination(self, block, origin, x):
        target = self._origin(block)+(x-origin)/self._scale
        if getattr(self,"snap_enabled",False):
            length = (block.end-block.start)/block.speed
            points = [self.head,*self._starts,*[row["time"] for row in getattr(self,"markers",()) if row["time"]<=self.duration]]
            target = snap_offset(target, length, points, self._scale)
        return max(0., min(self.duration-.05, round(target,3)))

    def _small_music_handle(self, block):
        if (block.kind not in ("music", "song", "layer") or block.right-block.left >= 13
                or block.right < self.left or block.left > self.left+self._width):
            return None
        center = round((block.left + block.right) / 2)
        a = max(self.left, min(self.left+self._width-13, center-6))
        return a, a+13

    def _hit(self, x, y):
        for block in reversed(self.blocks):
            small = self._small_music_handle(block)
            if small and block.top <= y <= block.bottom and small[0] <= x <= small[1]:
                return block, "body"
            if block.top <= y <= block.bottom and block.left <= x <= block.right:
                dist = min(x-block.left, block.right-x)
                margin = min(9, max(1, (block.right-block.left)*.28))
                if dist <= margin:
                    return block, "start" if x-block.left < block.right-x else "end"
                return block, "body"
        return None, "ruler"

    def _cursor(self, event):
        if self.enabled:
            block, grip = self._hit(event.x, event.y)
            movable = block and ((block.kind == "music" and self.on_music_move) or
                                 (block.kind in ("song", "layer") and self.on_offset))
            cursor = ("sb_h_double_arrow" if grip in ("start", "end") else
                      "fleur" if movable else "hand2" if block else "")
            self.canvas.configure(cursor=cursor)
            self.canvas.delete("hover")
            if self.duration and self.left <= event.x <= self.left+self._width:
                note = stamp(self._time(event.x))
                if grip in ("start", "end"):
                    note = "Trim " + grip
                elif movable:
                    note = "Move layer" if block.kind == "layer" else "Move music"
                self.canvas.create_rectangle(0, 0, self.left-4, self.ruler-1,
                                             fill=self.colors.PAPER, width=0, tags="hover")
                self.canvas.create_text(16, 11, text=note, anchor="w",
                                        fill=self.colors.ACCENT, font=self.tiny, tags="hover")

    def _press(self, event):
        if not self.enabled or not self.duration:
            return
        self.canvas.focus_set()
        self.canvas.delete("hover")
        x, y = event.x, event.y
        if self.factor > 1 and y >= self.canvas.winfo_height()-14:
            l, r = self._thumb()
            grab = x-l if l <= x <= r else (r-l)/2
            self.drag = ("scroll", grab, None)
            self._drag(event)
            return
        if x < self.left - 2:
            # Labels give a wide selection target for a tiny clip and let
            # users jump directly to a layer beyond the horizontal viewport.
            for row in self.blocks:
                if row.kind in ("layer", "song", "music") and row.top <= y <= row.bottom:
                    self.selected = row.key
                    self.on_select(*row.key)
                    self._scrub(self._origin(row))
                    self.redraw()
                    break
            return
        if self.markers and y<=16:
            visible=[row for row in self.markers if self.offset<=row["time"]<=min(self.duration,self.offset+self._span)]
            marker=min(visible,key=lambda row:abs(self.xpos(row["time"])-x),default=None)
            if marker is not None and abs(self.xpos(marker["time"])-x)<=8:
                self.drag=("ruler",x,None)
                self._scrub(marker["time"])
                return
        block, grip = self._hit(x, y)
        self.drag = (grip, x, block)
        if block:
            self.selected = block.key
            self.on_select(*block.key)
            self.redraw()
        if grip in ("body", "ruler"):
            self._scrub(self._time(x))

    def _change(self, block, grip, delta):
        lo, hi = block.start, block.end
        minimum = min(.05, hi-lo)
        if grip == "start":
            earliest = (max(0., lo-self._origin(block)*block.speed)
                        if block.kind in ("layer", "music", "song") else 0.)
            lo = max(earliest, min(hi-minimum, round(lo+delta*block.speed, 3)))
        elif grip == "end":
            hi = min(block.maximum, max(lo+minimum, round(hi+delta*block.speed, 3)))
        elif block.kind == "text":
            shift = max(-lo, min(block.maximum-hi, round(delta, 3)))
            lo, hi = lo+shift, hi+shift
        return lo, hi

    def _move_target(self, x):
        return max(0, min(len(self.clips)-1, bisect_right(self._starts, self._time(x))-1))

    def _drag(self, event):
        if not self.drag or not self.enabled:
            return
        grip, origin, block = self.drag
        c = self.canvas
        x = event.x
        if grip == "scroll":
            l, r = self._thumb()
            self._pan((x-origin-self.left)/max(1, self._width-(r-l)) * (self.duration-self._span))
            return
        if self._is_scrubbing(grip, block):
            self._scrub(self._time(x), coalesce=True)
            return
        c.delete("ghost")
        if abs(x-origin) < 3:
            return
        if grip == "body" and block.kind == "video":
            ix = self._move_target(x)
            pos = self.xpos(self._starts[ix if ix <= block.index else ix+1])
            c.create_line(pos, block.top, pos, block.bottom, fill=self.colors.ACCENT, width=4, tags="ghost")
            return
        if grip == "body" and block.kind in ("music", "song", "layer"):
            value = self._destination(block, origin, x)
            a = self.xpos(value)
            item = self._item(block)
            length = ((item["end"]-block.start)/block.speed if block.kind == "layer"
                      else (item.get("music_end") or block.end)-block.start)
            b = self.xpos(min(self.duration, value+length))
        else:
            lo, hi = self._change(block, grip, (x-origin)/self._scale)
            a = block.left + (lo-block.start)*self._scale/block.speed
            b = block.right + (hi-block.end)*self._scale/block.speed
            value = lo if grip in ("start", "body") else hi
        c.create_rectangle(a, block.top, b, block.bottom, outline=self.colors.INK, width=2, tags="ghost")
        tick = min(self.left+self._width-45, max(self.left+45, x))
        c.create_rectangle(tick-43, 1, tick+43, 23, fill=self.colors.INK, width=0, tags="ghost")
        c.create_text(tick, 12, text=stamp(value),
                      font=self.tiny, fill=self.colors.PAPER, tags="ghost")

    def _commit_trim(self, block, grip, delta):
        lo, hi = self._change(block, grip, delta)
        if (lo, hi) == (block.start, block.end):
            return
        if block.kind in ("music", "song", "layer") and grip == "start":
            # Preserve selected material past the project end. The owner
            # simultaneously moves the start point in the project timeline.
            hi = self._item(block).get("end" if block.kind == "layer" else "music_end") or hi
        self.on_trim(*block.key, lo, hi)

    def _is_scrubbing(self, grip, block):
        return (grip == "ruler" or (grip == "body" and block is not None and
                ((block.kind == "music" and not self.on_music_move) or
                 (block.kind == "video" and len(self.clips) < 2))))

    def _release(self, event):
        if not self.drag:
            return
        grip, origin, block = self.drag
        self.drag = None
        self.canvas.delete("ghost")
        scrub = self._is_scrubbing(grip, block)
        if self.enabled and scrub and (event.x != origin or self._scrub_timer is not None):
            # Process the final pointer location even if Tk coalesced its last motion.
            self._scrub(self._time(event.x))
        self.filmstrip.finish_drag()
        if self._pending_wave_redraw:
            self.redraw()
        if scrub or block is None or not self.enabled or abs(event.x-origin) < 3:
            return
        if grip == "body" and block.kind == "video":
            ix = self._move_target(event.x)
            if ix != block.index:
                self.on_move(block.index, ix)
        elif grip == "body" and block.kind in ("music", "song", "layer"):
            offset = self._destination(block, origin, event.x)
            if offset != self._origin(block):
                if block.kind == "music" and self.on_music_move:
                    self.on_music_move(offset)
                elif block.kind != "music" and self.on_offset:
                    self.on_offset(*block.key, offset)
        else:
            self._commit_trim(block, grip, (event.x-origin)/self._scale)

    def _wheel(self, event):
        if not self.enabled:
            return
        up = event.num == 4 or getattr(event, "delta", 0) > 0
        if self._visible < self._count and not event.state & 5:
            self._vertical("scroll", -1 if up else 1)
        elif event.state & 4 or self.factor == 1 and up:
            self.zoom(1.4 if up else 1/1.4)
        else:
            self._pan(self.offset + self._span * (-.12 if up else .12))
        return "break"

    def _key(self, event):
        if not self.enabled or not self.duration:
            return
        key = event.keysym.lower()
        step = 1 if event.state & 1 else 1 / FPS
        if key in ("prior", "next"):
            self._vertical("scroll", -1 if key == "prior" else 1, "pages")
        elif key in ("i", "o") and not event.state & 4:
            block = next((b for b in self.blocks if b.key == self.selected), None)
            if block:
                grip = "start" if key == "i" else "end"
                origin = block.left if key == "i" else block.right
                if block.left <= self.xpos(self.head) <= block.right:
                    self._commit_trim(block, grip, (self.xpos(self.head)-origin)/self._scale)
        elif key in ("home", "end", "left", "right"):
            self._scrub({"home": 0., "end": self.duration,
                         "left": self.head-step, "right": self.head+step}[key])
        elif key in ("plus", "equal", "minus", "0"):
            self.zoom({"minus": .8, "0": 0}.get(key, 1.25))
        else:
            return
        return "break"
