"""Exercise WAV extraction and the voice dialog without accessing a microphone."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import tkinter as tk
import unittest
from unittest.mock import patch
import wave

from clipfit import engine
from clipfit.soundtools import detach, VoiceDialog


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), "Requires media tools")
class SoundToolsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name)/"Test clip.mp4"
        self.dest = Path(tmp.name)/"Saved audio.wav"
        subprocess.run(['ffmpeg','-v','error','-nostdin','-f','lavfi','-i','testsrc2=size=128x96:rate=24',
                        '-f','lavfi','-i','sine=frequency=440:sample_rate=48000','-t','2',
                        '-c:v','libx264','-c:a','aac',str(self.source)],check=True)

    def test_export_and_refusal_to_overwrite(self):
        data = dict(path=self.source, start=.5, end=1.5, speed=2)
        original = self.source.read_bytes()
        path = detach(data, self.dest)
        with wave.open(str(path),'rb') as wav:
            self.assertEqual((wav.getnchannels(), wav.getframerate()), (2,48000))
            self.assertAlmostEqual(wav.getnframes()/wav.getframerate(), .5, delta=.01)
            self.assertGreater(max(wav.readframes(4096)), 0)
        previous = self.dest.read_bytes()
        for target in (self.dest, self.source):
            with self.assertRaises(engine.ClipFitError):
                detach(data, target)
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(self.dest.read_bytes(), previous)

    def test_cancel_and_incorrect_times(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(engine.Cancelled):
            detach({'path':self.source}, self.dest, cancel)
        with self.assertRaises(engine.ClipFitError):
            detach({'path':self.source,'start':1.5,'end':.2}, self.dest)
        self.assertFalse(self.dest.exists())


class VoiceTest(unittest.TestCase):
    def test_explicit_start_and_apply(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        with tempfile.TemporaryDirectory() as folder, patch('clipfit.soundtools._Recorder') as device:
            def record(path):
                with wave.open(str(path), 'wb') as wav:
                    wav.setparams((1, 2, 44100, 0, 'NONE', ''))
                    wav.writeframes(bytes(88200))
            device.return_value.save.side_effect = record
            output = []
            dialog = VoiceDialog(root, output.append, Path(folder))
            device.return_value.start.assert_not_called()
            dialog.toggle.invoke()
            device.return_value.start.assert_called_once()
            self.assertTrue(dialog.use.instate(['disabled']))
            dialog.toggle.invoke()
            self.assertEqual(len(output),0)
            dialog.use.invoke()
            self.assertEqual(len(output),1)
            self.assertTrue(output[0].is_file())
            device.return_value.close.assert_called_once()
