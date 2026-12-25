"""Real-media and control regressions for reusable previews and export profiles."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch
from hashlib import sha256
from time import perf_counter
import queue
import shutil
import subprocess
import tkinter as tk
import time
import unittest

from clipfit import engine, player, preferences, project, sequence, studio, tracks
from clipfit.proxy_cache import ProxyCache, segment_key


def ffmpeg(*args):
    return subprocess.run(["ffmpeg","-v","error","-nostdin","-xerror",*map(str,args)],
                          check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE).stdout


class CacheControls(unittest.TestCase):
    def test_bounded_lru_and_corruption_fallback(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            cache=ProxyCache(root/"cache", max_bytes=12)
            for name in ("a","b","c"):
                source=root/name
                source.write_bytes(name.encode()*6)
                cache.remember(name,source)
                self.assertLessEqual(cache.bytes,12)
            self.assertFalse(cache.restore("a",root/"result"))
            self.assertTrue(cache.restore("b",root/"result"))
            self.assertEqual((root/"result").read_bytes(),b"b"*6)
            (cache.root/"b.mkv").write_bytes(b"bad")
            self.assertFalse(cache.restore("b",root/"result"))
            self.assertLessEqual(cache.bytes,12)
            cache.clear()
            self.assertEqual(cache.bytes,0)

    def test_source_fingerprint_and_reuse_when_reordered(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/"source.mp4"
            p.write_bytes(b"one")
            row={"path":p,"start":0.,"end":1.}
            def key(offset):
                return segment_key(row,offset,30,30,(640,360),"fit",False,[],[])
            first=key(0.)
            self.assertEqual(first,key(3.))
            p.write_bytes(b"replacement")
            self.assertNotEqual(first,key(0.))

    def test_snap_both_edges_and_no_unexpected_large_jumps(self):
        self.assertAlmostEqual(tracks.snap_offset(1.96,1.,[2.,4.],100),2.)
        self.assertAlmostEqual(tracks.snap_offset(3.05,1.,[2.,4.],100),3.)
        self.assertAlmostEqual(tracks.snap_offset(2.20,1.,[2.,4.],100),2.20)

    def test_reject_unknown_quality(self):
        for key in ("export_quality","preview_quality"):
            with self.assertRaises(ValueError):
                preferences.Preferences(**{key:"not-a-mode"})

    def test_nonmodal_preview_cancels_and_never_plays_stale_result(self):
        with TemporaryDirectory() as tmp:
            target=Path(tmp)/"preview.mp4"
            a=object.__new__(studio.Studio)
            a.preview_job=None
            a.events=queue.SimpleQueue()
            a.player=Mock()
            a.playbtn=Mock()
            a.say=Mock()
            a.error=Mock()
            a.closing=a.busy=False
            worker=Mock()
            done=Mock()
            with patch.object(studio.threading,"Thread") as thread:
                a.start_preview(worker,done,target)
                self.assertFalse(a.busy)  # no modal work/grab
                stop=a.preview_job[0]
                a.pause()
                self.assertTrue(stop.is_set())
                target.write_bytes(b"stale")
                a.start_preview(worker,done,target)
                self.assertEqual(thread.call_count,1)
                a.finish_preview(stop,None,None)
                self.assertFalse(target.exists())
                self.assertIsNone(a.preview_job)
                done.assert_not_called()
                a.start_preview(worker,done,target)
                fresh=a.preview_job[0]
                a.finish_preview(fresh,"ready",None)
                done.assert_called_once_with("ready",fresh)

    def test_configured_playback_frame_rates_and_dimensions(self):
        a=object.__new__(studio.Studio)
        a.player=Mock()
        a.playbtn=Mock()
        a.canvas=Mock()
        a.canvas.winfo_width.return_value=1920
        a.canvas.winfo_height.return_value=1080
        a.clips=[dict(start=0.,end=2.,speed=1.)]
        a.position=.5
        for mode,dimensions,fps in (("fast",(640,360),20),("smooth",(960,540),30),("sharp",(1920,1080),24)):
            a.prefs=preferences.Preferences(preview_quality=mode)
            a.play_path(Path("local.mp4"))
            self.assertEqual(a.player.play.call_args.args[-2:],dimensions)
            self.assertEqual(a.player.play.call_args.kwargs,{"fps":fps})


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"FFmpeg required")
class RealMediaUpgrade(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp=TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root=Path(temp.name)
        cls.a,cls.b=(cls.root/name for name in ("first.mp4","second.mp4"))
        for i,path in enumerate((cls.a,cls.b)):
            ffmpeg("-f","lavfi","-i",f"testsrc2=s=640x360:r=30:d=3",
                   "-vf",f"hue=h={i*60}","-c:v","libx264","-preset","ultrafast","-crf","12",
                   "-threads","2",path)
        cls.originals={p:sha256(p.read_bytes()).hexdigest() for p in (cls.a,cls.b)}
    def test_reuses_unchanged_segments_and_refreshes_affected_ones(self):
        clips=[project.new_clip(self.a),project.new_clip(self.b)]
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            cache=ProxyCache(root/"cache")
            def render(name,rows,**opts):
                out=root/(name+".mp4")
                result=sequence.render(rows,opts.pop("overlays",[]),out,1,proxy=True,
                                       proxy_cache=cache,**opts)
                ffmpeg("-i",out,"-f","null","-")
                self.assertAlmostEqual(result.duration,sum(project.length(c) for c in rows),delta=.09)
                return out
            with patch.object(sequence,"_segment",wraps=sequence._segment) as segment:
                render("first",clips)
                self.assertEqual(segment.call_count,2)
                render("same",clips)
                self.assertEqual(segment.call_count,2)
                changed=[dict(clips[0],brightness=.1),clips[1]]
                render("edited",changed)
                self.assertEqual(segment.call_count,3)
                render("new-title",changed,overlays=[dict(text="Check",start=3.1,end=4.,size=30,position="Top")])
                self.assertEqual(segment.call_count,4)
                render("small-proxy",clips,proxy_edge=480)
                self.assertEqual(segment.call_count,6)
            self.assertGreater(cache.hits,0)
            self.assertLessEqual(cache.bytes,cache.max_bytes)
        for path,digest in self.originals.items():
            self.assertEqual(sha256(path.read_bytes()).hexdigest(),digest)

    def test_native_preview_remains_interactive_and_stale_render_never_plays(self):
        try:
            root=tk.Tk()
        except tk.TclError as exc:
            self.skipTest("Native Tk display required: "+str(exc))
        errors=[]
        root.report_callback_exception=lambda _,value,tb:errors.append(value)
        app=studio.Studio(root)
        app.error=lambda value:errors.append(value)
        def wait(check, timeout=30):
            deadline=time.monotonic()+timeout
            while time.monotonic()<deadline:
                root.update()
                if errors:
                    self.fail(str(errors[0]))
                if check():
                    return
                time.sleep(.01)
            self.fail("Timed out waiting for the editor")
        try:
            root.geometry("1100x720")
            root.update()
            app.add_files([self.a,self.b])
            wait(lambda:not app.busy and not app.drawing and len(app.clips)==2)
            app.play()
            self.assertIsNotNone(app.preview_job)
            self.assertFalse(app.busy)
            stop=app.preview_job[0]
            app.seek(.5)
            self.assertTrue(stop.is_set())
            wait(lambda:app.preview_job is None and not app.drawing)
            self.assertFalse(app.player.playing)
            app.play()
            wait(lambda:app.player.playing and app.position>.5)
            app.pause()
            self.assertFalse(app.player.playing)
        finally:
            app.pause()
            if app.busy:app.stop.set()
            deadline=time.monotonic()+10
            while (app.busy or app.preview_job is not None) and time.monotonic()<deadline:
                root.update()
                time.sleep(.01)
            app.dirty=False
            app.close()
            if app.busy or app.preview_job is not None:
                root.destroy()
        self.assertFalse(errors)
        for path,digest in self.originals.items():
            self.assertEqual(sha256(path.read_bytes()).hexdigest(),digest)

    def test_all_three_export_modes_fit_and_decode_and_keep_dimensions(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            cap=200000
            for quality in ("fast","balanced","detail"):
                out=root/(quality+".mp4")
                result=engine.encode(self.a,out,cap,quality=quality)
                self.assertLessEqual(result.size_bytes,cap)
                self.assertGreater(result.size_bytes,0)
                self.assertAlmostEqual(engine.probe(out).duration,3.,delta=.1)
                ffmpeg("-i",out,"-f","null","-")
        self.assertEqual(sha256(self.a.read_bytes()).hexdigest(),self.originals[self.a])
