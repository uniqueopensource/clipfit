"""Selection-aware clip and title editor. All times are in seconds."""
from __future__ import annotations

import math
from pathlib import Path
import tkinter as tk
from tkinter import colorchooser, ttk

from PIL import Image, ImageEnhance, ImageFilter, ImageOps, ImageTk

from .engine import ClipFitError
from .sequence import EFFECTS, logo_image
from .timeline import stamp
from .appearance import colors

DEFAULTS = dict(speed=1., volume=1., fade=0., effect="None", intensity=1.,
                rotate=0, flip=False, zoom=1., brightness=0., contrast=1.)
VIDEO_KINDS = ("video", "layer")
LAYER_DEFAULTS = dict(offset=0., x=.95, y=.95, scale=.35, opacity=1.)


def _label(parent, text, size=9, bold=False, color=None, **kw):
    p = colors(parent)
    return tk.Label(parent, text=text, fg=color or p.INK, bg=p.PAPER, anchor="w",
                    font=("Segoe UI", size, "bold" if bold else "normal"),
                    padx=0, pady=0, **kw)


def _button(parent, text, command, *, primary=False, **kw):
    p = colors(parent)
    return tk.Button(parent, text=text, command=command, bd=0, relief="flat",
                     bg=p.ACTION if primary else p.SOFT, fg="white" if primary else p.INK,
                     activebackground=p.HOVER if primary else p.LAVENDER,
                     activeforeground="white" if primary else p.INK, disabledforeground=p.TICK,
                     highlightthickness=1, highlightbackground=p.PAPER, highlightcolor=p.ACCENT,
                     padx=4, pady=6, cursor="hand2",
                     font=("Segoe UI", 9, "normal"), **kw)


def _seconds(source):
    fields = source.strip().split(":")
    if not 1 <= len(fields) <= 3:
        raise ValueError
    value = 0.
    for index, field in enumerate(fields):
        n = float(field)
        if not math.isfinite(n) or n < 0 or (index and n >= 60):
            raise ValueError
        if index < len(fields)-1 and not n.is_integer():
            raise ValueError
        value = 60 * value + n
    return value


def _preview(source, effect):
    """Small effect swatches. The player renders the actual FFmpeg frame."""
    if effect in {"Warm", "Cool", "Vintage"}:
        tint = {"Warm": "#ff963b", "Cool": "#4595ff", "Vintage": "#cba375"}[effect]
        if effect == "Vintage":
            source = ImageEnhance.Color(source).enhance(.45)
        return Image.blend(source, Image.new("RGB", source.size, tint), .28)
    if effect == "Mono":
        return ImageOps.grayscale(source).convert("RGB")
    if effect == "Vivid":
        return ImageEnhance.Color(source).enhance(2)
    if effect == "Blur":
        return source.filter(ImageFilter.GaussianBlur(1.8))
    if effect == "Vignette":
        mask = Image.radial_gradient("L").resize(source.size)
        return Image.composite(Image.new("RGB", source.size), source, mask)
    if effect == "Negative":
        return ImageOps.invert(source)
    if effect == "Grain":
        grain = Image.effect_noise(source.size, 85).convert("RGB")
        return Image.blend(source, grain, .4)
    if effect == "Mosaic":
        return source.resize((9, 5)).resize(source.size, Image.Resampling.NEAREST)
    if effect in {"Glow", "Pulse"}:
        blurred = ImageEnhance.Brightness(source).enhance(1.8).filter(ImageFilter.GaussianBlur(2))
        return Image.blend(source, blurred, .5 if effect == "Glow" else .75)
    if effect == "Retro":
        return ImageOps.posterize(ImageEnhance.Color(source).enhance(1.6), 3)
    if effect == "VHS":
        stripes = source.copy()
        for y in range(0, source.height, 3):
            stripes.paste((10, 12, 36), (0, y, source.width, y+1))
        return Image.blend(source, stripes, .46)
    if effect == "Sepia":
        return ImageOps.colorize(ImageOps.grayscale(source), "#421b08", "#ffebbc")
    if effect == "Motion blur":
        return source.resize((8, source.height)).resize(source.size)
    if effect == "Sharpen":
        return source.filter(ImageFilter.SHARPEN)
    if effect == "Edges":
        return source.filter(ImageFilter.FIND_EDGES)
    if effect == "Mirror":
        return ImageOps.mirror(source)
    if effect == "Shake":
        return Image.blend(source, source.rotate(8, center=(18, 7)), .45)
    return source


class _Slider(tk.Canvas):
    """Small pointer and keyboard slider with a visible focus ring."""
    def __init__(self, parent, low, high, value, step, change):
        self.colors = colors(parent)
        super().__init__(parent, width=40, height=18, bg=self.colors.PAPER, cursor="hand2",
                         takefocus=True, highlightthickness=1,
                         highlightbackground=self.colors.PAPER, highlightcolor=self.colors.ACCENT)
        self.low, self.high, self.step = low, high, step
        self.value, self.change = value, change
        self.bind("<Configure>", self._draw)
        self.bind("<ButtonPress-1>", self._drag)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<KeyPress>", self._key)

    def _draw(self, _=None):
        self.delete("all")
        r = max(10, self.winfo_width()-9)
        x = 9 + (r-9) * (self.value-self.low)/(self.high-self.low)
        self.create_line(9, 10, r, 10, width=4, fill=self.colors.LINE, capstyle=tk.ROUND)
        self.create_line(9, 10, x, 10, width=4, fill=self.colors.ACCENT, capstyle=tk.ROUND)
        self.create_oval(x-6, 4, x+6, 16, fill=self.colors.PAPER, outline=self.colors.ACCENT, width=2)

    refresh_theme = _draw

    def _set(self, value):
        value = round(self.low + round((value-self.low)/self.step)*self.step, 4)
        value = min(self.high, max(self.low, value))
        if value != self.value:
            self.value = value
            self._draw()
            self.change(value)

    def _drag(self, event):
        self.focus_set()
        self._set(self.low + (self.high-self.low)*(event.x-9)/max(1, self.winfo_width()-18))

    def _key(self, event):
        step = self.step * (5 if event.state & 1 else 1)
        values = {"Left": self.value-step, "Right": self.value+step,
                  "Home": self.low, "End": self.high}
        if event.keysym in values:
            self._set(values[event.keysym])
            return "break"


class Inspector(tk.Frame):
    def __init__(self, parent, on_update):
        self.colors = colors(parent)
        super().__init__(parent, bg=self.colors.PAPER, width=244)
        self.on_update = on_update
        self.kind = self.index = self.photo = None
        self.data, self.duration = {}, 0.
        self.tab = "Clip"
        self.swatches = []
        self.head = tk.Frame(self, bg=self.colors.PAPER)
        self.head.pack(fill="x", padx=10, pady=(10, 0))
        self.viewport = tk.Canvas(self, width=244, height=250, highlightthickness=0,
                                  bg=self.colors.PAPER, yscrollincrement=1)
        self.scroll = ttk.Scrollbar(self, orient="vertical", command=self.viewport.yview)
        self.viewport.configure(yscrollcommand=self.scroll.set)
        self.viewport.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.viewport, bg=self.colors.PAPER, padx=12, pady=10)
        self.inner = self.viewport.create_window(0, 0, window=self.body, anchor="nw")
        self.viewport.bind("<Configure>", self._resize)
        self.body.bind("<Configure>", self._resize)
        self._build()

    def _resize(self, _=None):
        if self.viewport.winfo_width() < 2:
            return
        h = self.body.winfo_reqheight()
        if h > self.viewport.winfo_height() and not self.scroll.winfo_manager():
            self.scroll.pack(side="right", fill="y", before=self.viewport)
        elif h <= self.viewport.winfo_height() and self.scroll.winfo_manager():
            self.scroll.pack_forget()
        self.viewport.itemconfigure(self.inner, width=self.viewport.winfo_width())
        self.viewport.configure(scrollregion=(0, 0, self.viewport.winfo_width(), h))

    def _wheel(self, event):
        direction = -1 if event.num == 4 or getattr(event, "delta", 0) > 0 else 1
        self.viewport.yview_scroll(direction * 40, "units")
        return "break"

    def _scrollable(self, widget):
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            widget.bind(sequence, self._wheel)
        for child in widget.winfo_children():
            if not isinstance(child, tk.Text):
                self._scrollable(child)

    def update_selection(self, kind, index, data, duration, photo=None):
        """Accept an immutable snapshot. Do not recreate a slider during a drag."""
        item = dict(data or {})
        if kind in VIDEO_KINDS:
            item = {**DEFAULTS, **item}
        if kind == "layer":
            item = {**LAYER_DEFAULTS, **item}
        if kind == "song":
            item = {"music_offset": 0., "music_volume": .5, **item}
        same = self.kind == kind and self.index == index
        if not same and kind == "layer":
            self.tab = "Layer"
        elif kind == "video" and self.tab == "Layer":
            self.tab = "Clip"
        changed = not same or self.data != item
        if self.kind == kind == "text" and self.duration != duration:
            changed = True
        if photo is not self.photo and self.tab == "Effects" and kind in VIDEO_KINDS:
            changed = True
        self.kind, self.index, self.data = kind, index, item
        self.duration, self.photo = duration or 0., photo
        if changed:
            self._build(keep_scroll=same)

    def show_tab(self, name):
        if self.kind in VIDEO_KINDS and name in self._tabs():
            self.tab = name
            self._build()

    def _emit(self, **changes):
        changes = {k: v for k, v in changes.items() if self.data.get(k) != v}
        if changes:
            self.data.update(changes)
            if "speed" in changes and self.tab == "Clip" and self.kind in VIDEO_KINDS:
                self._show_length()
            self.on_update(self.kind, self.index, changes)

    def _tabs(self):
        if self.kind == "layer":
            return ("Layer", "Clip", "Effects", "Adjust")
        return ("Clip", "Effects", "Adjust")

    def _build(self, keep_scroll=False):
        for frame in (self.head, self.body):
            for child in frame.winfo_children():
                child.destroy()
        self.swatches.clear()
        if self.kind in VIDEO_KINDS:
            self.head.columnconfigure(3, weight=0, uniform="")
            tabs = self._tabs()
            for i, name in enumerate(tabs):
                self.head.columnconfigure(i, weight=1, uniform="tab")
                style = "Selected.TButton" if name == self.tab else "Tab.TButton"
                button = ttk.Button(self.head, text=name, style=style, width=-1, cursor="hand2",
                                    command=lambda n=name: self.show_tab(n))
                button.grid(row=0, column=i, padx=1, sticky="ew")
            {"Layer": self._layer, "Clip": self._clip, "Effects": self._effects, "Adjust": self._adjust}[self.tab]()
        elif self.kind == "text":
            self._text()
        elif self.kind in ("music", "song"):
            self._music()
        else:
            _label(self.body, "Inspector", 12, True).pack(anchor="w", pady=(1, 9))
            _label(self.body, "Select a clip, title or audio track to see its controls.",
                   color=self.colors.MUTED, wraplength=205, justify="left").pack(anchor="w")
        self._scrollable(self.body)
        if not keep_scroll:
            self.viewport.yview_moveto(0)

    def _slider(self, name, key, low, high, step, fmt):
        header = tk.Frame(self.body, bg=self.colors.PAPER)
        header.pack(fill="x", pady=(8, 0))
        _label(header, name, bold=True).pack(side="left")
        defaults = {"x": .94, "y": .92, "opacity": .7,
                    "size": 20 if self.data.get("image") else 34}
        v = self.data.get(key, defaults.get(key, 1))
        value = _label(header, fmt(v), color=self.colors.ACCENT, bold=True)
        value.pack(side="right")

        def change(new):
            value.configure(text=fmt(new))
            self._emit(**{key: int(new) if key == "size" else new})

        _Slider(self.body, low, high, v, step, change).pack(fill="x", pady=(2, 0))

    def _times(self):
        row = tk.Frame(self.body, bg=self.colors.PAPER)
        row.pack(fill="x", pady=(2, 0))
        self.time_entries = []
        for i, key in enumerate(("start", "end")):
            row.columnconfigure(i, weight=1, uniform="trim")
            margin = (0, 5) if i == 0 else (5, 0)
            _label(row, key.capitalize(), bold=True).grid(row=0, column=i, sticky="w", padx=margin)
            field = ttk.Entry(row, width=6, font=("Segoe UI", 9))
            field.insert(0, stamp(self.data[key]))
            field.grid(row=1, column=i, padx=margin, pady=(4, 3), sticky="ew")
            field.bind("<Return>", self._commit_times)
            field.bind("<FocusOut>", self._commit_times)
            self.time_entries.append(field)
        self.hint = _label(self.body, "", color=self.colors.MUTED)
        self.hint.pack(fill="x")
        self._show_length()

    def _show_length(self):
        self.hint.configure(text="Length   " + stamp((self.data["end"] - self.data["start"]) /
                            self.data.get("speed", 1.)), fg=self.colors.MUTED)

    def _commit_times(self, event):
        if event.widget not in self.time_entries or not event.widget.winfo_exists():
            return
        try:
            a, b = (_seconds(e.get()) for e in self.time_entries)
            maximum = self.data.get("duration", self.duration) if self.kind in VIDEO_KINDS else self.duration
            if abs(b-maximum) < .00051:
                b = maximum
            if not 0 <= a < b <= maximum:
                raise ValueError
        except (ValueError, OverflowError):
            self.hint.configure(text="Choose a valid start and end.", fg=self.colors.ERROR)
            return "break"
        self._emit(start=a, end=b)
        if self.hint.winfo_exists():
            self._show_length()
        return "break"

    def _reset(self, name, values):
        def reset():
            self._emit(**values)
            self._build()
        _button(self.body, name, reset).pack(fill="x", pady=(11, 0))

    def _clip(self):
        self._times()
        self._slider("Speed", "speed", .5, 2, .05, lambda n: f"{n:g}×")
        self._slider("Clip volume", "volume", 0, 2, .01, lambda n: f"{n:.0%}")
        self._slider("Fade in and out", "fade", 0, 1, .05, lambda n: f"{n:g} s")
        self._reset("Reset clip", dict(start=0., end=self.data.get("duration", self.data["end"]),
                                      speed=1., volume=1., fade=0.))

    def _offset(self, key):
        """A project start is independent of the source clip's trim times."""
        row = tk.Frame(self.body, bg=self.colors.PAPER)
        row.pack(fill="x", pady=(3, 2))
        _label(row, "Timeline start", bold=True).pack(side="left")
        field = ttk.Entry(row, width=10, font=("Segoe UI", 9))
        field.insert(0, stamp(self.data.get(key, 0.)))
        field.pack(side="right")
        hint = _label(self.body, "Drag the track to move it.", color=self.colors.MUTED)
        hint.pack(fill="x")
        self.offset_entry = field
        def commit(event):
            if field is not self.offset_entry or not field.winfo_exists():
                return
            try:
                value = _seconds(field.get())
                if not 0 <= value < self.duration:
                    raise ValueError
            except (ValueError, OverflowError):
                hint.configure(text="Choose a time in the video.", fg=self.colors.ERROR)
                return "break"
            field.delete(0, "end")
            field.insert(0, stamp(value))
            hint.configure(text="Drag the track to move it.", fg=self.colors.MUTED)
            self._emit(**{key: value})
            return "break"
        field.bind("<Return>", commit)
        field.bind("<FocusOut>", commit)

    def _layer(self):
        self._offset("offset")
        percent = lambda n: f"{n:.0%}"
        self._slider("Picture size", "scale", .1, 1., .01, percent)
        self._slider("Horizontal", "x", 0, 1., .01, percent)
        self._slider("Vertical", "y", 0, 1., .01, percent)
        self._slider("Opacity", "opacity", 0, 1., .01, percent)
        self._reset("Reset placement", dict(scale=.35, x=.95, y=.95, opacity=1.))
        count=len(self.data.get("motion",[]))
        _label(self.body,f"Position animation: {count} keyframes",bold=True).pack(fill="x",pady=(10,2))
        _button(self.body,"Edit motion keyframes…",lambda:self.on_update(self.kind,self.index,{"motion_edit":True})).pack(fill="x")
        _label(self.body,"Keyframes override static X and Y during playback.",color=self.colors.MUTED,wraplength=190).pack(fill="x")

    def _effects(self):
        self._slider("Intensity", "intensity", 0, 1, .01, lambda n: f"{n:.0%}")
        grid = tk.Frame(self.body, bg=self.colors.PAPER)
        grid.pack(fill="x", pady=(8, 0))
        base = None
        if self.photo:
            try:
                base = ImageOps.fit(ImageTk.getimage(self.photo).convert("RGB"), (56, 32))
            except (AttributeError, OSError, RuntimeError, tk.TclError, ValueError):
                pass
        cards = {}

        def highlight(name):
            for effect, button in cards.items():
                selected = effect == name
                button.configure(bg=self.colors.LAVENDER if selected else self.colors.SOFT,
                                 fg=self.colors.ACCENT if selected else self.colors.INK,
                                 highlightbackground=self.colors.ACCENT if selected else self.colors.PAPER)

        def choose(name):
            highlight(name)
            self._emit(effect=name)

        for i, name in enumerate(EFFECTS):
            image = None
            if base is not None:
                image = ImageTk.PhotoImage(_preview(base, name), master=self)
                self.swatches.append(image)
            grid.columnconfigure(i % 3, weight=1, uniform="effects")
            card = tk.Button(grid, text=name, image=image, compound="top", font=("Segoe UI", 7 if name == "Motion blur" else 8),
                             command=lambda n=name: choose(n), relief="flat", bd=0,
                             highlightthickness=1, highlightcolor=self.colors.ACCENT,
                             cursor="hand2", padx=0, pady=3, activebackground=self.colors.LAVENDER,
                             activeforeground=self.colors.INK)
            card.grid(column=i % 3, row=i // 3, sticky="nsew", padx=1, pady=2)
            cards[name] = card
        highlight(self.data["effect"])
        self._reset("Reset effects", dict(effect="None", intensity=1.))

    def _adjust(self):
        row = tk.Frame(self.body, bg=self.colors.PAPER)
        row.pack(fill="x", pady=(2, 1))
        row.columnconfigure((0, 1), weight=1, uniform="transform")

        def rotate():
            angle = (self.data["rotate"] + 90) % 360
            turn.configure(text=f"Rotate  {angle}°")
            self._emit(rotate=angle)

        def flip():
            mirror = not self.data["flip"]
            reflect.configure(bg=self.colors.LAVENDER if mirror else self.colors.SOFT, fg=self.colors.ACCENT if mirror else self.colors.INK)
            self._emit(flip=mirror)

        turn = _button(row, f"Rotate  {self.data['rotate']}°", rotate)
        turn.grid(column=0, row=0, sticky="ew", padx=(0, 3))
        reflect = _button(row, "Flip horizontal", flip)
        if self.data["flip"]:
            reflect.configure(bg=self.colors.LAVENDER, fg=self.colors.ACCENT)
        reflect.grid(column=1, row=0, sticky="ew", padx=(3, 0))
        self._slider("Zoom", "zoom", 1, 2, .01, lambda n: f"{n:.0%}")
        self._slider("Brightness", "brightness", -.5, .5, .01, lambda n: f"{n:+.0%}")
        self._slider("Contrast", "contrast", .5, 2, .01, lambda n: f"{n:.0%}")
        self._reset("Reset adjustments", dict(rotate=0, flip=False, zoom=1., brightness=0., contrast=1.))

    def _music(self):
        _label(self.body, "Music track" if self.kind == "song" else "Music and sound",
               12, True).pack(anchor="w", pady=(1, 8))
        path = self.data.get("music")
        if path:
            _label(self.body, Path(path).name, wraplength=188, justify="left").pack(anchor="w")
            if self.data.get("music_end") is not None:
                interval = f"{stamp(self.data.get('music_start', 0))} – {stamp(self.data['music_end'])}"
                _label(self.body, interval, color=self.colors.MUTED).pack(anchor="w", pady=(4, 0))
        if self.kind == "song":
            self._offset("music_offset")
            self._slider("Music volume", "music_volume", 0, 1., .01, lambda n: f"{n:.0%}")
        _button(self.body, "Edit music…" if path else "Add music…",
                lambda: self.on_update(self.kind, self.index, {"edit": True}), primary=True
                ).pack(fill="x", pady=(14, 0))

    def _text(self):
        if self.data.get("watermark"):
            self._watermark()
            return
        _label(self.body, "Edit text", 12, True).pack(anchor="w", pady=(0, 6))
        self._text_input()
        self._times()
        self._slider("Text size", "size", 12, 96, 1, lambda n: f"{n:g}")
        self._position()
        self._palette()

    def _watermark(self):
        image = self.data.get("image")
        _label(self.body, "Logo watermark" if image else "Text watermark",
               12, True).pack(anchor="w", pady=(0, 6))
        if image:
            row = tk.Frame(self.body, bg=self.colors.PAPER)
            row.pack(fill="x", pady=(0, 6))
            try:
                thumb = ImageTk.PhotoImage(logo_image(image, 54, 36), master=self)
                self.swatches.append(thumb)
                tk.Label(row, image=thumb, bg="#888b9c", bd=0).pack(side="left", padx=(0, 7))
                _label(row, Path(image).name, color=self.colors.MUTED, wraplength=130,
                       justify="left").pack(side="left")
            except ClipFitError as exc:
                _label(row, str(exc), color=self.colors.ERROR, wraplength=180, justify="left").pack(anchor="w")
        else:
            self._text_input(height=2)
        self._times()
        percent = lambda value: f"{value:.0%}"
        self._slider("Opacity", "opacity", 0, 1, .01, percent)
        if image:
            self._slider("Logo width", "size", 12, 96, 1, lambda n: f"{n:g}%")
        else:
            self._slider("Text size", "size", 12, 96, 1, lambda n: f"{n:g}")
        self._slider("Horizontal", "x", 0, 1, .01, percent)
        self._slider("Vertical", "y", 0, 1, .01, percent)
        if not image:
            self._palette()
        self._reset("Reset watermark", dict(x=.94, y=.92, opacity=.7, size=20 if image else 34))

    def _text_input(self, height=3):
        entry = tk.Text(self.body, height=height, width=10, font=("Segoe UI", 10), wrap="word",
                        bg=self.colors.SOFT, fg=self.colors.INK, insertbackground=self.colors.INK,
                        selectbackground=self.colors.ACTION, selectforeground="white",
                        bd=0, highlightthickness=1, highlightbackground=self.colors.LINE,
                        highlightcolor=self.colors.ACCENT, padx=6, pady=4, undo=True)
        entry.insert("1.0", self.data.get("text", ""))
        entry.pack(fill="x", pady=(0, 8))

        def commit(_event):
            text = entry.get("1.0", "end-1c")
            if text.strip():
                self._emit(text=text)
            elif _event.type == tk.EventType.FocusOut:
                entry.delete("1.0", "end")
                entry.insert("1.0", self.data.get("text", ""))

        entry.bind("<KeyRelease>", commit)
        entry.bind("<FocusOut>", commit)

    def _position(self):
        _label(self.body, "Position", bold=True).pack(anchor="w", pady=(9, 4))
        row = tk.Frame(self.body, bg=self.colors.PAPER)
        row.pack(fill="x")
        buttons = {}

        def position(name):
            for key, button in buttons.items():
                button.configure(bg=self.colors.LAVENDER if key == name else self.colors.SOFT,
                                 fg=self.colors.ACCENT if key == name else self.colors.INK)
            self._emit(position=name)

        for i, name in enumerate(("Top", "Center", "Bottom")):
            row.columnconfigure(i, weight=1, uniform="position")
            button = _button(row, name, lambda n=name: position(n))
            if name == self.data.get("position", "Bottom"):
                button.configure(bg=self.colors.LAVENDER, fg=self.colors.ACCENT)
            button.grid(column=i, row=0, padx=1, sticky="ew")
            buttons[name] = button

    def _palette(self):
        _label(self.body, "Text color", bold=True).pack(anchor="w", pady=(10, 5))
        palette = tk.Frame(self.body, bg=self.colors.PAPER)
        palette.pack(fill="x")

        def set_color(value):
            if value:
                current.configure(text=value.upper())
                self._emit(color=value)

        def custom():
            result = colorchooser.askcolor(self.data.get("color", "#ffffff"),
                                           title="Choose text color", parent=self)
            set_color(result[1])

        for i, color in enumerate(("#ffffff", "#191b32", "#ffd139", "#65ebe2", "#ff8bb5")):
            swatch = tk.Button(palette, bg=color, activebackground=color, width=1, padx=0, pady=0,
                               borderwidth=1, relief="solid", cursor="hand2",
                               command=lambda c=color: set_color(c))
            swatch._clipfit_swatch = True  # Actual title color, independent of the UI.
            palette.columnconfigure(i, weight=1, uniform="swatches")
            swatch.grid(row=0, column=i, padx=(0, 4), sticky="nsew")
        current = _button(palette, self.data.get("color", "#ffffff").upper(), custom)
        current.grid(row=0, column=5, sticky="e")
