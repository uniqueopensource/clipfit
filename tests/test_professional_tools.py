"""Professional edit controls and actual media evidence for animated layers and export formats."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock
from io import BytesIO
import json, math, shutil, subprocess, unittest, tkinter as tk
from unittest.mock import patch
from PIL import Image
from clipfit import engine, motion, project, sequence, studio, preferences, timeline, mixer
from clipfit.motion_dialog import MotionDialog

def ff(*args):
    return subprocess.run(["ffmpeg","-nostdin","-v","error","-xerror",*map(str,args)],
                          check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE).stdout

def rate(path):
    raw=subprocess.check_output(["ffprobe","-v","error","-select_streams","v:0","-show_entries","stream=avg_frame_rate","-of","json",str(path)])
    n,d=map(int,json.loads(raw)["streams"][0]["avg_frame_rate"].split("/"))
    return n/d

class ProfessionalControls(unittest.TestCase):
    def test_linear_positions_hold_edges_and_reject_invalid(self):
        points=motion.normalize([dict(time=2.,x=1.,y=0.),dict(time=0.,x=0.,y=1.)],3.)
        self.assertEqual(motion.position(points,-1),(0.,1.))
        self.assertEqual(motion.position(points,1),(.5,.5))
        self.assertEqual(motion.position(points,3),(1.,0.))
        for bad in (None,[dict(time=.1,x=float("nan"),y=0)],
                    [dict(time=.1,x="system(1)",y=0)], [dict(time=4,x=0,y=0)],
                    [dict(time=1,x=0,y=0),dict(time=1,x=1,y=1)]):
            with self.assertRaises(ValueError):motion.normalize(bad,3.)

    def test_navigation_and_trim_preserve_other_track_times(self):
        clip=dict(start=0.,end=3.,speed=1.)
        other=dict(start=0.,end=2.,speed=1.)
        layer=dict(start=0.,end=1.,speed=1.,offset=.5)
        a=SimpleNamespace(clips=[clip,other],layers=[layer],overlays=[],songs=[],music={},
                          busy=False,total=5.,position=1.2,seek=Mock(),record=Mock(),
                          locked=Mock(return_value=False),changed=Mock(),say=Mock())
        studio.Studio.jump_edit(a,-1)
        a.seek.assert_called_with(.5)
        studio.Studio.jump_edit(a,1)
        a.seek.assert_called_with(1.5)
        studio.Studio.trim_main_to_head(a,"start")
        self.assertAlmostEqual(clip["start"],1.2)
        self.assertEqual(a.position,0.)
        self.assertEqual(layer["offset"],.5)
        a.record.assert_called_once()
        a.changed.assert_called_once()
        a.position=1.
        studio.Studio.trim_main_to_head(a,"end")
        self.assertAlmostEqual(clip["end"],2.2)
        self.assertEqual(layer["offset"],.5)

    def test_markers_and_frame_timecode(self):
        rows=project.normalize_markers([dict(time=1.25,label="Intro"),dict(time=.5,label="First")])
        self.assertEqual([m["time"] for m in rows],[.5,1.25])
        self.assertEqual(timeline.timecode(3600+1/30), "01:00:00:01")
        self.assertIn(1.25,project.edit_points([dict(start=0.,end=2.,speed=1.)],markers=rows))
        for invalid in ([dict(time=-1,label="bad")],[dict(time=0,label="")],[dict(time=1,label="A"),dict(time=1,label="B")]):
            with self.assertRaises(ValueError):project.normalize_markers(invalid)
        for h in (610,720,1080,2160):
            for scale in (1.,1.5,2.):
                self.assertLessEqual(studio.bounded_timeline_height(h,scale,9000),round(h*.62))
                self.assertGreater(studio.bounded_timeline_height(h,scale,0),0)

    def test_native_motion_dialog_and_marker_editor(self):
        try:root=tk.Tk()
        except tk.TclError:self.skipTest("Native graphical desktop required")
        errors=[]
        root.report_callback_exception=lambda _,error,tb:errors.append(error)
        app=None
        try:
            root.geometry("1100x720")
            callback=Mock()
            d=MotionDialog(root,dict(duration=2.,x=0.,y=.5),.5,callback)
            root.update()
            d.x.set("25")
            d.y.set("75")
            d.add()
            d.time.set("1.5")
            d.x.set("100")
            d.add()
            d.apply()
            callback.assert_called_once()
            self.assertEqual(len(callback.call_args.args[0]),2)
            mixed=Mock()
            panel=mixer.MixerDialog(root,[(("camera",0),"Original",1.,1.)],set(),mixed)
            root.update()
            panel.vars[("camera",0)].set(.5)
            panel.commit()
            mixed.assert_called_once_with({("camera",0):.5})
            app=studio.Studio(root)
            root.update()
            # A controller-level marker test without a decoder or source file.
            app.clips=[dict(start=0.,end=2.,speed=1.)]
            app.position=.75
            with patch.object(studio.simpledialog,"askstring",return_value="Intro"), patch.object(app,"pause"):
                app.add_marker()
            self.assertEqual(app.markers,[dict(time=.75,label="Intro")])
            self.assertTrue(app.dirty)
            app.remove_marker()
            self.assertEqual(app.markers,[])
            app.clips=[]
            app.dirty=False
            self.assertFalse(errors)
        finally:
            if app is not None:
                app.clips=[]
                app.dirty=False
                app.close()
            else:root.destroy()

    def test_mixer_validates_before_applying_all_track_gains(self):
        clips=[dict(path="camera.mp4",has_audio=True,volume=1.)]
        layers=[dict(path="layer.mp4",has_audio=True,volume=.75)]
        music=dict(music="main.wav",music_volume=.5,original_volume=1.)
        songs=[dict(music="extra.wav",music_volume=1.)]
        available=mixer.rows(clips,layers,music,songs)
        self.assertEqual(len(available),5)
        with self.assertRaises(ValueError):
            mixer.validate({("video",0):.5,("layer",0):float("nan")},available)
        self.assertEqual(clips[0]["volume"],1.)
        changes=mixer.validate({("video",0):.5,("layer",0):0.,("music",0):.9,("song",0):.2},available)
        mixer.apply(changes,clips,layers,music,songs)
        self.assertEqual(clips[0]["volume"],.5)
        self.assertEqual(layers[0]["volume"],0.)
        self.assertEqual(music["music_volume"],.9)
        self.assertEqual(songs[0]["music_volume"],.2)

    def test_invalid_format_and_exact_aspect_ceiling(self):
        for key in ("export_resolution","export_fps"):
            with self.assertRaises(ValueError):preferences.Preferences(**{key:"unrecognized"})
        source=SimpleNamespace(width=3840,height=2160)
        self.assertEqual(sequence._dimensions({"rotate":0},source,"16:9",3840,max_edge=3840),(3840,2160))
        self.assertEqual(sequence._dimensions({"rotate":0},source,"9:16",3840,max_edge=3840),(2160,3840))
        self.assertEqual(sequence._dimensions({"rotate":0},source,"1:1",1920),(1080,1080))

@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"FFmpeg required")
class ProfessionalMedia(unittest.TestCase):
    def test_animated_layer_preview_proxy_and_final_across_cut(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp);base=root/"base.mp4";layer=root/"layer.mp4"
            ff("-f","lavfi","-i","color=black:s=320x180:r=24:d=2",
               "-f","lavfi","-i","sine=f=440:d=2","-c:v","libx264","-threads","2","-c:a","aac","-shortest",base)
            ff("-f","lavfi","-i","color=red:s=320x180:r=24:d=2","-c:v","libx264","-threads","2",layer)
            c=project.new_clip(base);clips=[dict(c,end=1.),dict(c,start=1.)]
            l=dict(project.new_clip(layer),offset=0.,x=0.,y=.5,scale=.25,opacity=1.,
                   volume=0.,motion=[dict(time=0.,x=0.,y=.5),dict(time=2.,x=1.,y=.5)])
            def center(image):
                pixels=image.convert("RGB");matches=[]
                for x in range(pixels.width):
                    r,g,b=pixels.getpixel((x,pixels.height//2))
                    if r>175 and g<70 and b<70:matches.append(x)
                self.assertTrue(matches,"Animated layer invisible")
                return (min(matches)+max(matches))/2
            sample_times=(.2,.8,1.2,1.7)
            stills=[]
            for t in sample_times:
                i,at=project.locate(clips,t)
                stills.append(center(Image.open(BytesIO(sequence.frame(clips[i],[],t,at,width=320,layers=[l])))))
            self.assertTrue(all(a<b for a,b in zip(stills,stills[1:])),stills)
            for proxy in (True,False):
                out=root/("proxy.mp4" if proxy else "final.mp4")
                result=sequence.render(clips,[],out,1_000_000,proxy=proxy,layers=[l],quality="fast",frame_rate=60)
                self.assertAlmostEqual(result.duration,2.,delta=.09)
                self.assertAlmostEqual(rate(out),30. if proxy else 60.,delta=.2)
                self.assertTrue(engine.probe(out).has_audio)
                ff("-i",out,"-f","null","-")
                centers=[center(Image.open(BytesIO(engine.thumbnail(out,at=t,width=320)))) for t in sample_times]
                for expected,actual in zip(stills,centers):self.assertAlmostEqual(expected,actual,delta=8)
                if not proxy:self.assertLessEqual(result.size_bytes,1_000_000)
            # Position keyframes survive a project save/reopen.
            target=root/"animated.clipfit"
            project.save(target,clips,[],{},"Original size","fit","10",layers=[l],markers=[dict(time=.5,label="Intro")])
            reopened=project.read(target,with_tracks=True)
            self.assertEqual(reopened[6][0]["motion"],l["motion"])
            self.assertEqual(len(reopened),8)
            self.assertEqual(project.read(target,with_markers=True)[8],[dict(time=.5,label="Intro")])
            self.assertEqual(json.loads(target.read_text())["version"],2)
            old=root/"old.clipfit"
            project.save(old,clips,[],{},"Original size","fit","10")
            self.assertEqual(json.loads(old.read_text())["version"],1)
            self.assertEqual(project.read(old,with_markers=True)[8],[])

    def test_audio_mixer_levels_affect_both_picture_preview_and_export(self):
        import array
        from math import hypot,cos,sin,tau
        with TemporaryDirectory() as tmp:
            root=Path(tmp);base=root/"base.mp4";song=root/"song.wav"
            ff("-f","lavfi","-i","color=blue:s=320x180:r=30:d=2",
               "-f","lavfi","-i","sine=f=440:d=2","-c:v","libx264","-threads","2","-c:a","aac","-shortest",base)
            ff("-f","lavfi","-i","sine=f=880:d=2",song)
            clips=[project.new_clip(base)]
            music=dict(music=song,music_start=0.,music_end=2.,music_offset=0.,music_volume=.5,original_volume=1.)
            values=mixer.validate({("video",0):0.,("music",0):.7},mixer.rows(clips,[],music,[]))
            mixer.apply(values,clips,[],music,[])
            for proxy in (True,False):
                out=root/("proxy.mp4" if proxy else "export.mp4")
                sequence.render(clips,[],out,1000000,proxy=proxy,quality="fast",**music)
                samples=array.array("h",ff("-i",out,"-vn","-ac","1","-ar","8000","-f","s16le","-"))
                data=samples[4000:5600]
                def amp(freq):
                    step=tau*freq/8000
                    return 2/len(data)*hypot(sum(v*cos(i*step) for i,v in enumerate(data)),
                                             sum(v*sin(i*step) for i,v in enumerate(data)))
                self.assertGreater(amp(880),500)
                self.assertLess(amp(440),120)
    def test_4k_requested_resolution_and_native_rate_with_size_cap(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp);src=root/"camera.mp4"
            ff("-f","lavfi","-i","color=c=teal:s=3840x2160:r=24:d=0.5",
               "-c:v","libx264","-preset","ultrafast","-threads","2",src)
            out=root/"uhd.mp4"
            result=engine.encode(src,out,2_000_000,max_edge=3840,frame_rate=24,quality="fast")
            info=engine.probe(out)
            self.assertEqual((info.width,info.height),(3840,2160))
            self.assertAlmostEqual(rate(out),24.,delta=.2)
            self.assertLessEqual(result.size_bytes,2_000_000)
            ff("-i",out,"-f","null","-")
            uhd60=root/"uhd60.mp4"
            r60=engine.encode(src,uhd60,2_000_000,max_edge=3840,frame_rate=60,quality="fast")
            d60=engine.probe(uhd60)
            self.assertEqual((d60.width,d60.height),(3840,2160))
            self.assertAlmostEqual(rate(uhd60),60.,delta=.2)
            self.assertLessEqual(r60.size_bytes,2_000_000)
            ff("-i",uhd60,"-f","null","-")
            down=root/"small.mp4"
            engine.encode(src,down,2_000_000,max_edge=1280,frame_rate=30,quality="fast")
            di=engine.probe(down)
            self.assertEqual((di.width,di.height),(1280,720))
            self.assertAlmostEqual(rate(down),30.,delta=.2)
