"""Bounded, local preview playback for the Tk editor."""
from __future__ import annotations

import ctypes
from collections import deque
from contextlib import contextmanager
import math
import os
from pathlib import Path
import queue
import subprocess
import threading
import time
import tkinter as tk

from . import engine


_FPS = 20
_HZ = 48000
_CHUNK = _HZ // 25 * 4  # 40 ms of stereo, signed 16-bit PCM


class _Format(ctypes.Structure):
    """Windows WAVEFORMATEX for uncompressed PCM."""
    _pack_ = 1
    _fields_ = [("tag", ctypes.c_uint16), ("channels", ctypes.c_uint16),
                ("rate", ctypes.c_uint32), ("bytes_per_second", ctypes.c_uint32),
                ("align", ctypes.c_uint16), ("bits", ctypes.c_uint16),
                ("extra", ctypes.c_uint16)]


class _Buffer(ctypes.Structure):
    """Windows WAVEHDR. Pointer-sized members differ on x86 and x64."""
    _fields_ = [("data", ctypes.c_void_p), ("length", ctypes.c_uint32),
                ("recorded", ctypes.c_uint32), ("user", ctypes.c_size_t),
                ("flags", ctypes.c_uint32), ("loops", ctypes.c_uint32),
                ("next", ctypes.c_void_p), ("reserved", ctypes.c_size_t)]


class _AudioOut:
    """Keep a small number of PCM buffers alive while Windows plays them."""
    def __init__(self):
        dll = ctypes.WinDLL("winmm")
        ptr = ctypes.c_void_p
        uint = ctypes.c_uint

        def function(name, *args):
            fn = getattr(dll, "waveOut" + name)
            fn.argtypes = args
            fn.restype = uint
            return fn

        self.handle = ptr()
        self.buffers = deque()
        self.pause = function("Pause", ptr)
        self.restart = function("Restart", ptr)
        self.reset = function("Reset", ptr)
        self.close = function("Close", ptr)
        self.prepare = function("PrepareHeader", ptr, ctypes.POINTER(_Buffer), uint)
        self.unprepare = function("UnprepareHeader", ptr, ctypes.POINTER(_Buffer), uint)
        self.write = function("Write", ptr, ctypes.POINTER(_Buffer), uint)
        open_device = function("Open", ctypes.POINTER(ptr), uint, ctypes.POINTER(_Format),
                               ctypes.c_size_t, ctypes.c_size_t, uint)
        fmt = _Format(1, 2, _HZ, _HZ * 4, 4, 16, 0)
        if open_device(ctypes.byref(self.handle), 0xffffffff, ctypes.byref(fmt), 0, 0, 0):
            raise OSError("Windows has no available sound output.")

    def drain(self, stop, limit=0):
        while len(self.buffers) > limit:
            header, _ = self.buffers[0]
            if header.flags & 1:  # WHDR_DONE
                self.unprepare(self.handle, ctypes.byref(header), ctypes.sizeof(header))
                self.buffers.popleft()
            elif stop.wait(.005):
                return

    def submit(self, data, stop):
        self.drain(stop, 3)
        if stop.is_set():
            return
        pcm = ctypes.create_string_buffer(data)
        header = _Buffer(ctypes.addressof(pcm), len(data))
        args = self.handle, ctypes.byref(header), ctypes.sizeof(header)
        if self.prepare(*args):
            raise OSError("Could not prepare a sound buffer.")
        self.buffers.append((header, pcm))
        if self.write(*args):
            raise OSError("Could not play the sound buffer.")

    def shutdown(self):
        self.reset(self.handle)
        for header, _ in self.buffers:
            self.unprepare(self.handle, ctypes.byref(header), ctypes.sizeof(header))
        self.close(self.handle)
        self.buffers.clear()


class _Session:
    """Each play request owns its pipes, queue and clock. No Tk calls on workers."""
    def __init__(self, path, start, end, width, height, fps=_FPS):
        self.path, self.start, self.duration = path, start, end - start
        self.width, self.height = width, height
        self.fps = fps
        self.stop = threading.Event()
        self.sound_ready = threading.Event()
        self.started = threading.Event()
        self.lock = threading.Lock()
        self.processes = set()
        self.frames = queue.Queue(maxsize=4)
        self.clock = self.paused_at = self.device = None
        self.index = 0
        self.last_frame = time.monotonic()
        self.eof = False

    @contextmanager
    def pipe(self, args, *, video=False):
        cmd = [engine.tool_path("ffmpeg"), "-nostdin", "-v", "error", "-threads", "2",
               "-filter_threads", "2", *engine._INPUT, *engine._seek(self.start, keyframe=video),
               "-i", str(self.path), "-t", f"{self.duration:.6f}", *args, "pipe:1"]
        with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, creationflags=engine._NO_WINDOW) as proc:
            try:
                with self.lock:
                    if self.stop.is_set():
                        raise InterruptedError
                    self.processes.add(proc)
                yield proc.stdout
                if not self.stop.is_set() and proc.wait(timeout=5):
                    raise OSError("Decoder stopped.")
            finally:
                with self.lock:
                    self.processes.discard(proc)
                if proc.poll() is None:
                    proc.kill()

    def cancel(self):
        self.stop.set()
        self.started.set()
        with self.lock:
            for proc in self.processes:
                try:
                    proc.kill()
                except OSError:
                    pass

    def pause_audio(self, paused):
        # Serialize handle access with the audio worker releasing the device.
        with self.lock:
            if self.device is None:
                return True
            command = self.device.pause if paused else self.device.restart
            return command(self.device.handle) == 0

    def sound(self, stream):
        args = ["-map", f"0:{stream}", "-vn", "-af", f"aresample={_HZ}:async=1:first_pts=0",
                "-ac", "2", "-ar", str(_HZ), "-f", "s16le"]
        try:
            with self.pipe(args) as pipe:
                chunk = pipe.read(_CHUNK)
                if not chunk or self.stop.is_set():
                    return
                device = _AudioOut()
                try:
                    with self.lock:
                        self.device = device
                    self.sound_ready.set()
                    self.started.wait()
                    while chunk and not self.stop.is_set():
                        device.submit(chunk, self.stop)
                        chunk = pipe.read(_CHUNK)
                    device.drain(self.stop)
                finally:
                    with self.lock:
                        self.device = None
                    device.shutdown()
        except (OSError, subprocess.SubprocessError, engine.ClipFitError):
            # Silent playback remains available without a Windows audio device.
            pass
        finally:
            self.sound_ready.set()

    def send(self, item):
        while not self.stop.is_set():
            try:
                self.frames.put(item, timeout=.05)
                return
            except queue.Full:
                pass

    def decode(self):
        try:
            details = engine._inspect(self.path)
            if self.stop.is_set():
                return
            if os.name == "nt" and details.audio is not None:
                threading.Thread(target=self.sound, args=(details.audio,), daemon=True).start()
            else:
                self.sound_ready.set()
            w, h = self.width, self.height
            scale = (f"fps={self.fps}:start_time=0:round=up:eof_action=pass,"
                     f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=fast_bilinear,"
                     f"format=rgb24,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=0x191b32")
            args = ["-map", f"0:{details.video}", "-an", "-vf", scale,
                    "-threads:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo"]
            with self.pipe(args, video=True) as pipe:
                while not self.stop.is_set():
                    frame = pipe.read(w * h * 3)
                    if not frame:
                        break
                    if len(frame) != w * h * 3:
                        raise OSError("Incomplete frame.")
                    self.send(frame)
            self.send(None)
        except (OSError, subprocess.SubprocessError, engine.ClipFitError):
            self.sound_ready.set()
            self.send("Could not play this clip. Try a different point or video.")


class Player:
    """Start and stop on the Tk thread. Frame times are absolute file seconds."""
    def __init__(self, root, on_frame, on_end, on_error):
        self.root = root
        self.on_frame, self.on_end, self.on_error = on_frame, on_end, on_error
        self._session = self._timer = self._image = None
        root.bind("<Destroy>", self._destroy, add="+")

    def _destroy(self, event):
        if event.widget == self.root:
            self.stop()

    @property
    def playing(self):
        return self._session is not None and self._session.paused_at is None

    def pause(self):
        """Freeze picture and sound. Release idle decoders after a short pause."""
        if not self.playing:
            return
        session = self._session
        if session.clock is None or not session.pause_audio(True):
            # Startup, or a device without native pause: resume by seeking.
            self.stop()
            return
        session.paused_at = time.monotonic()
        if self._timer:
            self.root.after_cancel(self._timer)
        self._timer = self.root.after(15000, self._expire, session, session.paused_at)

    def _expire(self, session, paused_at):
        if self._session is session and session.paused_at == paused_at:
            self._timer = None
            self.stop()

    def _resume(self, path, start, end, width, height, fps):
        session = self._session
        if session is None or session.paused_at is None:
            return False
        displayed = session.start + (session.index - 1) / session.fps
        if (session.path != path or fps != session.fps or (width, height) != (session.width, session.height)
                or not math.isclose(start, displayed, rel_tol=0, abs_tol=1e-6)
                or not math.isclose(end, session.start + session.duration, rel_tol=0, abs_tol=1e-6)
                or not session.pause_audio(False)):
            return False
        # Neither the A/V clock nor the frame-stall watchdog includes paused time.
        delay = time.monotonic() - session.paused_at
        session.clock += delay
        session.last_frame += delay
        session.paused_at = None
        self.root.after_cancel(self._timer)
        self._timer = self.root.after(1, self._tick, session)
        return True

    def play(self, path: Path, start: float, end: float, width: int, height: int, *, fps=_FPS):
        if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end):
            self.stop()
            self.on_error("Select a valid playback range.")
            return
        path = Path(path).resolve()
        width = max(2, min(1920, int(width)))
        height = max(2, min(1920, int(height)))
        fps = fps if fps in (20,24,30) else _FPS
        if self._resume(path, start, end, width, height, fps):
            return
        self.stop()
        session = _Session(path, start, end, width, height, fps)
        self._session = session
        threading.Thread(target=session.decode, daemon=True).start()
        self._timer = self.root.after(8, self._tick, session)

    def stop(self):
        session, self._session = self._session, None
        if session:
            session.cancel()
        if self._timer:
            self.root.after_cancel(self._timer)
            self._timer = None

    def _tick(self, session):
        if self._session is not session or not self.playing:
            return
        self._timer = None
        now = time.monotonic()
        elapsed = now - session.clock if session.clock is not None else 0
        if elapsed >= session.duration:
            self.stop()
            self.on_end()
            return
        if not session.eof and now - session.last_frame > 20:
            self.stop()
            self.on_error("Playback took too long. Try another video.")
            return
        frame = None
        # On a busy PC, display the newest due frame instead of building a backlog.
        while not session.eof and session.sound_ready.is_set() and session.index <= elapsed * session.fps:
            try:
                item = session.frames.get_nowait()
            except queue.Empty:
                break
            if item is None and session.index:
                session.eof = True
                break
            if not isinstance(item, bytes):
                self.stop()
                self.on_error(item or "No frames were available in that selection.")
                return
            frame = item
            session.index += 1
        if frame is not None:
            header = f"P6\n{session.width} {session.height}\n255\n".encode("ascii")
            try:
                self._image = tk.PhotoImage(master=self.root, data=header + frame, format="PPM")
            except tk.TclError:
                self.stop()
                self.on_error("Could not display the preview frame.")
                return
            session.last_frame = time.monotonic()
            if session.clock is None:
                session.clock = session.last_frame
                session.started.set()
            self.on_frame(self._image, session.start + (session.index - 1) / session.fps)
        if self._session is session and self.playing:
            self._timer = self.root.after(10, self._tick, session)
