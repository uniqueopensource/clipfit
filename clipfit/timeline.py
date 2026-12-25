"""Keyboard and pointer controls for selecting a time range on a clip."""
import math
import tkinter as tk

from .appearance import colors


def stamp(value):
    minutes, remainder = divmod(round(max(0, value) * 1000), 60000)
    whole, millis = divmod(remainder, 1000)
    result = f"{minutes:02}:{whole:02}"
    return f"{result}.{millis:03}".rstrip("0") if millis else result


def timecode(value, fps=30):
    """Non-drop-frame project timecode; frames are on the editor's frame grid."""
    if type(fps) is not int or fps<=0:raise ValueError("Invalid frame rate.")
    frames=max(0,round(value*fps))
    seconds,frame=divmod(frames,fps)
    minutes,second=divmod(seconds,60)
    hour,minute=divmod(minutes,60)
    return f"{hour:02}:{minute:02}:{second:02}:{frame:02}"


class TrimTimeline(tk.Canvas):
    inset = 14

    def __init__(self, parent, on_trim, on_seek):
        self.colors = colors(parent)
        super().__init__(parent, height=60, width=220, bg=self.colors.SOFT,
                         highlightthickness=1, highlightbackground=self.colors.BORDER,
                         highlightcolor=self.colors.ACCENT, takefocus=1, cursor="crosshair")
        self.duration = self.start = self.end = self.head = 0.
        self.enabled = False
        self.on_trim = on_trim
        self.on_seek = on_seek
        self.dragging = None
        self.bind("<Configure>", lambda _: self.redraw())
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<KeyPress>", self._key)
        self.bind("<Motion>", self._cursor)

    def refresh_theme(self):
        self.redraw()

    def set_clip(self, duration):
        self.duration = self.end = duration
        self.start = self.head = 0.
        self.dragging = None
        self.redraw()

    def set_selection(self, start, end):
        if (start, end) != (self.start, self.end):
            self.start, self.end = start, end
            self.redraw()

    def set_enabled(self, enabled):
        if self.enabled != enabled:
            self.enabled = enabled
            self.configure(takefocus=int(enabled), cursor="crosshair" if enabled else "")
            self.redraw()

    def _extent(self):
        return max(1, self.winfo_width() - 2*self.inset)

    def xpos(self, value):
        return self.inset + self._extent() * value / self.duration if self.duration else self.inset

    def _time(self, x):
        return max(0., min(self.duration, self.duration * (x-self.inset)/self._extent()))

    def redraw(self):
        self.delete("all")
        w = self.winfo_width()
        if w < 20:
            return
        l, r = self.inset, w-self.inset
        self.create_rectangle(l, 13, r, 32, width=0, fill=self.colors.LINE)
        if not self.duration:
            return
        a, b = self.xpos(self.start), self.xpos(self.end)
        self.create_rectangle(a, 13, b, 32, width=0, fill=self.colors.SELECTION if self.enabled else self.colors.BORDER)
        self.create_line(a, 13, b, 13, fill=self.colors.ACCENT, width=1)
        self.create_line(a, 32, b, 32, fill=self.colors.ACCENT, width=1)
        # Use round time intervals. Leave space for both endpoint labels.
        desired = self.duration / max(2, int(self._extent()/75))
        power = 10 ** math.floor(math.log10(desired))
        step = next(f*power for f in (1, 2, 5, 10) if f*power >= desired)
        for i in range(1, math.ceil(self.duration/step)):
            t = i*step
            x = self.xpos(t)
            self.create_line(x, 35, x, 39, fill=self.colors.TICK)
            if l+45 < x < r-45:
                self.create_text(x, 49, text=stamp(t), fill=self.colors.MUTED, font=("Segoe UI", 8))
        for x, text, anchor in ((l, "00:00", "w"), (r, stamp(self.duration), "e")):
            self.create_text(x, 49, text=text, anchor=anchor, fill=self.colors.INK, font=("Segoe UI", 8))
        for x, name in ((a, "start"), (b, "end")):
            # Outward tabs keep both handles reachable for narrow selections.
            x0, x1 = (x-8, x+1) if name == "start" else (x-1, x+8)
            self.create_rectangle(x0, 10, x1, 35, fill=self.colors.ACTION if self.enabled else self.colors.TICK, width=0)
            self.create_line((x0+x1)/2, 17, (x0+x1)/2, 28, fill="white", width=1)
        head = self.xpos(self.head)
        self.create_line(head, 8, head, 34, fill=self.colors.PAPER, width=4)
        self.create_line(head, 8, head, 34, fill=self.colors.INK, width=2)
        self.create_polygon(head-5, 2, head+5, 2, head+5, 6, head, 11, head-5, 6,
                            fill=self.colors.INK, outline=self.colors.PAPER)

    def _hit(self, x, y):
        if y < 10 or y > 35:
            return "head"
        a, b = self.xpos(self.start), self.xpos(self.end)
        choices = [(abs(x-(a-4)), "start"), (abs(x-(b+4)), "end")]
        distance, handle = min(choices)
        return handle if distance <= 10 else "head"

    def _cursor(self, event):
        if self.enabled and not self.dragging:
            self.configure(cursor="sb_h_double_arrow" if self._hit(event.x, event.y) != "head" else "crosshair")

    def _press(self, event):
        if self.enabled:
            self.focus_set()
            self.dragging = self._hit(event.x, event.y)
            # Grabbing a handle off-center shouldn't change its time.
            anchor = {"start": self.start, "end": self.end}.get(self.dragging)
            self._offset = 0 if anchor is None else self.xpos(anchor) - event.x
            self._drag(event)

    def _drag(self, event):
        if self.enabled and self.dragging:
            self._change(self.dragging, self._time(event.x + self._offset))

    def _release(self, event):
        self._drag(event)
        self.dragging = None
        self._cursor(event)

    def _change(self, target, value):
        minimum = min(.001, self.duration)
        value = min(self.duration, max(0., round(value, 3)))
        if target == "start":
            self.start = value = min(value, max(0., self.end-minimum))
            self.on_trim("start", value)
        elif target == "end":
            self.end = value = max(value, min(self.duration, self.start+minimum))
            self.on_trim("end", value)
        self.seek(value)

    def seek(self, value):
        self.head = max(0., min(self.duration, value))
        self.redraw()
        if self.duration:
            self.on_seek(self.head)

    def _key(self, event):
        if not self.enabled:
            return
        key = event.keysym.lower()
        step = 1.0 if event.state & 1 else 0.1
        if key in ("left", "right", "home", "end"):
            pos = {"left": self.head-step, "right": self.head+step, "home": 0., "end": self.duration}[key]
            self._change("head", pos)
        elif key in ("i", "o"):
            self._change("start" if key == "i" else "end", self.head)
        else:
            return
        return "break"
