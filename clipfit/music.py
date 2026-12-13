"""Local soundtrack selection, trimming and volume controls."""
import queue
import shutil
import subprocess
import tempfile
import threading
import tkinter as tk
import wave
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import engine
from .appearance import colors
from .timeline import TrimTimeline, stamp


def _listen(source, start, length, volume):
    """Render only the requested music excerpt in memory, even if the dialog closes."""
    try:
        result = subprocess.run(
            [engine.tool_path("ffmpeg"), "-nostdin", "-v", "error",
             "-protocol_whitelist", "file", "-format_whitelist", "mp3,wav,mov,flac,ogg,aac",
             "-ss", f"{start:.6f}", "-i", str(source), "-t", f"{length:.6f}",
             "-map", "0:a:0", "-vn", "-af", f"volume={volume:.3f}",
             "-ar", "44100", "-ac", "2", "-map_metadata", "-1",
             "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise engine.ClipFitError("Could not prepare this music sample. Try a different track.") from exc
    if result.returncode or len(result.stdout) <= 80:
        raise engine.ClipFitError("Could not preview this range. Try a longer selection.")
    return result.stdout


class MusicDialog(tk.Toplevel):
    def __init__(self, parent, settings, video_duration, on_apply, play, preview_dirs):
        from .ui import label

        super().__init__(parent)
        self.colors = colors(parent)
        self.withdraw()
        self.title("Music and sound · ClipFit Free")
        self.transient(parent)
        self.resizable(False, False)
        self.configure(bg=self.colors.BG)
        self.on_apply, self.play, self.preview_dirs = on_apply, play, preview_dirs
        self.video_duration = video_duration
        self.source = None
        self.duration = 0.
        self.pending = None
        self.poll_id = None
        self.events = queue.SimpleQueue()
        self.original = tk.DoubleVar(self, 100 * settings.get("original_volume", 1.))
        self.music = tk.DoubleVar(self, 100 * settings.get("music_volume", .5))
        self.previous_level = self.original.get() or 100.
        self.start, self.end = tk.StringVar(self), tk.StringVar(self)

        def button(frame, caption, command, style="Light"):
            return ttk.Button(frame, text=caption, style=style + ".TButton", command=command)

        card = tk.Frame(self, bg=self.colors.PAPER, padx=16, pady=12, highlightthickness=1,
                        highlightbackground=self.colors.BORDER)
        card.pack(fill="both", expand=True, padx=14, pady=(14, 10))
        head = tk.Frame(card, bg=self.colors.PAPER)
        head.pack(fill="x")
        label(head, "Music and sound", 15, self.colors.INK, True).pack(side="left")
        self.browse = button(head, "Import music…", self.choose)
        self.browse.pack(side="right")
        self.clear_button = button(head, "Remove", self.clear, "White")
        self.clear_button.pack(side="right", padx=6)
        self.filename = label(card, "MP3, WAV, M4A, FLAC, OGG or AAC", 10, self.colors.MUTED, width=1)
        self.filename.pack(fill="x", pady=(6, 8))

        trim = tk.Frame(card, bg=self.colors.PAPER)
        trim.pack(fill="x")
        label(trim, "Trim music", 11, bold=True).pack(side="left")
        self.position = label(trim, "00:00", 10, self.colors.ACCENT, True)
        self.position.pack(side="left", padx=12)
        self.reset_button = button(trim, "Reset trim", self.reset, "White")
        self.reset_button.pack(side="right")
        self.timeline = TrimTimeline(card, self.trim_to, self.seek)
        self.timeline.pack(fill="x", pady=(2, 7))
        form = tk.Frame(card, bg=self.colors.PAPER)
        form.pack(fill="x")
        form.columnconfigure((0, 1), weight=1, uniform="fields")
        self.entries = []
        for col, (text, var) in enumerate((("Start", self.start), ("End", self.end))):
            label(form, text, 9, self.colors.MUTED).grid(row=0, column=col, sticky="w")
            field = ttk.Entry(form, width=11, textvariable=var, font=("Segoe UI", 10))
            field.grid(row=1, column=col, sticky="ew", padx=(0, 10))
            field.bind("<FocusOut>", lambda _, index=col: self.seek_entry(index))
            field.bind("<Return>", lambda _, index=col: self.seek_entry(index))
            self.entries.append(field)
        self.preview_button = button(form, "Preview music", self.preview)
        self.preview_button.grid(row=1, column=2)
        self.info = label(card, size=9, color=self.colors.MUTED, width=1)
        self.info.pack(fill="x", pady=(6, 9))

        tk.Frame(card, bg=self.colors.BORDER, height=1).pack(fill="x")
        mix = tk.Frame(card, bg=self.colors.PAPER)
        mix.pack(fill="x", pady=(6, 0))
        mix.columnconfigure(1, weight=1)
        ttk.Style(self).configure("Music.Horizontal.TScale", troughcolor=self.colors.LINE,
                                  background=self.colors.ACCENT, bordercolor=self.colors.ACCENT, lightcolor=self.colors.ACCENT,
                                  darkcolor=self.colors.ACCENT)
        for row, (text, var) in enumerate((("Original sound", self.original), ("Music", self.music))):
            label(mix, text, bold=True).grid(row=row, column=0, sticky="w", pady=6)
            scale = ttk.Scale(mix, from_=0, to=100, variable=var,
                              style="Music.Horizontal.TScale", length=160)
            scale.grid(row=row, column=1, sticky="ew", padx=(12, 8))
            level = label(mix, width=5, color=self.colors.MUTED)
            level.grid(row=row, column=2)
            var.trace_add("write", lambda *_, v=var, view=level: view.configure(text=f"{v.get():.0f}%"))
            var.set(var.get())
        self.music_slider = scale
        self.mute = button(mix, "Mute original", self.toggle_mute)
        self.mute.grid(row=0, column=3, sticky="ew", padx=(8, 0))
        label(mix, "Video  " + stamp(video_duration), 9, self.colors.MUTED).grid(row=1, column=3, padx=(8, 0))
        footer = tk.Frame(self, bg=self.colors.BG)
        footer.pack(fill="x", padx=14, pady=(0, 12))
        self.apply_button = button(footer, "Apply", self.apply, "Action")
        self.apply_button.pack(side="right")
        button(footer, "Cancel", self.destroy).pack(side="right", padx=8)
        self.status = label(footer, size=9, color=self.colors.MUTED, bg=self.colors.BG, width=1)
        self.status.pack(side="left", expand=True, fill="x")
        for var in (self.start, self.end, self.original, self.music):
            var.trace_add("write", self.refresh)
        self.bind("<Escape>", lambda _: self.destroy())
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.refresh()
        self.update_idletasks()
        width = max(558, self.winfo_reqwidth())
        height = self.winfo_reqheight()
        x = parent.winfo_rootx() + (parent.winfo_width() - width) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - height) // 2
        self.geometry(f"{width}x{height}+{max(0, x)}+{max(0, y)}")
        self.deiconify()
        self.grab_set()
        self.browse.focus_set()
        if settings.get("music"):
            self.load(Path(settings["music"]), settings.get("music_start", 0.), settings.get("music_end"))

    def choose(self):
        selected = filedialog.askopenfilename(
            parent=self, title="Import music",
            filetypes=[("Music files", "*.mp3 *.wav *.m4a *.flac *.ogg *.aac")])
        if selected:
            self.load(Path(selected))

    def load(self, path, start=0., end=None):
        def probe():
            return path, engine.probe_music(path), start, end
        self._work("Reading music…", probe, self._loaded)

    def _loaded(self, result):
        self.source, self.duration, start, end = result
        self.filename.configure(text=f"{stamp(self.duration)}   ·   {self.source.name}")
        self.timeline.set_clip(self.duration)
        end = min(end, self.duration) if end is not None else self.duration
        if not 0 <= start < end:
            start, end = 0., self.duration
        self.start.set(stamp(start))
        self.end.set(stamp(end))
        self.timeline.seek(start)

    def clear(self):
        self.source, self.duration = None, 0.
        self.timeline.set_clip(0.)
        self.position.configure(text="00:00")
        self.filename.configure(text="MP3, WAV, M4A, FLAC, OGG or AAC")
        self.start.set("")
        self.end.set("")

    def reset(self):
        self.start.set("00:00")
        self.end.set(stamp(self.duration))
        self.timeline.seek(0.)

    def times(self):
        from .ui import seconds
        start, end = seconds(self.start.get()), seconds(self.end.get())
        if abs(end - self.duration) <= .00051:
            end = self.duration
        if not 0 <= start < end <= self.duration:
            raise ValueError
        return start, end

    def trim_to(self, target, value):
        (self.start if target == "start" else self.end).set(stamp(value))

    def seek_entry(self, index):
        if self.source:
            try:
                self.timeline.seek(self.times()[index])
            except ValueError:
                pass

    def seek(self, value):
        self.position.configure(text=stamp(value))

    def toggle_mute(self):
        if self.original.get() > 0:
            self.previous_level = self.original.get()
            self.original.set(0.)
        else:
            self.original.set(self.previous_level)

    def refresh(self, *_):
        ready = self.pending is None
        track = ready and self.source is not None
        valid = True
        self.mute.configure(text="Mute original" if self.original.get() else "Restore audio")
        self.timeline.set_enabled(track)
        for widget in (*self.entries, self.reset_button, self.clear_button, self.music_slider):
            widget.state(["!disabled"] if track else ["disabled"])
        self.browse.state(["!disabled"] if ready else ["disabled"])
        tip = "Import a song or adjust the original video sound."
        if self.source:
            try:
                start, end = self.times()
                self.timeline.set_selection(start, end)
                used = min(end-start, self.video_duration)
                tip = f"Selected {stamp(used)}. After applying, drag the music track to move it."
                if not self.music.get():
                    tip = "Music is muted. Increase its volume to listen."
            except ValueError:
                valid = False
                tip = "Enter times within the track. The end must be after the start."
        self.info.configure(text=tip, fg=self.colors.MUTED if valid else self.colors.ERROR)
        self.preview_button.state(["!disabled"] if valid and track and self.music.get() else ["disabled"])
        self.apply_button.state(["!disabled"] if valid and ready else ["disabled"])
        silent = not self.original.get() and not (self.source and self.music.get())
        self.status.configure(text=self.pending or ("All sound is muted." if silent else "Changes apply to this project."))

    def preview(self):
        start, end = self.times()
        end = min(end, start + self.video_duration)
        if start <= self.timeline.head < end - .1:
            start = self.timeline.head
        path, volume = self.source, self.music.get() / 100
        self._work("Preparing music sample…", lambda: _listen(path, start, min(10., end-start), volume),
                   self._play_sample)

    def _play_sample(self, audio):
        folder = Path(tempfile.mkdtemp(prefix="clipfit-music-"))
        self.preview_dirs.append(folder)
        sample = folder / "Music preview.wav"
        try:
            # FFmpeg cannot seek back to patch a WAV header on a pipe.
            with wave.open(str(sample), "wb") as wav:
                wav.setnchannels(2)
                wav.setsampwidth(2)
                wav.setframerate(44100)
                wav.writeframes(audio)
            self.play(sample)
        except OSError:
            shutil.rmtree(folder, ignore_errors=True)
            raise

    def _work(self, message, task, done):
        if self.pending:
            return
        self.pending = message
        self.refresh()

        def worker():
            try:
                self.events.put((done, task()))
            except Exception as exc:
                self.events.put((None, str(exc)))

        threading.Thread(target=worker, daemon=True).start()
        self.poll_id = self.after(50, self._poll)

    def _poll(self):
        self.poll_id = None
        try:
            done, result = self.events.get_nowait()
        except queue.Empty:
            self.poll_id = self.after(50, self._poll)
            return
        self.pending = None
        try:
            if done:
                done(result)
            else:
                messagebox.showerror("Music unavailable", result, parent=self)
        except OSError as exc:
            messagebox.showerror("Cannot open music", str(exc), parent=self)
        self.refresh()

    def apply(self):
        if self.pending:
            return
        try:
            start, end = self.times() if self.source else (0., None)
        except ValueError:
            return
        settings = dict(music=self.source, music_start=start, music_end=end,
                        original_volume=self.original.get()/100, music_volume=self.music.get()/100)
        self.destroy()
        self.on_apply(settings)

    def destroy(self):
        if self.poll_id is not None:
            self.after_cancel(self.poll_id)
        super().destroy()
