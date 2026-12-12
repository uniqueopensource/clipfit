"""Caption import, export and local dictation preparation."""
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from clipfit import captions, engine


class CaptionsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)

    def test_vtt_and_srt_roundtrip(self):
        path = self.folder / "song.vtt"
        path.write_text("WEBVTT\n\nNOTE hidden\nignore me\n\nintro\n00:02.000 --> 00:09.500 align:center\n"
                        "<v Kim>Hi <i>there</i>!\nA &amp; B\n\n00:10.100 --> 00:11.800\nOutside\n",
                        encoding="utf-8-sig")
        overlays = captions.read_captions(path, 5)
        self.assertEqual(overlays, [dict(text="Hi there! A & B", start=2., end=5.,
                                         position="Bottom", color="#ffffff", size=32)])
        srt = self.folder / "captions.srt"
        captions.write_captions(srt, overlays)
        self.assertEqual(captions.read_captions(srt, 5), overlays)
        txt = self.folder / "transcript.txt"
        captions.write_captions(txt, overlays)
        self.assertEqual(txt.read_text(encoding="utf-8"), "Hi there! A & B\n")

    def test_unicode_subtitles_and_sort(self):
        path = self.folder / "video.srt"
        path.write_text("1\n01:00:00,009 --> 01:00:01,100\nధన్యవాదాలు\n\n"
                        "2\n00:00:00,015 --> 00:00:00,100\nHello\u202e\x00\n", encoding="utf-16")
        cues = captions.read_captions(path, 7200)
        self.assertEqual([c["text"] for c in cues], ["Hello", "ధన్యవాదాలు"])
        self.assertAlmostEqual(cues[1]["start"], 3600.009)

    def test_bad_times_empty_and_oversized_captions(self):
        path = self.folder / "bad.srt"
        for text in ("", "00:02,900 --> 00:01,000\nInvalid", "01:70,000 --> 04:00,000\nInvalid",
                     "00:00,000 --> 00:02,000\n" + "x"*201):
            path.write_text(text, encoding="utf-8")
            with self.assertRaises(engine.ClipFitError):
                captions.read_captions(path, 10)
        with self.assertRaises(engine.ClipFitError):
            captions.write_captions(path, [{"text": "Bad", "start": 10, "end": 0}])
        self.assertEqual(path.read_text(encoding="utf-8"), text)

    def test_transcription_cancellation(self):
        stop = threading.Event()
        stop.set()
        with self.assertRaises(engine.Cancelled):
            captions.transcribe([], cancel=stop)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "Media tools required")
    def test_music_excluded_and_clip_offsets_follow_speed_and_trim(self):
        path = self.folder / "It's a clip & sound.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
                        "-i", "color=s=64x36:r=10:d=5", "-f", "lavfi",
                        "-i", "sine=frequency=500:duration=5", "-c:v", "libx264", "-c:a", "aac",
                        str(path)], check=True)
        clips = [dict(path=path, start=1, end=4, speed=1.5), dict(path=path, start=2, end=3, speed=.5)]
        progress = []
        workspaces = []

        def fake_local_speech(exe, folder, length, cancel):
            workspaces.append(folder)
            with wave.open(str(folder/"voice.wav"), "rb") as audio:
                self.assertEqual((audio.getnchannels(), audio.getframerate(), audio.getsampwidth()),
                                 (1, 16000, 2))
                self.assertAlmostEqual(audio.getnframes()/16000, 2., delta=.1)
            return [dict(text="A voice", start=.1, length=1.)]

        with patch.object(captions, "_powershell", return_value="local"), \
                patch.object(captions, "_recognize", side_effect=fake_local_speech):
            rows = captions.transcribe(clips, progress=progress.append)
        self.assertEqual([row["start"] for row in rows], [.1, 2.1])
        self.assertEqual(progress, sorted(progress))
        self.assertEqual(progress[-1], 1.)
        self.assertFalse(any(p.exists() for p in workspaces))

    @unittest.skipUnless(os.name == "nt", "Windows desktop speech only")
    def test_local_recognizer_handles_silent_audio(self):
        exe = captions._powershell()
        with wave.open(str(self.folder / "voice.wav"), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(16000)
            audio.writeframes(b"\0\0" * 16000)
        try:
            result = captions._recognize(exe, self.folder, 1., None)
        except engine.ClipFitError as exc:
            if str(exc) == captions._UNAVAILABLE:
                self.skipTest("The Windows host has no compatible desktop speech pack.")
            raise
        self.assertEqual(result, [])
