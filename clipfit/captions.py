"""Local SRT/WebVTT captions and optional Windows desktop dictation."""
from __future__ import annotations

import html
import json
import math
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from . import engine

_MAX_BYTES = 2_000_000
_MAX_CUES = 1000
_MAX_TEXT = 200
_TIMESTAMP = r"(?:(?:\d{1,5}):)?[0-5]?\d:[0-5]\d[.,]\d{1,3}"
_TIMING = re.compile(rf"^({_TIMESTAMP})\s*-->\s*({_TIMESTAMP})(?:\s+.*)?$")
_TAGS = re.compile(r"</?(?:i|u|b|c|v|ruby|rt|lang|font)(?:[.\s][^>]*)?>|<" +
                   _TIMESTAMP + r">|\{\\[^}]*\}", re.I)
_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ufeff]")
_UNAVAILABLE = ("Auto captions need an installed Windows desktop speech recognizer. "
                "Check your Windows speech language pack or import SRT or VTT captions.")


def _text(value):
    text = _CONTROLS.sub("", str(value))
    return " ".join(text.split())


def _time(token):
    fields = token.replace(",", ".").split(":")
    return (int(fields[0]) * 3600 if len(fields) == 3 else 0) + int(fields[-2])*60 + float(fields[-1])


def _append(result, text, start, end):
    if not text or end <= start:
        return
    if len(text) > _MAX_TEXT:
        raise engine.ClipFitError(f"Shorten caption {len(result)+1} to {_MAX_TEXT} characters or fewer.")
    if len(result) >= _MAX_CUES:
        raise engine.ClipFitError(f"Use a smaller subtitle file with up to {_MAX_CUES} captions.")
    result.append(dict(text=text, start=start, end=end, position="Bottom", color="#ffffff", size=32))


def read_captions(path, duration):
    """Read text cues with optional identifiers, strip markup and clip to the video."""
    path = Path(path)
    if path.suffix.lower() not in (".srt", ".vtt"):
        raise engine.ClipFitError("Choose an SRT or WebVTT (.vtt) file.")
    if not math.isfinite(duration) or duration <= 0:
        raise engine.ClipFitError("Load a video before importing captions.")
    try:
        with path.open("rb") as source:
            data = source.read(_MAX_BYTES+1)
        if len(data) > _MAX_BYTES:
            raise engine.ClipFitError("Choose a subtitle file up to 2 MB.")
        raw = data.decode("utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise engine.ClipFitError("Could not read the subtitles. Try saving them as UTF-8.") from exc

    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    result = []
    for block in re.split(r"\n[ \t]*\n+", raw.strip()):
        lines = [s.strip() for s in block.split("\n") if s.strip()]
        if not lines or lines[0].split()[0].upper() in {"WEBVTT", "NOTE", "STYLE", "REGION"}:
            continue
        if "-->" not in lines[0]:
            lines.pop(0)  # numeric SRT index or WebVTT cue identifier
        timing = _TIMING.fullmatch(lines[0]) if lines else None
        if not timing:
            raise engine.ClipFitError(f"Check the subtitle times near caption {len(result)+1}.")
        start, end = map(_time, timing.groups())
        if start >= end:
            raise engine.ClipFitError("Each subtitle must end after its start time.")
        if start < duration:
            text = _text(html.unescape(_TAGS.sub("", " ".join(lines[1:]))))
            _append(result, text, start, min(end, duration))
    if not result:
        raise engine.ClipFitError("No captions were found inside this video’s time range.")
    return sorted(result, key=lambda cue: cue["start"])


def _stamp(milliseconds):
    minutes, ms = divmod(milliseconds, 60_000)
    hours, minutes = divmod(minutes, 60)
    seconds, ms = divmod(ms, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{ms:03d}"


def write_captions(path, overlays):
    """Write a UTF-8 transcript or timed SubRip file, replacing only after success."""
    path = Path(path)
    if path.suffix.lower() not in (".srt", ".txt"):
        raise engine.ClipFitError("Save captions as an SRT or TXT file.")
    rows = []
    for overlay in overlays:
        text = _text(overlay.get("text", ""))
        if not text:
            continue
        try:
            start, end = float(overlay["start"]), float(overlay["end"])
            if not (0 <= start < end and math.isfinite(end)):
                raise ValueError
            a, b = round(start*1000), round(end*1000)
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
            raise engine.ClipFitError("Check caption start and end times before saving.") from exc
        rows.append((a, max(a+1, b), text))
    if not rows:
        raise engine.ClipFitError("Add captions before saving a transcript.")
    lines = []
    for number, (a, b, text) in enumerate(sorted(rows, key=lambda row: row[0]), 1):
        if path.suffix.lower() == ".srt":
            lines.extend((str(number), f"{_stamp(a)} --> {_stamp(b)}", html.escape(text, quote=False), ""))
        else:
            lines.append(text)
    try:
        with tempfile.TemporaryDirectory(prefix=".clipfit-subtitles-", dir=path.parent) as folder:
            staged = Path(folder) / "text"
            staged.write_text("\n".join(lines)+"\n", encoding="utf-8")
            os.replace(staged, path)
    except OSError as exc:
        raise engine.ClipFitError("Could not save captions. Choose a writable folder.") from exc


# A fixed command for Windows PowerShell 5.1. Neither media names nor caption
# text enter the command. Only the locally rendered WAV is given to System.Speech.
_RECOGNIZE = r"""
$ErrorActionPreference = 'Stop'
try {
    Add-Type -AssemblyName System.Speech
    $available = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers()
    $choice = $available | Where-Object { $_.Culture.Name -eq (Get-Culture).Name } | Select-Object -First 1
    if (-not $choice) { $choice = $available | Select-Object -First 1 }
    if (-not $choice) { exit 3 }
    $engine = [System.Speech.Recognition.SpeechRecognitionEngine]::new($choice)
    $engine.LoadGrammar([System.Speech.Recognition.DictationGrammar]::new())
    $engine.SetInputToWaveFile([IO.Path]::Combine([Environment]::CurrentDirectory, 'voice.wav'))
} catch { exit 3 }
try {
    Register-ObjectEvent -InputObject $engine -EventName SpeechRecognized -SourceIdentifier Phrase | Out-Null
    Register-ObjectEvent -InputObject $engine -EventName RecognizeCompleted -SourceIdentifier Finished | Out-Null
    $engine.RecognizeAsync([System.Speech.Recognition.RecognizeMode]::Multiple)
    while ($true) {
        $item = Wait-Event
        Remove-Event -EventIdentifier $item.EventIdentifier
        if ($item.SourceIdentifier -eq 'Finished') {
            if ($item.SourceEventArgs.Error) { exit 4 }
            break
        }
        if ($item.SourceIdentifier -eq 'Phrase') {
            $phrase = $item.SourceEventArgs.Result
            if ($phrase.Text -and $phrase.Audio) {
                $line = @{
                    text = $phrase.Text
                    start = $phrase.Audio.AudioPosition.TotalSeconds
                    length = $phrase.Audio.Duration.TotalSeconds
                } | ConvertTo-Json -Compress
                [IO.File]::AppendAllText([IO.Path]::Combine([Environment]::CurrentDirectory, 'cues.jsonl'), $line + [Environment]::NewLine, [Text.Encoding]::UTF8)
            }
        }
    }
} catch { exit 4 }
finally { $engine.Dispose() }
"""


def _powershell():
    if os.name != "nt":
        raise engine.ClipFitError(_UNAVAILABLE)
    binary = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    if not binary.is_file():
        raise engine.ClipFitError(_UNAVAILABLE)
    return str(binary)


def _process(command, folder, cancel, timeout):
    engine._check_cancel(cancel)
    with subprocess.Popen(command, cwd=folder, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        deadline = time.monotonic() + timeout
        try:
            while proc.poll() is None:
                engine._check_cancel(cancel)
                if time.monotonic() > deadline:
                    raise engine.ClipFitError("Generating captions took too long. Try a shorter clip.")
                try:
                    proc.wait(timeout=.15)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        engine._check_cancel(cancel)
        return proc.returncode


def _recognize(exe, folder, length, cancel):
    status = _process([exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _RECOGNIZE],
                      folder, cancel, 90 + 4*length)
    if status == 3:
        raise engine.ClipFitError(_UNAVAILABLE)
    if status:
        raise engine.ClipFitError("Windows could not transcribe this audio. Try importing an SRT file.")
    output = folder / "cues.jsonl"
    if not output.exists():
        return []
    with output.open(encoding="utf-8-sig") as source:
        return [json.loads(line) for line in source if line.strip()]


def _append_phrase(result, text, start, end):
    # Keep long runs of dictation readable, with proportional display times.
    text = _text(text)
    if not text or end <= start:
        return
    phrases = []
    while len(text) > 72:
        limit = text.rfind(" ", 0, 73)
        limit = limit if limit > 24 else 72
        phrases.append(text[:limit])
        text = text[limit:].lstrip()
    if text:
        phrases.append(text)
    total = sum(map(len, phrases))
    pos = 0
    for phrase in phrases:
        a = start + (end-start) * pos/total
        pos += len(phrase)
        _append(result, phrase, a, start + (end-start) * pos/total)


def transcribe(clips, progress=None, cancel=None):
    """Transcribe the original trimmed clips in sequence using local Windows speech."""
    engine._check_cancel(cancel)
    clips = list(clips)
    if not clips:
        raise engine.ClipFitError("Choose a video before generating captions.")
    exe = _powershell()
    result, offset = [], 0.
    has_sound = False
    if progress:
        progress(0.)
    try:
        for index, clip in enumerate(clips):
            engine._check_cancel(cancel)
            path = Path(clip["path"]).resolve()
            start = float(clip.get("start", 0.))
            end = float(clip["end"] if clip.get("end") is not None else clip["duration"])
            speed = float(clip.get("speed", 1.))
            if not (0 <= start < end and math.isfinite(end) and .5 <= speed <= 2):
                raise engine.ClipFitError("Check the clip times and playback speed.")
            length = (end-start)/speed
            media = engine._inspect(path)
            if media.audio is not None:
                has_sound = True
                with tempfile.TemporaryDirectory(prefix="clipfit-speech-") as temp:
                    folder = Path(temp)
                    prepare = [engine.tool_path("ffmpeg"), "-nostdin", "-v", "error",
                               *engine._INPUT, "-ss", f"{start:.6f}", "-t", f"{end-start:.6f}",
                               "-i", str(path), "-map", f"0:{media.audio}", "-vn", "-map_metadata", "-1",
                               "-af", f"atempo={speed:.8f}", "-ar", "16000", "-ac", "1",
                               "-c:a", "pcm_s16le", "voice.wav"]
                    if _process(prepare, folder, cancel, 60 + length):
                        raise engine.ClipFitError("Could not prepare this clip’s original audio.")
                    if progress:
                        progress((index+.2)/len(clips))
                    for cue in _recognize(exe, folder, length, cancel):
                        start_s = max(0., float(cue["start"]))
                        end_s = min(length, start_s + float(cue["length"]))
                        _append_phrase(result, cue["text"], offset+start_s, offset+end_s)
            offset += length
            if progress:
                progress((index+1)/len(clips))
    except (OSError, KeyError, ValueError, TypeError, OverflowError) as exc:
        raise engine.ClipFitError("Could not prepare captions. Check your audio and Windows speech settings.") from exc
    engine._check_cancel(cancel)
    if not has_sound:
        raise engine.ClipFitError("The selected clips have no original sound. Import SRT or VTT captions.")
    if not result:
        raise engine.ClipFitError("No speech detected. Check the installed speech language or import captions.")
    return result
