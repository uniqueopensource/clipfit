"""Film a scripted edit on the Windows runner. Capture only ClipFit windows.

Use the actual editor, controls, media processing, timing and export checks.
Preselect fixture paths in place of interactive OS file pickers. Record the
actions at a readable pace, trimming pauses for file processing.
"""
import array
import ctypes as C
from ctypes import wintypes as W
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from unittest.mock import patch
import wave

from PIL import Image, ImageDraw, ImageFont

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from clipfit.studio import Studio, MusicDialog
from clipfit import engine

WID, HIGH = 1024, 734
FPS = 20
BAR = 80
OUT = BASE / "artifacts"
EXPORT = OUT / "ClipFit-Demo-Export.mp4"
DEMO = OUT / "ClipFit-Editing-Demo.mp4"


def ff(*args):
    subprocess.run(["ffmpeg", "-loglevel", "error", "-nostdin", "-y", *args], check=True)


def fixtures(folder):
    a, b, music = folder/"Lake.mp4", folder/"Twilight.mp4", folder/"Fireflies.wav"
    for dest, frames, zoom, grade in (
        (a, 144, "1+on/450", "eq=saturation=1.05"),
        (b, 96, "1.5-on/190", "hflip,hue=h=35:s=1.12")):
        ff("-i", BASE/"packaging"/"assets"/"Sample.png", "-vf",
           f"scale=2880:-1,{grade},zoompan=z='{zoom}':x='iw/2-iw/zoom/2':"
           f"y='ih/2-ih/zoom/2':d={frames}:s=960x540:fps=24,format=yuv420p",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "13", dest)
    sr = 24000
    notes = [(50,57,62,66,69), (47,54,59,62,66), (43,50,55,59,62), (45,52,57,61,64)]
    samples = [0.] * (sr*10)
    for beat in range(4):
        for pos, index in enumerate((0,2,3,4,1,3,2,4)):
            tone = notes[beat][index]
            freq = 440 * 2**((tone-69)/12)
            start = int((beat*2.5+pos*.3125)*sr)
            life = 2.5 if pos==0 else 1.45
            for k in range(min(int(life*sr),len(samples)-start)):
                t = k / sr
                x = math.tau*freq*t
                envelope = min(t/.018,1.) * math.exp(-4.5*t/life)
                samples[start+k] += (8400 if pos==0 else 5100)*envelope*(
                    math.sin(x)+.23*math.sin(2.002*x)+.085*math.sin(x*3))
    frames = array.array("h",(round(v*min(1,(len(samples)-i)/(sr*.25))) for i,v in enumerate(samples)))
    with wave.open(str(music),"wb") as wav:
        wav.setparams((1,2,sr,0,"NONE",""))
        wav.writeframes(frames.tobytes())
    return a,b,music


def capture(widget):
    """Print one specific Tk toplevel's client area, never the desktop."""
    user = C.WinDLL("user32", use_last_error=True)
    gdi = C.WinDLL("gdi32", use_last_error=True)
    ptr, handle, integer = C.c_void_p, W.HANDLE, C.c_int

    def api(dll,name,result,*args):
        f = getattr(dll,name)
        f.restype, f.argtypes = result, list(args)
        return f

    hwnd = api(user,"GetAncestor",handle,handle,W.UINT)(widget.winfo_id(),2)
    if not hwnd or not isinstance(widget,(tk.Tk,tk.Toplevel)):
        raise RuntimeError("Missing editor window")
    width,height = widget.winfo_width(),widget.winfo_height()
    create = api(gdi,"CreateCompatibleDC",handle,handle)
    dib = api(gdi,"CreateDIBSection",handle,handle,ptr,W.UINT,C.POINTER(ptr),handle,W.DWORD)
    select = api(gdi,"SelectObject",handle,handle,handle)
    dc = create(None)
    data = ptr()
    info = struct.pack("<IiiHHIIiiII",40,width,-height,1,32,0,0,0,0,0,0)
    bmp = dib(dc,C.create_string_buffer(info),0,C.byref(data),None,0)
    if not (bmp and data and dc):
        raise RuntimeError("Could not allocate window capture")
    previous = select(dc,bmp)
    try:
        if not api(user,"PrintWindow",W.BOOL,handle,handle,W.UINT)(hwnd,dc,3):
            raise RuntimeError("Could not capture ClipFit")
        api(gdi,"GdiFlush",W.BOOL)()
        return Image.frombytes("RGB",(width,height),C.string_at(data,width*height*4),"raw","BGRX")
    finally:
        select(dc,previous)
        api(gdi,"DeleteObject",W.BOOL,handle)(bmp)
        api(gdi,"DeleteDC",W.BOOL,handle)(dc)


def children(parent):
    for child in parent.winfo_children():
        yield child
        yield from children(child)


def control(parent,name):
    for widget in children(parent):
        if isinstance(widget,(tk.Button,ttk.Button)) and widget.winfo_ismapped():
            if widget.cget("text").strip() == name:
                return widget
    raise AssertionError(f"Missing control {name!r}")


class Film:
    def __init__(self,root,app,stream):
        self.root,self.app,self.stream = root,app,stream
        fonts = Path(os.environ["WINDIR"])/"Fonts"
        self.body = ImageFont.truetype(str(fonts/"segoeui.ttf"),21)
        self.small = ImageFont.truetype(str(fonts/"segoeuib.ttf"),15)
        self.point = (WID//2,HIGH//2)
        self.count = 0
        self.failures = []
        root.report_callback_exception = lambda cls,exc,tb: self.failures.append(exc)

    def chapter(self,name,instruction):
        print(f"Recording {name} at {self.count/FPS:.1f}s",flush=True)
        self.banner = Image.new("RGB",(WID,HIGH+BAR),"#181b31")
        d = ImageDraw.Draw(self.banner)
        d.rounded_rectangle((20,HIGH+18,177,HIGH+62),radius=9,fill="#574bd1")
        d.text((98,HIGH+39),name,font=self.small,anchor="mm",fill="white")
        assert d.textlength(instruction,font=self.body) < WID-206
        d.text((199,HIGH+38),instruction,font=self.body,anchor="lm",fill="white")

    def update(self):
        self.root.update()
        if self.failures:
            raise self.failures[0]

    def wait(self,test,limit=75):
        deadline = time.monotonic()+limit
        while True:
            self.update()
            if test():
                return
            if time.monotonic() > deadline:
                raise TimeoutError("ClipFit did not finish "+str(self.app.status.cget("text")))
            time.sleep(.025)

    def ready(self):
        self.wait(lambda: not self.app.busy and not self.app.drawing and
                  self.app.request==self.app.rendered)

    def screen(self):
        self.update()
        shot = capture(self.root)
        assert shot.size==(WID,HIGH), shot.size
        for w in self.root.winfo_children():
            if isinstance(w,tk.Toplevel) and w.winfo_ismapped():
                shot.paste(capture(w),self.origin(w))
        return shot

    def check_button_labels(self):
        # Capture the real Windows window; an existing widget can still have
        # a blank visual label. Test inside the button, away from its border.
        shot = self.screen()
        for button in (self.app.export, self.app.view_button, self.app.playbtn):
            x, y = self.origin(button)
            w, h = button.winfo_width(), button.winfo_height()
            inner = shot.crop((x + 9, y + 7, x + w - 9, y + h - 7))
            pixels = inner.getcolors(maxcolors=w * h)
            base = max(pixels)[1]
            contrasting = sum(n for n, px in pixels
                              if sum(abs(a-b) for a,b in zip(px, base)) > 180)
            assert contrasting > 20, f"Button text not visible: {button.cget('text')}"

    def frame(self,image,repeats=1):
        out = self.banner.copy()
        out.paste(image,(0,0))
        # Record only the actual editor and the step caption. Do not draw
        # an automation cursor, click flashes, controls, or a watermark.
        raw = out.tobytes()
        for _ in range(repeats):
            self.stream.write(raw)
        self.count += repeats

    def hold(self,duration):
        self.frame(self.screen(),round(FPS*duration))

    def origin(self,w):
        return w.winfo_rootx()-self.root.winfo_rootx(), w.winfo_rooty()-self.root.winfo_rooty()

    def move(self,w,x=None,y=None):
        self.update()
        ox,oy = self.origin(w)
        tx = ox + round(w.winfo_width()/2 if x is None else x)
        ty = oy + round(w.winfo_height()/2 if y is None else y)
        assert 0<=tx<WID and 0<=ty<HIGH,(tx,ty,str(w))
        self.point = (tx,ty)
        self.hold(.22)

    def click(self,w):
        self.move(w)
        w.invoke()
        self.update()

    def drag(self,w,x1,y,x2):
        x1,y,x2 = round(x1),round(y),round(x2)
        self.move(w,x1,y)
        ox,oy = self.origin(w)
        w.event_generate("<ButtonPress-1>",x=x1,y=y)
        for i in range(1,19):
            x = round(x1+(x2-x1)*(.5-.5*math.cos(math.pi*i/18)))
            self.point = (ox+x,oy+y)
            w.event_generate("<B1-Motion>",x=x,y=y,state=256)
            self.frame(self.screen())
        w.event_generate("<ButtonRelease-1>",x=x2,y=y)
        self.ready()

    def seek(self,seconds):
        tr = self.app.tracks
        x = round(tr.xpos(seconds))
        self.move(tr.canvas,x,12)
        tr.canvas.event_generate("<ButtonPress-1>",x=x,y=12)
        tr.canvas.event_generate("<ButtonRelease-1>",x=x,y=12)
        self.ready()

    def edit(self,a,b,music):
        app = self.app
        track = app.tracks
        self.chapter("01   IMPORT","Choose two videos with Add media. File dialogs are skipped here.")
        self.hold(1.4)
        with patch.object(filedialog,"askopenfilenames",return_value=(str(a),str(b))):
            self.click(control(app.library,"+ Add media"))
        self.ready()
        assert len(app.clips)==2 and app.display_image
        self.check_button_labels()
        self.hold(1.8)
        self.chapter("VIEW   WORKSPACE","Use Wide preview when you want more room for the picture.")
        app.view_menu.invoke("Wide preview")
        self.ready()
        assert not app.library.winfo_ismapped() and not app.inspector.winfo_ismapped()
        self.hold(1.7)
        self.chapter("VIEW   WORKSPACE","Tall timeline gives longer edits and more tracks room to breathe.")
        standard = app.timeline_area.winfo_height()
        app.view_menu.invoke("Tall timeline")
        self.ready()
        assert app.timeline_area.winfo_height() > standard
        self.hold(1.7)
        app.view_menu.invoke("Editing")
        self.ready()
        self.chapter("02   TRIM","Drag the end of the first clip to shorten it.")
        first = next(row for row in track.blocks if row.key==("video",0))
        self.drag(track.canvas,first.right-3,(first.top+first.bottom)/2,first.right-95)
        assert app.total<9.6
        self.hold(1.3)
        self.chapter("03   SPLIT","Move the playhead and choose Split to make a new cut.")
        self.seek(2.35)
        self.hold(.6)
        self.click(control(app.timeline_area,"Split"))
        self.ready()
        assert len(app.clips)==3
        self.hold(1.3)
        self.chapter("04   EFFECTS","Open Effects and choose Warm for just the middle clip.")
        self.click(control(app.inspector,"Effects"))
        self.hold(1.1)
        self.click(control(app.inspector,"Warm"))
        self.ready()
        assert app.clips[1]["effect"]=="Warm"
        self.hold(1.4)
        self.chapter("05   SETTINGS","Choose your theme, timeline options and export defaults.")
        self.click(app.settings_button)
        dialog = app.settings_dialog
        self.hold(1.4)
        dialog.select_page("Editing")
        self.hold(1.2)
        dialog.select_page("Export")
        self.hold(1.2)
        dialog.select_page("Appearance")
        dialog.theme_buttons["Dark"].invoke()
        dialog.apply()
        self.update()
        assert app.appearance.mode=="Dark"
        self.check_button_labels()
        self.hold(1.8)
        dialog = app.show_settings()
        dialog.theme_buttons["System"].invoke()
        dialog.apply()
        self.update()
        assert app.appearance.mode=="System"
        self.hold(1.3)
        self.chapter("06   FORMAT","Choose YouTube Shorts or Instagram Reels for a vertical video.")
        self.move(app.shape)
        app.shape.current(2)
        app.shape.event_generate("<<ComboboxSelected>>")
        self.ready()
        assert app.aspect=="9:16"
        self.hold(1.5)
        self.click(app.fill_button)
        self.ready()
        assert app.fit.get()=="fill"
        self.chapter("06   FORMAT","Crop to fill removes the bars and trims the sides.")
        self.hold(1.9)
        self.chapter("07   TITLE","Select Text and add a title at the playhead.")
        self.seek(.45)
        self.click(app.library.rail_items["Text"])
        self.hold(.7)
        self.click(control(app.library,"+  Add title"))
        self.ready()
        entry = next(child for child in children(app.inspector) if isinstance(child,tk.Text))
        self.move(entry)
        entry.focus_force()
        entry.delete("1.0","end")
        for ch in "Afterglow":
            entry.insert("end",ch)
            entry.event_generate("<KeyRelease>",keysym=ch.lower())
            self.update()
            self.hold(.1)
        entry.event_generate("<FocusOut>")
        self.ready()
        assert app.overlays[0]["text"]=="Afterglow"
        self.hold(1.5)
        self.chapter("08   MUSIC","Add a music track, then drag the ends to choose an excerpt.")
        self.seek(0)
        with patch.object(filedialog,"askopenfilename",return_value=str(music)):
            if app.compact_tools:
                self.move(app.more_btn)
                app.more.invoke("+ Music track")
                self.update()
            else:
                self.click(control(app.timeline_area,"+ Music track"))
            dialog = next(w for w in self.root.winfo_children() if isinstance(w,MusicDialog))
            self.wait(lambda: dialog.source is not None and not dialog.pending)
        self.hold(1.4)
        tl = dialog.timeline
        self.drag(tl,tl.xpos(0)-4,22,tl.xpos(1.25)-4)
        self.drag(tl,tl.xpos(tl.duration)+4,22,tl.xpos(8.35)+4)
        self.hold(.8)
        self.click(dialog.apply_button)
        self.ready()
        assert 1.15<app.music["music_start"]<1.35 and 8.2<app.music["music_end"]<8.5
        self.hold(.9)
        self.chapter("09   MOVE","Drag the middle of the song to change where it starts.")
        block = next(row for row in track.blocks if row.kind=="music")
        middle = (block.left+block.right)/2
        self.drag(track.canvas,middle,(block.top+block.bottom)/2,middle+105)
        assert .9<app.music["music_offset"]<1.3
        self.hold(1.5)
        self.chapter("10   EXPORT","Set the maximum size to 2 MB and choose Export MP4.")
        self.click(app.library.rail_items["Media"])
        self.seek(3.4)
        self.move(app.size_box)
        app.size_box.set("2")
        self.update()
        assert app.cap()==2000000
        self.hold(1.1)
        with patch.object(filedialog,"asksaveasfilename",return_value=str(EXPORT)):
            self.click(app.export)
        for _ in range(40):
            self.update()
            if not app.busy:
                break
            self.frame(self.screen())
            time.sleep(.025)
        self.ready()
        assert app.result==EXPORT and 0<EXPORT.stat().st_size<=2000000
        info = engine.probe(EXPORT)
        assert info.has_audio and info.width*16==info.height*9
        assert abs(info.duration-app.total)<.15
        self.chapter("10   EXPORT","The status bar shows the checked file size. Here is the finished clip.")
        self.move(app.status,112,app.status.winfo_height()/2)
        self.hold(2.2)
        return info


def main():
    C.windll.user32.SetProcessDPIAware()
    OUT.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        a,b,music = fixtures(folder)
        movie = folder/"walkthrough.mp4"
        # Never change the operator's personal appearance setting.
        with patch.dict(os.environ,{"LOCALAPPDATA":str(folder)}), \
             patch.object(messagebox,"showerror",side_effect=RuntimeError("Editor error in demo")):
            root = tk.Tk()
            root.overrideredirect(True)
            app = Studio(root)
            root.geometry(f"{WID}x{HIGH}+0+0")
            root.update()
            root.focus_force()
            root.update()
            args = ["ffmpeg","-nostdin","-loglevel","error","-y","-f","rawvideo","-pix_fmt","rgb24",
                    "-s",f"{WID}x{HIGH+BAR}","-r",str(FPS),"-i","pipe:0","-c:v","libx264",
                    "-preset","veryfast","-threads","3","-crf","15","-pix_fmt","yuv420p",str(movie)]
            with subprocess.Popen(args,stdin=subprocess.PIPE) as pipe:
                try:
                    film = Film(root,app,pipe.stdin)
                    info = film.edit(a,b,music)
                finally:
                    pipe.stdin.close()
                    app.dirty = False
                    app.close()
                assert pipe.wait(timeout=60)==0
        duration = film.count/FPS
        print(f"Recorded {duration:.1f}s. Joining actual export with its original audio.",flush=True)
        graph = (
            f"[0:v]setsar=1,setpts=PTS-STARTPTS[v1];"
            f"[1:a]aresample=48000,aformat=channel_layouts=stereo,volume=.27,"
            f"atrim=duration={duration:.6f},afade=t=in:d=0.5,afade=t=out:st={duration-1:.6f}:d=1,"
            f"asetpts=PTS-STARTPTS[a1];"
            f"[2:v]scale=-2:{HIGH+BAR},pad={WID}:{HIGH+BAR}:(ow-iw)/2:0:color=0x181b31,"
            f"setsar=1,fps={FPS},setpts=PTS-STARTPTS[v2];"
            f"[2:a]aresample=48000,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS[a2];"
            f"[v1][a1][v2][a2]concat=n=2:v=1:a=1[v][a]")
        ff("-i",movie,"-stream_loop","-1","-i",music,"-i",EXPORT,"-filter_complex",graph,
           "-map","[v]","-map","[a]","-c:v","libx264","-crf","16","-preset","veryfast",
           "-threads","3","-pix_fmt","yuv420p","-c:a","aac","-b:a","128k","-movflags","+faststart",DEMO)
        assert abs(engine.probe(DEMO).duration-duration-info.duration)<.3
        ff("-xerror","-i",DEMO,"-f","null","-")
        print("Demo and exported short passed playback checks.",flush=True)


if __name__=="__main__":
    main()
