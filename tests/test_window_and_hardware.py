from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock,patch
import queue, shutil, subprocess, threading, unittest, time, tkinter as tk
from io import BytesIO
from PIL import Image
from clipfit import engine,project,sequence,studio,windowed,preferences


class WindowPlans(unittest.TestCase):
    def test_window_trims_tracks_on_project_clock_and_keeps_motion_source_time(self):
        c=dict(project.DEFAULT,path=Path("source.mp4"),start=2.,end=22.,width=756,height=388)
        clips=[c,c]
        layer=dict(c,start=3.,end=12.,offset=16.,motion=[dict(time=3.,x=0.,y=0.),dict(time=12.,x=1.,y=1.)])
        music=dict(music=Path("tone.wav"),music_start=1.,music_end=11.,music_offset=15.,original_volume=.8)
        plan=windowed.plan(clips,[dict(start=18.,end=22.,text="title")],[layer],[],music,19.)
        self.assertEqual((plan.start,plan.end),(19.,27.))
        self.assertEqual([(x["start"],x["end"]) for x in plan.clips],[(21.,22.),(2.,9.)])
        self.assertEqual((plan.layers[0]["start"],plan.layers[0]["offset"]),(6.,0.))
        self.assertEqual(plan.layers[0]["motion"],layer["motion"])
        self.assertEqual((plan.overlays[0]["start"],plan.overlays[0]["end"]),(0.,3.))
        self.assertEqual((plan.music["music_start"],plan.music["music_end"],plan.music["music_offset"]),(5.,11.,0.))
        self.assertEqual(plan.canvas,(756,388))
        self.assertEqual(c["start"],2.)
        # A final partial frame must not create a zero-frame section.
        partial=[c,dict(c,end=22.01)]
        tail=windowed.plan(partial,[],[],[],{},40.)
        self.assertGreaterEqual(tail.end-tail.start,1/30-1e-6)
        for edit in (dict(c,fade=.5),dict(c,effect="Pulse"),dict(c,speed=1.5),dict(c,transition="Slide")):
            self.assertIsNone(windowed.plan([edit,c],[],[],[],{},19.))

    def test_advance_uses_correct_absolute_clock_and_discards_stale_windows(self):
        a=object.__new__(studio.Studio)
        a.clips=[dict(start=0.,end=40.,speed=1.)]
        a.revision=2;a.position=8.;a.proxy_span=(0.,8.)
        a.proxy=Mock();a.play_path=Mock();a.prefetch_next=Mock();a.discard_proxy=Mock()
        a.next_ready=(Path("next.mp4"),(8.,16.),2);a.next_preview=None
        a.advance_preview()
        a.play_path.assert_called_once_with(Path("next.mp4"),-8.,16.)
        self.assertIsNone(a.next_ready)
        a.prefetch_next.assert_called_once()

    def test_preference_types(self):
        for key in ("preserve_resolution","hardware_encoding"):
            with self.assertRaises(ValueError):preferences.Preferences(**{key:"yes"})


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"media tools required")
class RealMedia(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.source=self.root/"source.mp4"
        subprocess.run(["ffmpeg","-nostdin","-v","error","-f","lavfi","-i","testsrc2=size=640x360:rate=30:duration=4",
                        "-f","lavfi","-i","sine=frequency=440:duration=4","-c:v","libx264","-threads","2",
                        "-preset","ultrafast","-c:a","aac","-shortest",str(self.source)],check=True,timeout=30)
    def decode(self,path):
        subprocess.run(["ffmpeg","-nostdin","-v","error","-xerror","-i",str(path),"-f","null","-"],check=True,timeout=30)

    def test_preserve_resolution_size_cap_and_real_cpu_fallback(self):
        p=self.root/"result.mp4"
        with patch.object(engine,"_mf_encoder_available",return_value=False):
            result=engine.encode(self.source,p,100000,preserve_resolution=True,hardware_encoding=True,quality="fast")
        info=engine.probe(p)
        self.assertLessEqual(info.size_bytes,100000)
        self.assertEqual((info.width,info.height),(640,360))
        self.assertTrue(info.has_audio)
        self.assertEqual(result.encoder,"cpu")
        self.decode(p)

    def test_real_optional_encoder_probe_or_cpu_fallback(self):
        available=engine._mf_encoder_available()
        p=self.root/"optional.mp4"
        result=engine.encode(self.source,p,900000,start=.1,end=3.8,
                             preserve_resolution=True,hardware_encoding=True,quality="fast")
        self.assertLessEqual(result.size_bytes,900000)
        self.assertEqual((engine.probe(p).width,engine.probe(p).height),(640,360))
        self.assertEqual(result.encoder,"gpu" if available else "cpu")
        self.decode(p)
        print("Forced hardware probe:", "available and export qualified" if available else "unavailable; CPU fallback verified")

    def test_failed_gpu_attempt_uses_verified_cpu_result(self):
        p=self.root/"fallback.mp4"
        original=engine._run
        attempted=[]
        def run(args,*rest,**kwargs):
            if "h264_mf" in args:
                attempted.append(True)
                raise engine.ClipFitError("hardware rejected")
            return original(args,*rest,**kwargs)
        with patch.object(engine,"_mf_encoder_available",return_value=True),patch.object(engine,"_run",side_effect=run):
            result=engine.encode(self.source,p,100000,preserve_resolution=True,hardware_encoding=True,quality="fast")
        self.assertEqual(attempted,[True])
        self.assertEqual(result.encoder,"cpu")
        self.assertLessEqual(result.size_bytes,100000)
        self.decode(p)

    def test_oversized_gpu_candidate_is_never_delivered(self):
        p=self.root/"fallback-size.mp4"
        original=engine._run
        attempted=[]
        def run(args,*rest,**kwargs):
            if "h264_mf" in args:
                attempted.append(True)
                # An oversized but valid MP4 stands in for a GPU encoder that
                # ignored the target. The real CPU path must replace it.
                shutil.copyfile(self.source,Path(args[-1]))
                return
            return original(args,*rest,**kwargs)
        with patch.object(engine,"_mf_encoder_available",return_value=True),patch.object(engine,"_run",side_effect=run):
            result=engine.encode(self.source,p,100000,preserve_resolution=True,hardware_encoding=True,quality="fast")
        self.assertEqual(attempted,[True])
        self.assertEqual(result.encoder,"cpu")
        self.assertLessEqual(result.size_bytes,100000)
        self.decode(p)

    def test_native_long_playback_advances_and_seeks(self):
        try:root=tk.Tk()
        except tk.TclError:self.skipTest("Native graphical desktop required")
        errors=[]
        root.report_callback_exception=lambda _,exc,tb:errors.append(exc)
        app=studio.Studio(root)
        with patch.object(studio.messagebox,"showerror") as error:
            def wait(condition,timeout=35):
                until=time.monotonic()+timeout
                while time.monotonic()<until:
                    root.update()
                    if errors:raise errors[0]
                    if condition():return
                    time.sleep(.01)
                self.fail("Timed out during chunked playback")
            try:
                root.geometry("1100x720");root.update()
                app.add_files([self.source]*8)
                wait(lambda:not app.busy and not app.drawing and len(app.clips)==8)
                app.play()
                wait(lambda:app.player.playing and app.position>.2)
                self.assertEqual(app.proxy_span,(0.,8.))
                # Test a real played boundary, not just a mocked callback.
                wait(lambda:app.player.playing and app.position>8.1,timeout=40)
                self.assertEqual(app.proxy_span,(8.,16.))
                app.seek(29.)
                wait(lambda:app.preview_job is None and app.next_preview is None and not app.drawing)
                app.play()
                wait(lambda:app.player.playing and app.position>29.1)
                self.assertEqual(app.proxy_span[0],29.)
                app.pause()
                self.assertFalse(app.player.playing)
                self.assertFalse(errors)
                error.assert_not_called()
            finally:
                app.pause();deadline=time.monotonic()+35
                while (app.busy or app.preview_job is not None or app.next_preview is not None) and time.monotonic()<deadline:
                    root.update();time.sleep(.02)
                app.dirty=False
                app.close()

    def test_window_picture_and_audio_for_first_and_middle(self):
        c=project.new_clip(self.source)
        clips=[dict(c,end=4.) for _ in range(8)]
        for start in (0.,7.5,24.):
            w=windowed.plan(clips,[],[],[],{},start)
            target=self.root/f"window-{start}.mp4"
            sequence.render(w.clips,w.overlays,target,1,proxy=True,proxy_canvas=w.canvas,songs=w.songs,layers=w.layers,**w.music)
            info=engine.probe(target)
            self.assertAlmostEqual(info.duration,w.end-w.start,delta=.1)
            self.assertTrue(info.has_audio)
            self.assertEqual((info.width,info.height),(640,360))
            self.decode(target)
