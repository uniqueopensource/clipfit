"""The tool rail, project bin and contextual menus for ClipFit Free."""
from pathlib import Path
import tkinter as tk
from tkinter import ttk

from . import stock
from .icons import icon
from .project import PHOTOS
from .timeline import stamp


INK, MUTED, ACCENT = "#191b32", "#575e75", "#514dcc"
PAPER, SOFT, LINE, LAVENDER = "#ffffff", "#f4f5fa", "#e2e5ee", "#eeedff"
SECTIONS = ("Media", "Stock", "Audio", "Text", "Captions", "Effects", "Stickers", "Transition")


def _button(parent, name, command, primary=False, **kw):
    return tk.Button(parent, text=name, command=command,
                     font=("Segoe UI", 9, "bold" if primary else "normal"),
                     bg=ACCENT if primary else SOFT, fg=PAPER if primary else INK,
                     activebackground="#413cb3" if primary else LAVENDER,
                     activeforeground=PAPER if primary else INK,
                     highlightthickness=1, highlightbackground=PAPER, highlightcolor=ACCENT,
                     cursor="hand2", bd=0, padx=4, pady=6, **kw)


def _short(text, n):
    return text if len(text) <= n else text[:n-1] + "…"


class LibraryPanel(tk.Frame):
    """Show one small set of controls at a time. The editor owns all project data."""

    def __init__(self, parent, invoke):
        super().__init__(parent, width=314, bg=PAPER)
        self.invoke = invoke
        self.enabled = True
        self.items, self.photos, self.overlays = {}, {}, []
        self.section = "Media"
        self._media_key = self._text_key = None
        self._posters = {}
        self._icons = {(name, status): icon(name, active=status, size=19)
                       for name in SECTIONS for status in (False, True)}
        self.sort = tk.StringVar(self, "Recent")
        self.filter = tk.StringVar(self, "All files")
        style = ttk.Style(self)
        style.configure("Bin.TCombobox", padding=(5, 3), arrowcolor=MUTED,
                        bordercolor=LINE, lightcolor=LINE, darkcolor=LINE, arrowsize=11)
        style.map("Bin.TCombobox", fieldbackground=[("readonly", SOFT)],
                  foreground=[("readonly", MUTED)], background=[("readonly", SOFT)],
                  selectforeground=[("readonly", INK)], selectbackground=[("readonly", SOFT)])

        self.rail = tk.Frame(self, bg=PAPER, width=64, height=320)
        self.rail.pack(side="left", fill="y")
        self.rail.grid_propagate(False)
        self.rail.columnconfigure(0, weight=1)
        self.rail_items = {}
        for row, name in enumerate(SECTIONS):
            self.rail.rowconfigure(row, weight=1, uniform="tool")
            tool = tk.Button(self.rail, text=name, image=self._icons[name, False],
                             compound="top", font=("Segoe UI", 8), bg=PAPER,
                             activebackground=LAVENDER, activeforeground=ACCENT, fg=MUTED,
                             cursor="hand2", bd=0, padx=0, pady=0, highlightthickness=1,
                             highlightbackground=PAPER, highlightcolor=ACCENT,
                             command=lambda n=name: self.show(n))
            tool.grid(row=row, column=0, sticky="nsew", padx=1, pady=1)
            self.rail_items[name] = tool
        tk.Frame(self, width=1, bg=LINE).pack(side="left", fill="y")
        area = tk.Frame(self, bg=PAPER)
        area.pack(side="left", fill="both", expand=True)
        header = tk.Frame(area, bg=PAPER)
        header.pack(fill="x", padx=(10, 7), pady=(6, 3))
        self.camera = _button(header, "Camera", lambda: self._run("camera"))
        self.camera.configure(pady=4)
        self.title = tk.Label(header, bg=PAPER, fg=INK, anchor="w",
                              font=("Segoe UI", 12, "bold"))
        self.title.pack(side="left", fill="x", expand=True)
        self.viewport = tk.Canvas(area, bg=PAPER, width=232, height=200, highlightthickness=0,
                                  yscrollincrement=12)
        self.scroll = ttk.Scrollbar(area, orient="vertical", command=self.viewport.yview)
        self.viewport.configure(yscrollcommand=self.scroll.set)
        self.viewport.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.viewport, bg=PAPER, padx=7, pady=1)
        self.inner = self.viewport.create_window(0, 0, window=self.body, anchor="nw")
        self.viewport.bind("<Configure>", self._size)
        self.body.bind("<Configure>", self._size)
        self.show("Media")

    def _size(self, _event=None):
        w, h = self.viewport.winfo_width(), self.viewport.winfo_height()
        if w < 2:
            return
        height = self.body.winfo_reqheight()
        # yscrollincrement snaps the last row to the next whole increment.
        self.viewport.configure(scrollregion=(0, 0, w, height + 8))
        self.viewport.itemconfigure(self.inner, width=w)
        if height > h and not self.scroll.winfo_manager():
            self.scroll.pack(side="right", fill="y")
        elif height <= h and self.scroll.winfo_manager():
            self.scroll.pack_forget()

    def _wheel(self, event):
        diff = -1 if event.num == 4 or getattr(event, "delta", 0) > 0 else 1
        self.viewport.yview_scroll(diff * 3, "units")
        return "break"

    def _bind_scroll(self, parent):
        if isinstance(parent, tk.Listbox):
            return
        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            parent.bind(event, self._wheel)
        for child in parent.winfo_children():
            self._bind_scroll(child)

    def _run(self, action, value=None):
        if self.enabled:
            self.invoke(action, value)

    def set_enabled(self, enabled):
        self.enabled = enabled
        self.camera.configure(state="normal" if enabled else "disabled")
        for child in self.rail_items.values():
            child.configure(state="normal" if enabled else "disabled")
        self._enable_children(self.body)

    def _enable_children(self, parent):
        for child in parent.winfo_children():
            if isinstance(child, tk.Button):
                child.configure(state="normal" if self.enabled else "disabled")
            elif isinstance(child, ttk.Combobox):
                child.configure(state="readonly" if self.enabled else "disabled")
            else:
                self._enable_children(child)

    def refresh(self, items, photos, overlays):
        # The editor mutates dictionaries in place, so compare immutable summaries.
        media_key = tuple((p, c.get("duration"), c.get("has_audio"), id(photos.get(p)))
                          for p, c in items.items())
        text_key = tuple((o["start"], o["end"], o["text"]) for o in overlays)
        changed = ((self.section == "Media" and media_key != self._media_key) or
                   (self.section == "Captions" and text_key != self._text_key))
        self.items, self.photos, self.overlays = items, photos, overlays
        self._media_key, self._text_key = media_key, text_key
        if changed:
            self._build()

    def show(self, section):
        if section not in SECTIONS:
            return
        self.section = section
        for name, tool in self.rail_items.items():
            active = name == section
            tool.configure(image=self._icons[name, active],
                           bg=LAVENDER if active else PAPER, fg=ACCENT if active else MUTED)
        self._build()
        self.viewport.yview_moveto(0)

    def _build(self):
        for child in self.body.winfo_children():
            child.destroy()
        labels = {"Media": "Project media", "Stock": "Motion backgrounds", "Transition": "Transitions"}
        self.title.configure(text=labels.get(self.section, self.section))
        if self.section == "Media":
            self.camera.pack(side="right")
        else:
            self.camera.pack_forget()
        getattr(self, "_" + self.section.lower())()
        self._bind_scroll(self.viewport)
        if not self.enabled:
            self._enable_children(self.body)

    def _explain(self, text, bold=False):
        tk.Label(self.body, text=text, justify="left", wraplength=208, anchor="w",
                 bg=PAPER, fg=INK if bold else MUTED,
                 font=("Segoe UI", 9, "bold" if bold else "normal")).pack(
                     fill="x", pady=(4, 5), padx=2)

    def _action(self, title, action, value=None, primary=False):
        _button(self.body, title, lambda: self._run(action, value), primary).pack(
            fill="x", pady=(1, 4))

    def _cards(self, entries):
        row = tk.Frame(self.body, bg=PAPER)
        row.pack(fill="x")
        row.columnconfigure((0, 1), weight=1, uniform="asset")
        for i, (title, photo, action, value) in enumerate(entries):
            item = tk.Button(row, image=photo or self._icons["Media", False],
                             compound="top", text=_short(title, 14), cursor="hand2", bd=0,
                             padx=0, pady=2, highlightthickness=1,
                             highlightbackground=PAPER, highlightcolor=ACCENT,
                             bg=PAPER, fg=MUTED, font=("Segoe UI", 8),
                             activebackground=LAVENDER, activeforeground=ACCENT,
                             command=lambda a=action, v=value: self._run(a, v))
            item.grid(row=i//2, column=i%2, sticky="ew", pady=(0, 4))
            item.bind("<Enter>", lambda _, b=item: b.configure(bg=LAVENDER, fg=ACCENT))
            item.bind("<Leave>", lambda _, b=item: b.configure(bg=PAPER, fg=MUTED))

    def _backgrounds(self):
        for name in stock.STOCK:
            if name not in self._posters:
                self._posters[name] = tk.PhotoImage(master=self, data=stock.poster(name), format="png")
        self._cards((name, self._posters[name], "stock", name) for name in stock.STOCK)

    def _media(self):
        row = tk.Frame(self.body, bg=PAPER)
        row.pack(fill="x", pady=(0, 5))
        _button(row, "+ Add videos", lambda: self._run("import"), True).pack(
            side="left", fill="x", expand=True)
        _button(row, "Insert here", lambda: self._run("insert")).pack(side="right", padx=(5, 0))
        self._explain("Select multiple videos or photos.")
        if self.items:
            filters = tk.Frame(self.body, bg=PAPER)
            filters.pack(fill="x", pady=(0, 6))
            for variable, choices in ((self.sort, ("Recent", "Name", "Duration")),
                                      (self.filter, ("All files", "Videos", "Photos", "With audio", "Silent"))):
                box = ttk.Combobox(filters, state="readonly", style="Bin.TCombobox", textvariable=variable,
                                   values=choices, width=9, font=("Segoe UI", 9))
                box.pack(side="left", fill="x", expand=True, padx=2)
                box.bind("<<ComboboxSelected>>", lambda _: self._build())
            items = list(self.items.items())
            if self.sort.get() == "Recent":
                items.reverse()
            elif self.sort.get() == "Name":
                items.sort(key=lambda pair: pair[0].name.casefold())
            else:
                items.sort(key=lambda pair: pair[1]["duration"], reverse=True)
            visible = []
            for path, c in items:
                name = Path(c.get("source") or path)
                photo = bool(c.get("photo") or c.get("is_photo") or name.suffix.lower() in PHOTOS)
                allowed = {"All files": True, "Photos": photo, "Videos": not photo,
                           "With audio": c["has_audio"], "Silent": not c["has_audio"]}
                if allowed[self.filter.get()]:
                    visible.append((name.stem, self.photos.get(path), "add", path))
            if visible:
                self._cards(visible)
                self._explain("Click a clip to add it again.")
            else:
                self._explain("No matches. Choose All files to see every clip.")
        if len(self.items) < 5:
            self._explain("Try a background", bold=True)
            self._backgrounds()

    def _stock(self):
        self._explain("Choose a six-second background to add to your timeline.")
        self._backgrounds()

    def _audio(self):
        self._action("+ Add music track", "add_song", primary=True)
        self._action("Edit selected music…", "music")
        self._explain("Select a song, trim the part you want and balance it with your video.")
        self._explain("Original sound", bold=True)
        self._action("Record voice-over…", "voice")
        self._action("Mute / unmute", "mute")
        self._action("Detach audio…", "detach")

    def _text(self):
        self._action("+  Add title", "text", "Your title", True)
        self._explain("Change the words, color, position and timing in the text panel.")
        self._explain("Quick titles", bold=True)
        for title in ("A day in my life", "Behind the scenes", "Watch next", "Thanks for watching"):
            self._action(title, "text", title)

    def _captions(self):
        self._action("Import SRT or VTT…", "import_subs", primary=True)
        self._action("Transcribe on this PC", "transcribe")
        self._explain("Automatic captions need a Windows speech language pack.")
        self._action("Save subtitles as SRT…", "export_subs")
        self._action("Save transcript as text…", "transcript")
        if self.overlays:
            self._explain("Timed text", bold=True)
            order = sorted(range(len(self.overlays)), key=lambda i: self.overlays[i]["start"])
            # A single listbox keeps long transcripts responsive as the user edits.
            holder = tk.Frame(self.body, bg=PAPER)
            holder.pack(fill="x", pady=2)
            cues = tk.Listbox(holder, height=min(len(order), 9), width=1, font=("Segoe UI", 9),
                              bg=SOFT, fg=INK, selectbackground=LAVENDER, selectforeground=ACCENT,
                              highlightthickness=0, bd=0, exportselection=False, activestyle="none")
            bar = ttk.Scrollbar(holder, orient="vertical", command=cues.yview)
            cues.configure(yscrollcommand=bar.set)
            if len(order) > 9:
                bar.pack(side="right", fill="y")
            cues.pack(fill="x", expand=True, side="left")
            for i in order:
                c = self.overlays[i]
                cues.insert("end", stamp(c["start"]) + "   " + " ".join(c["text"].split()))
            def choose(_event):
                selected = cues.curselection()
                if selected:
                    self._run("select_text", order[selected[0]])
            cues.bind("<<ListboxSelect>>", choose)

    def _effects(self):
        self._action("Browse effects", "effects", primary=True)
        self._explain("Select a clip to preview filters and adjust their strength.")
        self._action("Adjust picture", "adjust")
        self._explain("Rotate, flip, zoom or change the brightness and contrast.")

    def _stickers(self):
        self._explain("Add a symbol at the playhead, then choose its size and color.")
        grid = tk.Frame(self.body, bg=PAPER)
        grid.pack(fill="x")
        grid.columnconfigure((0, 1, 2), weight=1, uniform="symbol")
        for i, symbol in enumerate("♥★●✓→✦◆☀♫↑▲✚"):
            b = _button(grid, symbol, lambda v=symbol: self._run("sticker", v))
            b.configure(font=("Segoe UI Symbol", 20), fg=("#ce457d", ACCENT, "#0d7d93")[i%3])
            b.grid(row=i//3, column=i%3, sticky="ew", padx=2, pady=2)

    def _transition(self):
        self._explain("Choose how the selected clip appears.")
        for name in ("Cut", "Fade", "Wipe", "Slide", "Circle"):
            self._action("Cut  ·  No transition" if name == "Cut" else name,
                         "transition", name)
