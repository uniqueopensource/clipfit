"""ClipFit Free's local Windows desktop interface."""

import math
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import engine
from .appearance import colors
from .timeline import TrimTimeline, stamp

BG = "#f4f5fa"
PAPER = "#ffffff"
INK = "#191b32"
MUTED = "#575e75"
BORDER = "#d6d9e5"
ACCENT = "#514dcc"
DARK = "#25263f"


def seconds(value):
    fields = value.strip().split(":")
    if not 1 <= len(fields) <= 3 or any(not part for part in fields):
        raise ValueError
    parts = [float(part) for part in fields]
    if any(not math.isfinite(p) or p < 0 for p in parts):
        raise ValueError
    if any(not p.is_integer() for p in parts[:-1]) or any(p >= 60 for p in parts[1:]):
        raise ValueError
    total = 0
    for part in parts:
        total = total * 60 + part
    return total


def open_video(path):
    if sys.platform == "win32":
        os.startfile(str(path))
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])


def label(parent, text="", size=10, color=None, bold=False, bg=None, **kwargs):
    p = colors(parent)
    return tk.Label(parent, text=text, font=("Segoe UI", size, "bold" if bold else "normal"),
                    bg=bg or p.PAPER, fg=color or p.INK, anchor="w", justify="left", **kwargs)


class ClipFitApp:
    def __init__(self, root):
        self.root = root
        self.source = self.info = self.result = None
        self.photo = self.cancel = None
        self.busy = self.closing = False
        self.generation = 0
        self.frame_request = self.frame_running = None
        self.frame_shown = None
        self.events = queue.SimpleQueue()
        self.preview_dirs = []
        self.limit = tk.StringVar(value="10")
        self.start = tk.StringVar(value="00:00")
        self.end = tk.StringVar()
        self.root.title("ClipFit Free")
        root.configure(bg=BG)
        root.geometry(f"880x{min(716, max(560, root.winfo_screenheight()-96))}")
        root.maxsize(8192, 8192)
        self.resize_job = None
        root.minsize(710, 560)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._styles()
        self._header()
        body = tk.Frame(root, bg=BG)
        body.pack(expand=True, fill="both", padx=24, pady=(19, 12))
        body.grid_columnconfigure(0, weight=5, uniform="main")
        body.grid_columnconfigure(1, weight=4, uniform="main")
        body.grid_rowconfigure(0, weight=1)
        left = self._card(body, 0)
        right = self._card(body, 1)
        self._source_card(left)
        self._settings_card(right)
        self._actions()
        for var in (self.limit, self.start, self.end):
            var.trace_add("write", self.refresh)
        root.bind("<Control-o>", lambda _: self.choose())
        root.bind("<Control-Return>", lambda _: self.run())
        root.bind("<Escape>", lambda _: self.stop())
        self.refresh()
        root.after(80, self.poll)

    def _styles(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        for name, background, fg, active in [
            ("Action", ACCENT, "white", "#413bb2"),
            ("Light", "#f4f4fc", INK, "#e6e5f8"),
            ("White", PAPER, MUTED, "#eeeff7"),
        ]:
            style.configure(name + ".TButton", background=background, foreground=fg,
                            bordercolor=background, lightcolor=background, darkcolor=background,
                            focuscolor=fg, focusthickness=1, padding=(11, 6),
                            font=("Segoe UI", 10, "bold" if name == "Action" else "normal"))
            style.map(name + ".TButton", background=[("disabled", "#eeeff4"), ("active", active)],
                      foreground=[("disabled", "#666d80")])
        style.configure("TEntry", fieldbackground=PAPER, foreground=INK, padding=(7, 5))
        style.configure("Horizontal.TProgressbar", troughcolor="#e3e4f0", background=ACCENT,
                        borderwidth=0, thickness=4, lightcolor=ACCENT, darkcolor=ACCENT)

    def _header(self):
        header = tk.Frame(self.root, bg=PAPER)
        header.pack(fill="x")
        header.columnconfigure(2, weight=1)
        base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent / "packaging"
        logo = base / "assets" / "Square150x150Logo.png"
        if logo.is_file():
            try:
                icon = tk.PhotoImage(file=str(logo))
                self.root.iconphoto(True, icon)
                self.brand_icon = icon.subsample(4)
                tk.Label(header, image=self.brand_icon, bg=PAPER).grid(row=0, column=0, padx=(24, 10), pady=12)
            except tk.TclError:
                pass
        label(header, "ClipFit Free", 18, bold=True).grid(row=0, column=1, padx=(6, 0), pady=12)
        label(header, "by UniqueOSS", 10, MUTED).grid(row=0, column=2, sticky="e", padx=24)
        tk.Frame(self.root, bg=BORDER, height=1).pack(fill="x")

    def _card(self, body, col):
        card = tk.Frame(body, bg=PAPER, highlightthickness=1, highlightbackground=BORDER, padx=16, pady=15)
        card.grid(row=0, column=col, sticky="nsew", padx=(0, 7) if col == 0 else (7, 0))
        return card

    def _source_card(self, card):
        top = tk.Frame(card, bg=PAPER)
        top.pack(fill="x", pady=(0, 10))
        label(top, "Your video", 14, bold=True).pack(side="left")
        self.browse = ttk.Button(top, text="Browse…", command=self.choose, style="Light.TButton")
        self.browse.pack(side="right")
        self.canvas = tk.Canvas(card, bg=DARK, height=95, width=200, highlightthickness=0, cursor="hand2")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self.resize_preview)
        self.canvas.bind("<Button-1>", lambda _: self.choose())
        self.can_drop = False
        try:
            self.root.drop_target_register("DND_Files")
            self.root.dnd_bind("<<Drop>>", self.drop)
            self.can_drop = True
        except (AttributeError, tk.TclError):
            pass
        self.file_label = label(card, "No video selected", bold=True)
        self.file_label.pack(fill="x", pady=(10, 0))
        self.file_details = label(card, "MP4, MOV, MKV and more", 9, MUTED)
        self.file_details.pack(fill="x")
        trim = tk.Frame(card, bg=PAPER)
        trim.pack(fill="x", pady=(8, 4))
        label(trim, "Trim timeline", 11, bold=True).pack(side="left")
        self.reset = ttk.Button(trim, text="Reset trim", width=9, command=self.reset_trim, style="White.TButton")
        self.reset.pack(side="right")
        self.timeline = TrimTimeline(card, self.trim_to, self.request_frame)
        self.timeline.pack(fill="x")
        self.timeline_hint = label(card, "Drag the ends to trim. Click the ruler to preview.", 9, MUTED)
        self.timeline_hint.pack(fill="x", pady=(2, 3))
        self.timeline.bind("<FocusIn>", lambda _: self.timeline_hint.configure(
            text="← → seek   ·   Shift for 1s   ·   I sets start   ·   O sets end"))
        self.timeline.bind("<FocusOut>", lambda _: self.timeline_hint.configure(
            text="Drag the ends to trim. Click the ruler to preview."))
        form = tk.Frame(card, bg=PAPER)
        form.pack(fill="x")
        form.columnconfigure((0, 1), weight=1, uniform="trim")
        self.trim_entries = []
        for col, (caption, var) in enumerate([("Start", self.start), ("End", self.end)]):
            label(form, caption, 9, MUTED).grid(row=0, column=col, sticky="w", padx=(0 if col == 0 else 7, 0))
            entry = ttk.Entry(form, textvariable=var, width=8, font=("Segoe UI", 10))
            entry.grid(row=1, column=col, sticky="ew", padx=(0, 7) if col == 0 else (7, 0))
            self.trim_entries.append(entry)
            entry.bind("<FocusOut>", lambda _, v=var: self.seek_input(v))
            entry.bind("<Return>", lambda _, v=var: self.seek_input(v))

    def _settings_card(self, card):
        label(card, "Export settings", 14, bold=True).pack(fill="x", pady=(2, 15))
        label(card, "Maximum file size", 10, bold=True).pack(fill="x", pady=(0, 5))
        row = tk.Frame(card, bg=PAPER)
        row.pack(fill="x")
        self.limit_entry = ttk.Entry(row, width=7, textvariable=self.limit, font=("Segoe UI", 17, "bold"))
        self.limit_entry.pack(side="left")
        label(row, "MB", 12, MUTED).pack(side="left", padx=9)
        presets = tk.Frame(card, bg=PAPER)
        presets.pack(fill="x", pady=(8, 12))
        self.presets = []
        for value in ("10", "25", "50"):
            button = ttk.Button(presets, text=f"{value} MB", width=6, style="Light.TButton",
                                command=lambda v=value: self.limit.set(v))
            button.pack(side="left", padx=(0, 5))
            self.presets.append(button)
        tk.Frame(card, bg=BORDER, height=1).pack(fill="x", pady=(3, 9))
        label(card, "Output format", 9, MUTED).pack(fill="x")
        label(card, "MP4 video", 11, bold=True).pack(fill="x", pady=(1, 9))
        self.estimate = label(card, "Choose a video to see the estimate.", 10, MUTED, wraplength=260)
        self.estimate.pack(fill="x")
        self.preview = ttk.Button(card, text="Preview quality", style="Light.TButton", command=lambda: self.run(True))
        self.preview.pack(anchor="w", pady=(9, 0))
        label(card, "Plays up to 5 seconds in your video player.", 9, MUTED,
              wraplength=260).pack(anchor="w", pady=(6, 0))
        label(card, "Processed on this PC", 9, MUTED).pack(side="bottom", anchor="w")

    def _actions(self):
        frame = tk.Frame(self.root, bg=BG)
        frame.pack(fill="x", padx=24, pady=(0, 14))
        row = tk.Frame(frame, bg=BG)
        row.pack(fill="x", pady=(0, 6))
        self.action = ttk.Button(row, text="Export MP4…", style="Action.TButton", command=self.run)
        self.action.pack(side="right")
        self.secondary = ttk.Button(row, style="Light.TButton", command=self.secondary_action)
        self.status = label(row, "Choose a video to get started.", 10, MUTED, bg=BG, wraplength=390)
        self.status.pack(side="left", fill="x", expand=True)
        self.progress = ttk.Progressbar(frame, maximum=100)
        self.progress.pack(fill="x")

    def draw(self):
        cv = self.canvas
        cv.delete("all")
        x, y = cv.winfo_width() / 2, cv.winfo_height() / 2
        if self.photo:
            h, w = self.photo.height(), self.photo.width()
            divisor = max(1, math.ceil(h / max(1, 2*y)), math.ceil(w / max(1, 2*x)))
            self.visible_photo = self.photo if divisor == 1 else self.photo.subsample(divisor)
            cv.create_image(x, y, image=self.visible_photo)
        if self.info:
            if not self.photo:
                cv.create_text(x, y, text="Loading frame…" if self.frame_running else "Frame unavailable",
                               fill="white", font=("Segoe UI", 10))
            if self.frame_request:
                time_text = stamp(self.frame_request[-1])
                seeking = self.frame_request != self.frame_shown
                tag = cv.create_text(12, 2*y-10, anchor="sw", text=("Seeking  " if seeking else "") + time_text,
                                     fill="white", font=("Segoe UI", 9, "bold"))
                a,b,c,d = cv.bbox(tag)
                bg = cv.create_rectangle(a-5,b-3,c+5,d+3, fill="#1c1e32", outline="")
                cv.tag_lower(bg, tag)
            return
        cv.create_rectangle(9, 9, 2*x-9, 2*y-9, outline="#595a79", dash=(4, 5))
        title = "Drop a video here" if self.can_drop else "Choose a video"
        if y < 56:
            cv.create_text(x, y, text=title, fill="white", font=("Segoe UI", 12, "bold"))
            return
        cv.create_oval(x-20, y-38, x+20, y+2, fill="#454466", width=0)
        cv.create_polygon(x-4,y-28,x-4,y-8,x+10,y-18, fill="#d7d5ff", width=0)
        cv.create_text(x,y+19,text=title,fill="white",font=("Segoe UI",12,"bold"))
        cv.create_text(x,y+40,text="or click to browse" if self.can_drop else "Click to browse files",
                       fill="#c2c3db",font=("Segoe UI",9))

    def choose(self):
        if not self.busy:
            selected = filedialog.askopenfilename(parent=self.root, title="Choose a video",
                filetypes=[("Video files", "*.mp4 *.mov *.mkv *.webm *.avi *.m4v *.mts *.m2ts *.mpg *.mpeg *.wmv"),
                           ("All files", "*")])
            if selected:
                self.load(Path(selected))

    def drop(self, event):
        if not self.busy:
            paths = self.root.tk.splitlist(event.data)
            if len(paths) == 1:
                self.load(Path(paths[0]))
            else:
                self.status.configure(text="Choose one video at a time.")
        return "copy"

    def load(self, path):
        if self.busy:
            return
        self.generation += 1
        number = self.generation
        self.info = self.photo = self.result = None
        self.frame_request = self.frame_shown = None
        self.timeline.set_clip(0.)
        self.source = path
        self.file_label.configure(text=path.name[:50])
        self.file_details.configure(text="Reading video…")
        self.status.configure(text="Reading video…")
        self.start.set("00:00")
        self.end.set("")
        self.progress["value"] = 0
        self.draw()
        self.refresh()

        def worker():
            try:
                info = engine.probe(path)
                self.events.put(("loaded", number, info))
            except Exception as exc:
                self.events.put(("load_error", number, str(exc)))
        threading.Thread(target=worker, daemon=True).start()

    def reset_trim(self):
        if self.info and not self.busy:
            self.start.set("00:00")
            self.end.set(stamp(self.info.duration))
            self.timeline.seek(0.)

    def trim_to(self, target, value):
        (self.start if target == "start" else self.end).set(stamp(value))

    def seek_input(self, variable):
        if self.info and not self.busy:
            try:
                a, b = self.trim_times()
            except ValueError:
                return
            self.timeline.seek(a if variable is self.start else b)

    def resize_preview(self, _event):
        self.draw()
        if self.resize_job:
            self.root.after_cancel(self.resize_job)
        self.resize_job = self.root.after(180, self.refit_preview)

    def refit_preview(self):
        self.resize_job = None
        if self.info and self.photo and not self.busy:
            self.request_frame(self.timeline.head)

    def request_frame(self, value):
        if not self.info:
            return
        ratio = self.info.width / self.info.height
        longest = min((self.canvas.winfo_width()-2) * max(1, 1/ratio),
                      (self.canvas.winfo_height()-2) * max(1, ratio))
        request = (self.generation, self.source, max(32, min(1280, int(longest))), round(value, 3))
        self.frame_request = request
        if request != self.frame_shown:
            self.draw()
        self.start_frame_worker()

    def start_frame_worker(self):
        request = self.frame_request
        if self.frame_running or not request or request == self.frame_shown:
            return
        self.frame_running = request
        def worker():
            try:
                data = engine.thumbnail(request[1], at=request[-1], width=request[2])
            except Exception:
                data = None
            self.events.put(("frame", request, data))
        threading.Thread(target=worker, daemon=True).start()

    def trim_times(self):
        a = seconds(self.start.get())
        text = self.end.get().strip()
        b = seconds(text) if text else self.info.duration
        if abs(b - self.info.duration) <= .001:
            b = self.info.duration
        if not 0 <= a < b <= self.info.duration:
            raise ValueError
        return a, b

    def settings(self):
        try:
            size = float(self.limit.get().strip())
            if not math.isfinite(size) or not 0 < size <= 100000:
                raise ValueError
            cap = int(size * 1_000_000)
            if cap < 1:
                raise ValueError
        except (ValueError, OverflowError):
            raise ValueError("Enter a maximum size between 0.000001 and 100,000 MB.") from None
        try:
            a, b = self.trim_times()
        except ValueError:
            raise ValueError("Enter a start and end within the video, in seconds or mm:ss.") from None
        return cap, a, b

    def refresh(self, *_):
        ready = bool(self.info and not self.busy)
        for widget in (self.browse, self.limit_entry, *self.presets):
            widget.state(["disabled"] if self.busy else ["!disabled"])
        for button, preset in zip(self.presets, ("10", "25", "50")):
            button.configure(style="Action.TButton" if self.limit.get().strip() == preset else "Light.TButton")
        for widget in self.trim_entries:
            widget.state(["!disabled"] if ready else ["disabled"])
        self.timeline.set_enabled(ready)
        self.reset.state(["!disabled"] if ready else ["disabled"])
        if self.info:
            try:
                self.timeline.set_selection(*self.trim_times())
            except ValueError:
                pass
        text = "Choose a video to see the estimate."
        if self.info:
            try:
                cap, a, b = self.settings()
                rate = cap * 8 / (b-a) / 1000
                if self.info.size_bytes <= cap and a == 0 and b == self.info.duration:
                    text = "The source file is already within your limit."
                elif rate < 350:
                    text = "This limit may reduce detail. Preview the result or shorten the clip."
                else:
                    text = f"Selected duration  {stamp(b-a)}\nMaximum output  {cap/1e6:g} MB"
            except ValueError as exc:
                text, ready = str(exc), False
        self.estimate.configure(text=text)
        for widget in (self.preview, self.action):
            widget.state(["!disabled"] if ready else ["disabled"])
        self.secondary.pack_forget()
        if self.busy or self.result:
            self.secondary.configure(text="Cancel" if self.busy else "Open video")
            self.secondary.pack(side="right", padx=7)

    def run(self, preview=False):
        if self.busy or not self.info:
            return
        try:
            cap, a, b = self.settings()
        except ValueError as exc:
            self.status.configure(text=str(exc))
            return
        if preview:
            temp = Path(tempfile.mkdtemp(prefix="clipfit-preview-"))
            self.preview_dirs.append(temp)
            out = temp / "Quality preview.mp4"
        else:
            selected = filedialog.asksaveasfilename(parent=self.root, title="Export compressed video",
                initialfile=self.source.stem + "-clipfit.mp4", defaultextension=".mp4",
                filetypes=[("MP4 video", "*.mp4")], confirmoverwrite=True)
            if not selected:
                return
            out = Path(selected)
        self.busy = True
        self.cancel = threading.Event()
        self.progress["value"] = 0
        self.status.configure(text="Creating quality preview…" if preview else "Exporting video…")
        self.refresh()
        source, cancel = self.source, self.cancel
        overwrite = out.exists()

        def worker():
            try:
                if preview:
                    from .preview import make_sample
                    make_sample(source, out, cap, start=a, end=b, cancel=cancel)
                    self.events.put(("preview", out))
                else:
                    result = engine.encode(source, out, cap, start=a, end=b, cancel=cancel,
                        overwrite=overwrite, progress=lambda frac: self.events.put(("progress", frac)))
                    self.events.put(("done", result))
            except engine.Cancelled:
                self.events.put(("cancelled",))
            except Exception as exc:
                self.events.put(("error", str(exc)))
        threading.Thread(target=worker, daemon=True).start()

    def stop(self):
        if self.cancel and self.busy:
            self.cancel.set()
            self.status.configure(text="Cancelling…")

    def secondary_action(self):
        if self.busy:
            self.stop()
        elif self.result:
            self.play(self.result)

    def play(self, path):
        try:
            open_video(path)
        except OSError as exc:
            messagebox.showerror("Cannot open video", str(exc), parent=self.root)

    def poll(self):
        for _ in range(300):
            try:
                msg = self.events.get_nowait()
            except queue.Empty:
                break
            kind = msg[0]
            if kind == "frame":
                _, request, data = msg
                self.frame_running = None
                if self.frame_request == request:
                    self.frame_shown = request
                    try:
                        self.photo = tk.PhotoImage(data=data, format="png") if data else None
                    except tk.TclError:
                        self.photo = None
                    self.draw()
                self.start_frame_worker()
            elif kind in ("load_error", "loaded"):
                if msg[1] != self.generation:
                    continue
                if kind == "loaded":
                    self.info = msg[2]
                    self.timeline.set_clip(self.info.duration)
                    self.end.set(stamp(self.info.duration))
                    self.file_details.configure(text=f"{self.info.width} × {self.info.height}   ·   {self.info.size_bytes/1e6:.2f} MB   ·   {stamp(self.info.duration)}")
                    self.request_frame(0.)
                    self.status.configure(text="Ready to export.")
                    self.refresh()
                else:
                    self.file_details.configure(text="Video unavailable")
                    self.status.configure(text="Choose another video.")
                    messagebox.showerror("Cannot read video", msg[2], parent=self.root)
            elif kind == "progress":
                value = max(0, min(100, msg[1]*100))
                self.progress["value"] = value
                if not self.cancel.is_set():
                    self.status.configure(text=f"Exporting video… {int(value)}%")
            else:
                self.busy = False
                self.cancel = None
                if self.closing:
                    self.close()
                    return
                if kind == "done":
                    result = msg[1]
                    self.result = result.path
                    self.progress["value"] = 100
                    prefix = "Saved without re-encoding" if result.passthrough else "Saved MP4"
                    self.status.configure(text=f"{prefix}  ·  {result.size_bytes/1e6:.2f} MB  ·  {Path(result.path).name}")
                elif kind == "preview":
                    self.status.configure(text="Quality sample ready. Review it in your video player.")
                    self.play(msg[1])
                elif kind == "cancelled":
                    self.status.configure(text="Cancelled.")
                    self.progress["value"] = 0
                elif kind == "error":
                    self.status.configure(text="Export could not finish.")
                    self.progress["value"] = 0
                    messagebox.showerror("ClipFit Free", msg[1], parent=self.root)
                self.refresh()
        self.root.after(80, self.poll)

    def close(self):
        if self.busy:
            if not self.closing and messagebox.askyesno("Close ClipFit Free",
                    "Cancel the current task and close ClipFit Free?", parent=self.root):
                self.closing = True
                self.stop()
            return
        for folder in self.preview_dirs:
            shutil.rmtree(folder, ignore_errors=True)
        self.root.destroy()


def main(initial_path=None):
    try:
        from tkinterdnd2 import TkinterDnD
        root = TkinterDnD.Tk()
    except (ImportError, RuntimeError):
        root = tk.Tk()
    app = ClipFitApp(root)
    if initial_path is not None:
        root.after_idle(lambda: app.load(Path(initial_path)))
    root.mainloop()
