"""Extract edited audio or record a voice-over on the local Windows PC."""
from __future__ import annotations

import ctypes
import math
import os
from pathlib import Path
import tempfile
import time
import tkinter as tk
from tkinter import ttk
import uuid
import wave

from . import engine
from .timeline import stamp


def detach(clip, destination: Path, cancel=None) -> Path:
    """Save the selected source audio with the video trim and speed, without muting it."""
    engine._check_cancel(cancel)
    source = Path(clip['path']).resolve()
    path = Path(destination)
    path = path.parent.resolve() / path.name
    if path.suffix.lower() != '.wav' or not path.parent.is_dir():
        raise engine.ClipFitError("Choose a WAV file in an existing folder.")
    if os.path.lexists(path):
        raise engine.ClipFitError("Choose a new name. An existing file cannot be replaced.")
    details = engine._inspect(source)
    if details.audio is None:
        raise engine.ClipFitError("This video has no audio to detach.")
    try:
        start = float(clip.get("start", 0))
        end = float(clip.get("end", details.info.duration))
        speed = float(clip.get("speed", 1))
        if not (0 <= start < min(end, details.info.duration) and
                end <= details.info.duration + .001 and .5 <= speed <= 2):
            raise ValueError
    except (ValueError, TypeError, OverflowError) as exc:
        raise engine.ClipFitError("Check the clip start, end and speed.") from exc
    duration = (min(end, details.info.duration) - start) / speed
    if not math.isfinite(duration) or duration < .001:
        raise engine.ClipFitError("Select a longer section of the video.")
    # A stereo 48 kHz WAV has four bytes per sample frame. Stay within RIFF limits.
    if duration * 192000 >= 2**32 - 1024:
        raise engine.ClipFitError("The WAV file would be too large. Choose a shorter clip.")
    engine._check_cancel(cancel)
    try:
        with tempfile.TemporaryDirectory(prefix=".clipfit-sound-", dir=path.parent) as tmp:
            work = Path(tmp)
            target = work / 'audio.wav'
            engine._run([
                *engine._INPUT, '-ss', f'{start:.6f}', '-t', f'{end-start:.6f}', '-i', str(source),
                '-map', f'0:{details.audio}', '-vn', '-map_metadata', '-1', '-map_chapters', '-1',
                '-af', f'aresample=48000:async=1:first_pts=0,atempo={speed:.6f},apad',
                '-t', f'{duration:.6f}', '-c:a', 'pcm_s16le', '-ar', '48000', '-ac', '2', str(target)
            ], work, duration, lambda _: None, cancel)
            if abs(engine.probe_music(target)-duration) > .05:
                raise engine.ClipFitError("Could not extract the complete audio selection.")
            engine._check_cancel(cancel)
            engine._publish(target, path, False)
    except OSError as exc:
        raise engine.ClipFitError("Choose a new WAV name in a folder with space to save it.") from exc
    return path


class _Recorder:
    """MCI controls only this dialog's device. The input opens on Record."""
    def __init__(self):
        self.alias = 'cf' + uuid.uuid4().hex
        self.send = None

    def _command(self, command):
        if self.send(command, None, 0, None):
            raise engine.ClipFitError(
                "Can't access the microphone. Check the input device and Windows microphone permissions.")

    def start(self):
        if os.name != "nt":
            raise engine.ClipFitError("Voice recording requires a Windows microphone.")
        self.send = ctypes.WinDLL("winmm").mciSendStringW
        self.send.argtypes = (ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p)
        self.send.restype = ctypes.c_uint
        try:
            self._command(f'open new type waveaudio alias {self.alias}')
            self._command(f'set {self.alias} time format milliseconds')
            self._command(f'set {self.alias} format tag pcm channels 1 samplespersec 44100 '
                          'bitspersample 16 alignment 2 bytespersec 88200')
            self._command(f'record {self.alias}')
        except Exception:
            self.close()
            raise

    def save(self, path):
        try:
            self._command(f'stop {self.alias} wait')
            if '"' in str(path) or os.path.lexists(path):
                raise engine.ClipFitError("Choose a fresh local recording location.")
            self._command(f'save {self.alias} "{path}" wait')
        finally:
            self.close()

    def close(self):
        if self.send:
            self.send(f'close {self.alias} wait', None, 0, None)
            self.send = None


class VoiceDialog(tk.Toplevel):
    """Record and audition one take. The caller owns a take after applying it."""
    def __init__(self, parent, on_apply, folder: Path):
        from .ui import ACCENT, BG, BORDER, INK, MUTED, PAPER, label

        super().__init__(parent)
        self.withdraw()
        self.title("Record voice · ClipFit Free")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.transient(parent)
        self._apply, self.folder = on_apply, Path(folder).resolve()
        self._device = _Recorder()
        self._recording = False
        self._take = self._tick = None
        self._previews = False
        self._limit = 3600
        panel = tk.Frame(self, bg=PAPER, padx=18, pady=16, highlightthickness=1,
                         highlightbackground=BORDER)
        panel.pack(fill="both", expand=True, padx=14, pady=(14, 8))
        label(panel, "Record voice", 15, INK, True).pack(anchor="w")
        label(panel, "Use your default microphone. Audio stays on this PC.", 10, MUTED).pack(anchor="w")
        self.clock = label(panel, "00:00", 28, ACCENT, True)
        self.clock.pack(pady=(15, 2))
        self.notice = label(panel, "Ready to record", 10, MUTED, wraplength=394)
        self.notice.pack(pady=(0, 12))
        self.buttons = tk.Frame(panel, bg=PAPER)
        self.buttons.pack()
        self.toggle = ttk.Button(self.buttons, text="Record", command=self._toggle, style="Action.TButton")
        self.toggle.pack(side='left', padx=4)
        self.listen = ttk.Button(self.buttons, text="Preview", command=self._listen, style="Light.TButton")
        self.listen.pack(side='left', padx=4)
        footer = tk.Frame(self, bg=BG)
        footer.pack(fill='x', padx=14, pady=(0, 12))
        self.use = ttk.Button(footer, text="Use recording", command=self._commit, style="Action.TButton")
        self.use.pack(side='right')
        ttk.Button(footer, text="Cancel", command=self.destroy, style="Light.TButton").pack(side='right', padx=6)
        self._controls()
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.bind("<Escape>", lambda _: self.destroy())
        self.update_idletasks()
        w, h = max(454, self.winfo_reqwidth()), self.winfo_reqheight() + 22
        x = parent.winfo_rootx() + (parent.winfo_width()-w)//2
        y = parent.winfo_rooty() + (parent.winfo_height()-h)//2
        self.geometry(f"{w}x{h}+{max(0,x)}+{max(0,y)}")
        self.deiconify()
        self.grab_set()
        self.toggle.focus_set()

    def _controls(self):
        state = ["disabled"] if self._recording or not self._take else ["!disabled"]
        self.listen.state(state)
        self.use.state(state)
        self.toggle.configure(text="Stop" if self._recording else "Record again" if self._take else "Record")

    def _timer(self):
        self._tick = None
        if self._recording:
            elapsed = int(time.monotonic()-self._started)
            self.clock.configure(text=stamp(elapsed))
            if elapsed >= self._limit:
                self._toggle()
            else:
                self._tick = self.after(200, self._timer)

    def _stop_preview(self):
        if self._previews:
            import winsound
            try:
                winsound.PlaySound(None, 0)
            except RuntimeError:
                pass
            self._previews = False

    def _listen(self):
        if not self._take or self._recording:
            return
        try:
            import winsound
            winsound.PlaySound(str(self._take), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
            self._previews = True
        except (ImportError, RuntimeError, OSError):
            self.notice.configure(text="Check your speakers and try Preview again.")

    @staticmethod
    def _remove(path):
        if path:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    def _toggle(self):
        self._stop_preview()
        if not self._recording:
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
                self._device.start()
            except (OSError, engine.ClipFitError) as exc:
                self.notice.configure(text=str(exc))
                return
            self._recording = True
            self._started = time.monotonic()
            self.notice.configure(text="Recording · Stop when you finish")
            self._timer()
        else:
            if self._tick:
                self.after_cancel(self._tick)
                self._tick = None
            self._recording = False
            target = self.folder / f"Voice-{uuid.uuid4().hex[:12]}.wav"
            try:
                self._device.save(target)
                with wave.open(str(target), 'rb') as wav:
                    elapsed = wav.getnframes()/wav.getframerate()
                if elapsed < .1:
                    raise engine.ClipFitError("Record a longer take, then press Stop.")
                self._remove(self._take)
                self._take = target
                self.clock.configure(text=stamp(elapsed))
                self.notice.configure(text="Preview your voice or add it to the timeline.")
            except (engine.ClipFitError, OSError, EOFError, wave.Error, ZeroDivisionError) as exc:
                self._remove(target)
                self.notice.configure(text=(str(exc) if isinstance(exc, engine.ClipFitError)
                                            else "Could not save the recording. Check available space.")
                                      + (" Previous take kept." if self._take else ""))
        self._controls()

    def _commit(self):
        if self._take and not self._recording:
            self._stop_preview()
            take = self._take
            self._take = None
            self.destroy()
            self._apply(take)

    def destroy(self):
        if self._tick:
            self.after_cancel(self._tick)
            self._tick = None
        self._recording = False
        self._device.close()
        self._stop_preview()
        self._remove(self._take)
        self._take = None
        super().destroy()
