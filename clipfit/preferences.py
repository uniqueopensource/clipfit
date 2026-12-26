"""ClipFit editor preferences, separate from both project files and theme.txt."""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields
import json
from pathlib import Path
import re
import tempfile
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageDraw, ImageTk

from . import appearance, project
from .ui import label


@dataclass(frozen=True)
class Preferences:
    show_thumbnails: bool = True
    layout: str = "Original size"
    fit: str = "fit"
    limit_mb: str = "10"
    photo_seconds: int = 5
    export_quality: str = "balanced"
    preview_quality: str = "smooth"
    export_resolution: str = "Auto"
    export_fps: str = "Auto"
    preserve_resolution: bool = False
    hardware_encoding: bool = False

    def __post_init__(self):
        if type(self.preserve_resolution) is not bool or type(self.hardware_encoding) is not bool:
            raise ValueError("Choose On or Off for export options.")
        if self.export_resolution not in ("Auto","720p","1080p","4K"):
            raise ValueError("Choose Auto, 720p, 1080p or 4K.")
        if self.export_fps not in ("Auto","24","30","60"):
            raise ValueError("Choose Auto, 24, 30 or 60 fps.")
        if self.preview_quality not in ("fast", "smooth", "sharp"):
            raise ValueError("Choose Fast, Smooth or Sharp preview.")
        if self.export_quality not in ("fast", "balanced", "detail"):
            raise ValueError("Choose Fast, Balanced or Detail export quality.")
        if type(self.show_thumbnails) is not bool:
            raise ValueError("Choose On or Off for timeline thumbnails.")
        if not isinstance(self.layout, str) or self.layout not in project.LAYOUTS:
            raise ValueError("Choose a frame size from the list.")
        if self.fit not in ("fit", "fill"):
            raise ValueError("Choose Fit or Crop to fill.")
        if type(self.photo_seconds) is not int or not 1 <= self.photo_seconds <= 30:
            raise ValueError("Choose a photo duration from 1 to 30 seconds.")
        if not (isinstance(self.limit_mb, str) and len(self.limit_mb) <= 16
                and re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", self.limit_mb)
                and 0.000001 <= float(self.limit_mb) <= 100000):
            raise ValueError("Enter a size from 0.000001 to 100000 MB.")


def preference_path():
    return appearance.preference_path().with_name("preferences.json")


def load_preferences():
    """Recover valid options individually. Reading never rewrites a user's file."""
    try:
        with preference_path().open(encoding="utf-8") as stream:
            data = json.loads(stream.read(65536))
    except (OSError, RuntimeError, ValueError):
        return Preferences()
    if not isinstance(data, dict):
        return Preferences()
    accepted = {}
    for field in fields(Preferences):
        if field.name in data:
            try:
                Preferences(**{field.name: data[field.name]})
            except ValueError:
                continue
            accepted[field.name] = data[field.name]
    return Preferences(**accepted)


def save_preferences(prefs):
    """Replace a complete file or keep the previous one, even on write failure."""
    if not isinstance(prefs, Preferences):
        raise TypeError("Expected validated Preferences.")
    pending = None
    try:
        path = preference_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix="settings-", delete=False) as stream:
            pending = Path(stream.name)
            json.dump(asdict(prefs), stream, indent=2)
            stream.write("\n")
        pending.replace(path)
        return True
    except (OSError, RuntimeError):
        if pending is not None:
            try:
                pending.unlink(missing_ok=True)
            except OSError:
                pass
        return False


def _preview(mode, width):
    """A tiny editor window. System shows both palettes, even on a light desktop."""
    def sample(dark):
        p = appearance._palette("Dark" if dark else "Light")
        image = Image.new("RGBA", (360, 204))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((0, 0, 359, 203), 19, p["PAPER"], p["BORDER"], 4)
        draw.rounded_rectangle((19, 16, 82, 26), 5, p["INK"])
        draw.rounded_rectangle((272, 12, 341, 30), 9, p["ACTION"])
        draw.rounded_rectangle((19, 42, 89, 136), 7, p["SOFT"])
        draw.rounded_rectangle((100, 42, 341, 136), 7, p["FILM"])
        draw.polygon(((211, 73), (211, 105), (236, 89)), p["ACCENT"])
        draw.rounded_rectangle((19, 148, 222, 166), 6, p["ACCENT"])
        draw.rounded_rectangle((230, 148, 340, 166), 6, p["FILM"])
        draw.rounded_rectangle((19, 174, 288, 187), 6, p["TEAL"])
        return image

    image = sample(mode == "Dark")
    if mode == "System":
        image.paste(sample(True).crop((180, 0, 360, 204)), (180, 0))
    return image.resize((width, round(width * 204 / 360)), Image.Resampling.LANCZOS)


class SettingsDialog(tk.Toplevel):
    """Stage all changes until Apply; the editor still owns the live theme."""
    CATEGORIES = ("Appearance", "Editing", "Export", "Format")

    def __init__(self, parent, prefs, theme, on_apply):
        super().__init__(parent)
        self.withdraw()
        self.transient(parent)
        self.title("Settings · ClipFit Free")
        self.resizable(False, False)
        self.prefs, self.on_apply = prefs, on_apply
        p = self.colors = appearance.colors(parent)
        self.configure(bg=p.PAPER)
        self.scale = max(1., self.winfo_fpixels("1i") / 96)
        self._traces = []
        self.theme = tk.StringVar(self, theme)
        self.show_thumbnails = tk.BooleanVar(self, prefs.show_thumbnails)
        self.photo_seconds = tk.StringVar(self, str(prefs.photo_seconds))
        self.layout = tk.StringVar(self, prefs.layout)
        self.fit = tk.StringVar(self, prefs.fit)
        self.limit_mb = tk.StringVar(self, prefs.limit_mb)
        self.export_quality = tk.StringVar(self, prefs.export_quality)
        self.preview_quality = tk.StringVar(self, prefs.preview_quality)
        self.export_resolution = tk.StringVar(self,prefs.export_resolution)
        self.export_fps = tk.StringVar(self,prefs.export_fps)
        self.preserve_resolution = tk.BooleanVar(self,prefs.preserve_resolution)
        self.hardware_encoding = tk.BooleanVar(self,prefs.hardware_encoding)

        nav = tk.Frame(self, bg=p.PAPER)
        nav.pack(fill="x", padx=self.px(16), pady=self.px(12))
        self.tabs = {}
        for i, name in enumerate(self.CATEGORIES):
            nav.columnconfigure(i, weight=1, uniform="tabs")
            tab = self._button(nav, name, lambda n=name: self.select_page(n))
            tab.grid(row=0, column=i, sticky="ew", padx=2)
            tab.bind("<Left>", lambda _, n=i: self.select_page(self.CATEGORIES[n - 1]))
            tab.bind("<Right>", lambda _, n=i: self.select_page(self.CATEGORIES[(n + 1) % len(self.CATEGORIES)]))
            self.tabs[name] = tab
        tk.Frame(self, height=1, bg=p.LINE).pack(fill="x")

        body = tk.Frame(self, bg=p.PAPER)
        body.pack(fill="both", expand=True, padx=self.px(20))
        self.pages = {name: tk.Frame(body, bg=p.PAPER) for name in self.CATEGORIES}
        self._appearance(self.pages["Appearance"])
        self._editing(self.pages["Editing"])
        self._export(self.pages["Export"])
        self._format(self.pages["Format"])

        self.status = label(self, size=9, color=p.ERROR, width=1)
        self.status.pack(fill="x", padx=self.px(20), pady=(0, self.px(5)))
        tk.Frame(self, height=1, bg=p.LINE).pack(fill="x")
        bar = tk.Frame(self, bg=p.PAPER)
        bar.pack(fill="x", padx=self.px(16), pady=self.px(12))
        self._button(bar, "Reset defaults", self.reset, "White").pack(side="left")
        self._button(bar, "Cancel", self.cancel, "Light").pack(side="left", expand=True, anchor="e")
        self.apply_button = self._button(bar, "Apply", self.apply, "Action")
        self.apply_button.pack(side="right", padx=(self.px(8), 0))

        self.bind("<Escape>", lambda _: self.cancel())
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.update_idletasks()
        # Size to the largest page once so the controls never jump between tabs.
        body.configure(width=max(self.px(520), *(page.winfo_reqwidth() for page in self.pages.values())),
                       height=max(page.winfo_reqheight() for page in self.pages.values()))
        body.pack_propagate(False)
        self.update_idletasks()
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        x = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - h) // 2
        self.geometry(f"{w}x{h}+{max(0, x)}+{max(0, y)}")
        self.deiconify()
        self.update_idletasks()
        self.grab_set()
        self.select_page("Appearance")

    def px(self, value):
        return round(value * self.scale)

    @staticmethod
    def _button(parent, text, command, style="Tab"):
        return ttk.Button(parent, text=text, command=command, style=style + ".TButton",
                          width=-7, cursor="hand2", takefocus=True)

    def select_page(self, name):
        for key, page in self.pages.items():
            page.pack_forget()
            self.tabs[key].configure(style="Selected.TButton" if key == name else "Tab.TButton")
        self.pages[name].pack(fill="both", expand=True)
        self.tabs[name].focus_set()

    def _choices(self, parent, var, choices, preview=False):
        buttons = {}
        for i, (key, text) in enumerate(choices):
            parent.columnconfigure(i, weight=1, uniform="choices")
            button = self._button(parent, text, lambda value=key: var.set(value))
            if preview:
                button.image = ImageTk.PhotoImage(_preview(key, self.px(111)), master=self)
                button.configure(image=button.image, compound="top")
            button.grid(column=i, row=0, sticky="ew", padx=self.px(3))
            buttons[key] = button

        def refresh(*_):
            for key, button in buttons.items():
                button.configure(style="Selected.TButton" if key == var.get() else "Tab.TButton")

        self._traces.append((var, var.trace_add("write", refresh)))
        refresh()
        return buttons

    def _appearance(self, page):
        label(page, "Editor theme", 12, bold=True).pack(anchor="w", pady=(self.px(14), 0))
        label(page, "System follows your computer’s light or dark mode.", 9,
              self.colors.MUTED).pack(anchor="w")
        group = tk.Frame(page, bg=self.colors.PAPER)
        group.pack(fill="x", pady=self.px(14))
        self.theme_buttons = self._choices(group, self.theme, [(m, m) for m in appearance.MODES], True)

    def _row(self, page, title, hint):
        p = self.colors
        if page.winfo_children():
            tk.Frame(page, height=1, bg=p.LINE).pack(fill="x")
        row = tk.Frame(page, bg=p.PAPER)
        row.pack(fill="x", pady=self.px(10))
        row.columnconfigure(0, weight=1)
        label(row, title, 10, bold=True).grid(row=0, column=0, sticky="w")
        label(row, hint, 9, p.MUTED, wraplength=self.px(278)).grid(row=1, column=0, sticky="w")
        control = tk.Frame(row, bg=p.PAPER)
        control.grid(row=0, column=1, rowspan=2, sticky="e", padx=(self.px(8), 0))
        return control

    def _editing(self, page):
        row = self._row(page, "Timeline thumbnails",
                        "Show frames along each video clip. Turn off for a simpler timeline.")
        self.thumbnail_buttons = self._choices(row, self.show_thumbnails, [(True, "On"), (False, "Off")])
        row = self._row(page, "Photo duration", "Only new photos use this length.")
        ttk.Combobox(row, textvariable=self.photo_seconds, values=tuple(range(1, 31)), width=5,
                     state="readonly", font=("Segoe UI", 10)).pack(side="left")
        label(row, "seconds", 9, self.colors.MUTED).pack(side="left", padx=(5, 0))
        row = self._row(page, "Playback preview", "Fast for older PCs, Smooth for normal editing, Sharp for more detail. Export uses original media.")
        ttk.Combobox(row,textvariable=self.preview_quality,values=("fast","smooth","sharp"),
                     width=12,state="readonly",font=("Segoe UI",10)).pack()

    def _export(self, page):
        row = self._row(page, "Default frame size", "Use this shape for new projects.")
        ttk.Combobox(row, textvariable=self.layout, values=tuple(project.LAYOUTS), width=23,
                     state="readonly", font=("Segoe UI", 10)).pack()
        row = self._row(page, "Framing", "Fit keeps the whole picture. Crop to fill trims the edges when the shape changes.")
        self.fit_buttons = self._choices(row, self.fit, [("fit", "Fit"), ("fill", "Crop to fill")])
        row = self._row(page, "Maximum file size", "Choose or type a limit for new projects.")
        self.size_box = ttk.Combobox(row, textvariable=self.limit_mb, width=9,
                                     values=("10", "25", "50", "100", "250", "500"), font=("Segoe UI", 10))
        self.size_box.pack(side="left")
        label(row, "MB", 9, self.colors.MUTED).pack(side="left", padx=(5, 0))
        self.size_box.bind("<Return>", lambda _: self.apply())
        row = self._row(page, "Compression quality",
                        "Balanced is recommended. Detail takes longer; all modes check the size limit.")
        ttk.Combobox(row, textvariable=self.export_quality, values=("fast", "balanced", "detail"),
                     width=12, state="readonly", font=("Segoe UI", 10)).pack()
    def _format(self,page):
        row = self._row(page,"Resolution ceiling","Auto balances detail and size. 4K needs sufficient bitrate and source resolution.")
        ttk.Combobox(row,textvariable=self.export_resolution,values=("Auto","720p","1080p","4K"),width=12,state="readonly").pack()
        row = self._row(page,"Output frame rate","Auto keeps a single unedited source rate; edited timelines default to 30 fps.")
        ttk.Combobox(row,textvariable=self.export_fps,values=("Auto","24","30","60"),width=12,state="readonly").pack()

        row = self._row(page,"Preserve resolution","Keep the canvas detail (up to the ceiling); a tight size target may lower quality.")
        self.resolution_buttons=self._choices(row,self.preserve_resolution,[(True,"On"),(False,"Off")])
        row = self._row(page,"Hardware export (experimental)","Try a compatible Windows GPU encoder. Fall back to CPU if unsupported or too large.")
        self.hardware_buttons=self._choices(row,self.hardware_encoding,[(True,"On"),(False,"Off")])

    def reset(self):
        defaults = Preferences()
        self.theme.set("System")
        for field in fields(defaults):
            getattr(self, field.name).set(getattr(defaults, field.name))
        self.status.configure(text="Defaults selected. Choose Apply to save them.", fg=self.colors.MUTED)

    def apply(self):
        try:
            prefs = Preferences(show_thumbnails=self.show_thumbnails.get(), layout=self.layout.get(),
                                fit=self.fit.get(), limit_mb=self.limit_mb.get().strip(),
                                photo_seconds=int(self.photo_seconds.get()), export_quality=self.export_quality.get(), preview_quality=self.preview_quality.get(),
                                export_resolution=self.export_resolution.get(),export_fps=self.export_fps.get(),
                                preserve_resolution=self.preserve_resolution.get(),hardware_encoding=self.hardware_encoding.get())
        except ValueError as exc:
            self.select_page("Export")
            self.size_box.focus_set()
            self.size_box.selection_range(0, "end")
            self.status.configure(text=str(exc), fg=self.colors.ERROR)
            return
        theme = self.theme.get()
        if theme not in appearance.MODES:
            self.select_page("Appearance")
            self.status.configure(text="Choose a theme.", fg=self.colors.ERROR)
            return
        if prefs != self.prefs and not save_preferences(prefs):
            self.status.configure(text="Could not save settings. Check folder access and try again.",
                                  fg=self.colors.ERROR)
            return
        self.destroy()
        self.on_apply(prefs, theme)

    def cancel(self):
        self.destroy()

    def destroy(self):
        # Variable traces outlive Tk widgets unless explicitly unregistered.
        for var, token in self._traces:
            var.trace_remove("write", token)
        self._traces.clear()
        for button in self.theme_buttons.values():
            button.image = None
        super().destroy()
