"""Per-window editor colors and a per-user preference independent of projects."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace

from PIL import Image, ImageDraw, ImageTk


MODES = ("System", "Light", "Dark")
# Keep each UI color distinct within a theme so a live control can be
# recolored in either direction without replacing it or losing text/focus.
_PAIRS = {
    #                Light      Dark
    "BG":         ("#e8ecf2", "#101114"),
    "PAPER":      ("#ffffff", "#1c1e23"),
    "SOFT":       ("#f1f3f7", "#2d3038"),
    "INK":        ("#141b29", "#f5f6fa"),
    "MUTED":      ("#4d5b70", "#b8bfcd"),
    "BORDER":     ("#ccd4e0", "#494e5c"),
    "LINE":       ("#e0e5ee", "#373b44"),
    "ACCENT":     ("#3342bc", "#b4bcff"),
    "LAVENDER":   ("#e9edff", "#323961"),
    "ACTION":     ("#384ad6", "#4858d1"),
    "HOVER":      ("#293bb2", "#3847b5"),
    "WARN":       ("#934000", "#ffbc82"),
    "ERROR":      ("#b22646", "#ff94aa"),
    "PINK":       ("#ac3569", "#ff97c6"),
    "TEAL":       ("#00687c", "#6ed7e8"),
    "LANE":       ("#f3f5f9", "#272a30"),
    "TICK":       ("#637084", "#939db0"),
    "FILM":       ("#d4ddf8", "#3e4669"),
    "SELECTION":  ("#c5c4fa", "#5b5197"),
}


def enable_system_dpi():
    """Opt in before either Tk root is created. Tk 8.6 uses a single DPI."""
    if sys.platform == "win32":
        import ctypes
        try:
            # The packaged process or its host may already be DPI aware.
            # Don't request per-monitor mode without handling WM_DPICHANGED.
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


def display_scale(root):
    """Tk scales point fonts itself; scale pixel geometry alongside them."""
    return max(1., root.winfo_fpixels("1i") / 96)


def _button_face(background, fill, radius):
    """A small stretchable background. Text and keyboard focus stay native."""
    side = 2 * radius + 2
    im = Image.new("RGB", (side * 4, side * 4), background)
    ImageDraw.Draw(im).rounded_rectangle((0, 0, im.width-1, im.height-1),
                                         radius=radius * 4, fill=fill)
    return im.resize((side, side), Image.Resampling.LANCZOS)


def _rounded_button(root, style, name, normal, hover, p):
    # Keep one set of faces per palette, not one per control or theme switch.
    if not hasattr(root, "_clipfit_faces"):
        root._clipfit_faces = {}
    element = "ClipFit" + name + p.PAPER[1:]
    if element not in root._clipfit_faces:
        radius = round(7 * display_scale(root))
        images = [ImageTk.PhotoImage(_button_face(p.PAPER, fill, radius), master=root)
                  for fill in (normal, hover, p.LANE)]
        style.element_create(element, "image", images[0], ("disabled", images[2]),
                             ("pressed", images[1]), ("active", images[1]),
                             border=radius, padding=1, sticky="nsew")
        root._clipfit_faces[element] = images
    # Retain the clam focus, padding and label elements, replacing just the border.
    _, layout = style.layout("TButton")[0]
    style.layout(name + ".TButton", [(element, layout)])


def _palette(mode):
    return {key: pair[int(mode == "Dark")] for key, pair in _PAIRS.items()}


def colors(parent):
    """Return the same mutable palette to every widget in this interpreter."""
    root = parent._root()
    if not hasattr(root, "_clipfit_colors"):
        root._clipfit_colors = SimpleNamespace(**_palette("Light"))
    return root._clipfit_colors


def preference_path():
    if sys.platform == "win32":
        folder = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    else:
        folder = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(folder) / "ClipFit Free" / "theme.txt"


def read_mode():
    try:
        with preference_path().open(encoding="utf-8") as stream:
            mode = stream.read(32).strip()
        return mode if mode in MODES else "System"
    except (OSError, UnicodeError, RuntimeError):
        return "System"


def save_mode(mode):
    if mode not in MODES:
        raise ValueError("Choose System, Light or Dark.")
    pending = None
    try:
        path = preference_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix="theme-", delete=False) as stream:
            pending = Path(stream.name)
            stream.write(mode + "\n")
        pending.replace(path)
        return True
    except (OSError, RuntimeError):
        if pending is not None:
            try:
                pending.unlink(missing_ok=True)
            except OSError:
                pass
        return False


def system_theme():
    """Read the signed-in Windows user's app mode. Never change Windows settings."""
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
                value, kind = winreg.QueryValueEx(key, "AppsUseLightTheme")
            if kind == winreg.REG_DWORD and value == 0:
                return "Dark"
        except OSError:
            pass
    return "Light"


def _styles(root, p):
    s = ttk.Style(root)
    for name, bg, fg, hover in (
        ("Action", p.ACTION, "white", p.HOVER), ("Light", p.SOFT, p.INK, p.LAVENDER),
        ("White", p.PAPER, p.INK, p.SOFT), ("Tool", p.PAPER, p.INK, p.LAVENDER),
        ("Primary", p.ACTION, "white", p.HOVER), ("Secondary", p.SOFT, p.INK, p.LAVENDER),
        ("Tab", p.PAPER, p.MUTED, p.SOFT), ("Selected", p.LAVENDER, p.ACCENT, p.LAVENDER),
    ):
        style = name + ".TButton"
        try:
            _rounded_button(root, s, name, bg, hover, p)
        except tk.TclError:
            # Older Tk builds may not support all image element options.
            s.layout(style, s.layout("TButton"))
        compact = name in ("Primary", "Secondary", "Tool", "Tab", "Selected")
        padding = (2 if name in ("Tab", "Selected") else 6, 6) if compact else (10, 7)
        weight = "bold" if name in ("Action", "Primary", "Selected") else "normal"
        s.configure(style, padding=padding, font=("Segoe UI", 9 if compact else 10, weight),
                    background=bg, foreground=fg, bordercolor=bg, lightcolor=bg,
                    darkcolor=bg, focuscolor=fg)
        s.map(style, background=[("disabled", p.LANE), ("active", hover)],
              foreground=[("disabled", p.TICK)], focuscolor=[("focus", fg)])
    for name in ("TEntry", "TCombobox", "Header.TCombobox", "Bin.TCombobox"):
        s.configure(name, foreground=p.INK, background=p.SOFT, fieldbackground=p.PAPER,
                    insertcolor=p.INK, arrowcolor=p.ACCENT, bordercolor=p.BORDER,
                    lightcolor=p.PAPER, darkcolor=p.PAPER,
                    selectbackground=p.ACTION, selectforeground="white")
        s.map(name, fieldbackground=[("disabled", p.LANE), ("readonly", p.SOFT)],
              background=[("active", p.LAVENDER), ("readonly", p.SOFT)],
              foreground=[("disabled", p.TICK), ("readonly", p.INK)],
              selectbackground=[("readonly", p.SOFT)], selectforeground=[("readonly", p.INK)],
              bordercolor=[("focus", p.ACCENT)], lightcolor=[("focus", p.ACCENT)],
              darkcolor=[("focus", p.ACCENT)])
    s.configure("Vertical.TScrollbar", troughcolor=p.PAPER, background=p.LINE,
                arrowcolor=p.MUTED, bordercolor=p.PAPER, darkcolor=p.LINE, lightcolor=p.LINE)
    s.map("Vertical.TScrollbar", background=[("active", p.BORDER)])
    s.configure("Horizontal.TProgressbar", troughcolor=p.LINE, background=p.ACCENT,
                lightcolor=p.ACCENT, darkcolor=p.ACCENT)
    s.configure("Music.Horizontal.TScale", troughcolor=p.LINE, background=p.ACCENT,
                lightcolor=p.ACCENT, darkcolor=p.ACCENT, bordercolor=p.ACCENT)
    for key, value in _menu_colors(p).items():
        root.option_add("*Menu."+key, value)
    for key, value in _list_colors(p).items():
        root.option_add("*TCombobox*Listbox."+key, value)


def _menu_colors(p):
    return dict(background=p.PAPER, foreground=p.INK, activeBackground=p.LAVENDER,
                activeForeground=p.ACCENT, selectColor=p.ACCENT, disabledForeground=p.TICK)


def _list_colors(p):
    return dict(background=p.PAPER, foreground=p.INK, selectBackground=p.ACTION,
                selectForeground="white")


def _update_widget(widget, changes, p):
    if isinstance(widget, tk.Menu):
        widget.configure(**{k.lower(): v for k, v in _menu_colors(p).items()})
    elif isinstance(widget, ttk.Combobox):
        # Tk reuses its native Tcl popdown between clicks.
        popup = f"{widget}.popdown.f.l"
        if widget.tk.call("winfo", "exists", popup):
            for key, value in _list_colors(p).items():
                widget.tk.call(popup, "configure", "-"+key.lower(), value)
    elif not isinstance(widget, ttk.Widget) and not getattr(widget, "_clipfit_swatch", False):
        keys = ("background", "foreground", "activebackground", "activeforeground",
                "highlightbackground", "highlightcolor", "selectbackground",
                "selectforeground", "insertbackground")
        available = widget.keys()
        updates = {}
        for key in keys:
            if key in available:
                old = str(widget.cget(key))
                if old in changes:
                    updates[key] = changes[old]
        if isinstance(widget, tk.Button):
            updates["disabledforeground"] = p.TICK
        if updates:
            widget.configure(**updates)
    redraw = getattr(widget, "refresh_theme", None)
    if redraw:
        redraw()


class Appearance:
    """Apply a palette without rebuilding the project or touching its media."""
    def __init__(self, studio):
        self.studio = studio
        self.root = studio.root
        self.mode = read_mode()
        self.effective = None
        self._timer = None
        self.root.bind("<Destroy>", self._destroy, add="+")
        self.refresh()

    def _destroy(self, event):
        if event.widget is self.root and self._timer is not None:
            self.root.after_cancel(self._timer)
            self._timer = None

    def set(self, mode):
        if mode not in MODES:
            raise ValueError("Choose System, Light or Dark.")
        self.mode = mode
        self.refresh()
        return save_mode(mode)

    def refresh(self):
        if self._timer is not None:
            self.root.after_cancel(self._timer)
            self._timer = None
        if self.mode == "System" and sys.platform == "win32":
            self._timer = self.root.after(3000, self.refresh)
        mode = system_theme() if self.mode == "System" else self.mode
        if self.effective == mode:
            return
        p = colors(self.root)
        new = _palette(mode)
        changes = {getattr(p, key): value for key, value in new.items() if getattr(p, key) != value}
        vars(p).update(new)
        _styles(self.root, p)
        pending = [self.root]
        while pending:
            widget = pending.pop()
            if widget is self.studio.canvas:  # Video preview never follows text colors.
                continue
            pending.extend(widget.winfo_children())
            if changes or isinstance(widget, tk.Menu):
                _update_widget(widget, changes, p)
        if changes and hasattr(self.studio, "split_button"):
            from .icons import icon
            self.studio.scissors = icon("Split", True, round(16 * display_scale(self.root)), master=self.root)
            self.studio.split_button.configure(image=self.studio.scissors)
        self.effective = mode
