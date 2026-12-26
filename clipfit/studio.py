"""ClipFit Free timeline editor. Keep UI and media processing on separate threads."""
from __future__ import annotations

from collections import OrderedDict
from copy import deepcopy
from io import BytesIO
from pathlib import Path
import math
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from uuid import uuid4

from PIL import Image, ImageOps, ImageTk
from . import captions, engine, media_import, preferences, project, sequence, soundtools, stock, mixer, windowed
from .icons import icon
from .inspector import Inspector
from .library_panel import LibraryPanel
from .music import MusicDialog
from .player import Player
from .proxy_cache import ProxyCache
from .motion_dialog import MotionDialog
from .timeline import stamp, timecode
from .tracks import Tracks
from .ui import ClipFitApp, label, open_video
from .appearance import Appearance, colors, display_scale, enable_system_dpi


def button(parent, text, command, style="White", **kwargs):
    return ttk.Button(parent, text=text, style=style+".TButton", command=command,
                      width=kwargs.pop('width', -1), cursor="hand2", **kwargs)


def thumbnail(path):
    data=engine.thumbnail(path, width=184)
    with Image.open(BytesIO(data)) as im:
        return ImageOps.fit(im.convert('RGB'),(104,58),Image.Resampling.LANCZOS)


def prepare(sources, temp, *, photo_duration=5.0, stop=None):
    results=[]
    for path in sources:
        engine._check_cancel(stop)
        path=media_import.local_media_path(path)
        kind=media_import.image_kind(path)
        original=path.name
        if kind in ("still", "animation"):
            target=temp/(uuid4().hex[:8]+' '+path.stem[:80]+'.mp4')
            if kind=="still":
                project.photo_clip(path, target, duration=photo_duration)
            else:
                media_import.animation_clip(path, target, stop)
            path=target
        clip=project.new_clip(path)
        if kind in ("still", "animation"):
            clip.update(photo=(kind=="still"), generated=True, source=original)
        results.append((clip,thumbnail(path)))
    return results


def prepare_import(sources, temp, stop, *, photo_duration=5.0):
    clips, _, skipped = prepare_drop(sources, temp, stop, photo_duration=photo_duration,
                                     accept_audio=False)
    return clips, skipped


def prepare_drop(sources, temp, stop, *, photo_duration=5.0, accept_audio=True):
    """Accept readable selections without losing them when a sibling fails."""
    clips, audio, skipped = [], [], []
    for source in sources:
        if stop.is_set():
            raise engine.Cancelled("Import cancelled.")
        try:
            clips.extend(prepare((source,), temp, photo_duration=photo_duration, stop=stop))
        except engine.Cancelled:
            raise
        except (engine.ClipFitError, OSError, ValueError, subprocess.SubprocessError,
                Image.DecompressionBombError) as exc:
            if accept_audio:
                duration = media_import.audio_only_duration(source)
                if duration is not None:
                    audio.append((Path(source).resolve(), duration))
                    continue
            # Include the selected filename but not an entire directory or raw command.
            message = str(exc) if isinstance(exc, engine.ClipFitError) else (
                "Could not read this video or photo. Check that the file is complete."
            )
            skipped.append((Path(source).name, message))
    if stop.is_set():
        raise engine.Cancelled("Import cancelled.")
    return clips, audio, skipped


WORKSPACES = {
    "Editing": (True, True, False),
    "Wide preview": (False, False, False),
    "Tall timeline": (True, True, True),
}


def timeline_height(window_height, scale, tall=False):
    standard = min(round(252 * scale),
                   max(round(190 * min(scale, 1.25)), round(window_height * .31)))
    if not tall:
        return standard
    # Grow the editing surface without squeezing out the viewer.
    return max(standard, min(round(410 * scale), round(window_height * .48),
                             window_height - round(210 * min(scale, 1.5))))


def bounded_timeline_height(window_height, scale, requested):
    lower=min(round(180*scale),round(window_height*.31))
    upper=max(lower,min(round(window_height*.62),window_height-round(220*min(scale,1.5))))
    return max(lower,min(upper,int(requested)))


def preview_edge(view_width, view_height, frame_width, frame_height):
    """Fit a paused preview to the viewer's physical pixels, up to 2K."""
    fitted = min(view_width / frame_width, view_height / frame_height)
    return max(50, min(2048, int(fitted * max(frame_width, frame_height))))


def window_sizes(width, height, scale):
    """Native pixel sizes: reserve space for the Windows title bar and taskbar."""
    available = max(1, width - round(36 * scale)), max(1, height - round(94 * scale))
    minimum = min(round(934 * scale), available[0]), min(round(610 * scale), available[1])
    initial = min(round(1320 * scale), available[0]), min(round(824 * scale), available[1])
    return minimum, initial


class Studio:
    def __init__(self,root):
        self.root=root
        self.colors=colors(root)
        root.title("ClipFit Free")
        root.configure(bg=self.colors.BG)
        self.scale = display_scale(root)
        minimum, size = window_sizes(root.winfo_screenwidth(), root.winfo_screenheight(), self.scale)
        root.minsize(*minimum)
        root.maxsize(8192,8192)
        root.geometry(f"{size[0]}x{size[1]}")
        self.bin_width = round(324 * self.scale)
        self.inspector_width = round(264 * self.scale)
        self.show_library=tk.BooleanVar(root,value=True)
        self.show_inspector=tk.BooleanVar(root,value=True)
        self.tall_timeline=tk.BooleanVar(root,value=False)
        self.show_timecode=tk.BooleanVar(root,value=False)
        self.timeline_custom=None
        self.timeline_drag=None
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.clips,self.overlays,self.music=[],[],{}
        self.layers,self.songs=[],[]
        self.markers=[]
        self.frames=OrderedDict()
        self.items,self.photos={},{}
        self.history,self.future=[],[]
        self.selected=(None,0)
        self.path=self.result=None
        self.dirty=False
        self.events=queue.SimpleQueue()
        self.temp=Path(tempfile.mkdtemp(prefix='clipfit-studio-'))
        self.preview_dirs=[self.temp]
        self.proxy_cache=ProxyCache(self.temp / "preview-segments")
        self.position=0.
        self.prefs=preferences.load_preferences()
        self.settings_dialog=None
        self.layout=tk.StringVar(value=self.prefs.layout)
        self.fit=tk.StringVar(value=self.prefs.fit)
        self.limit=tk.StringVar(value=self.prefs.limit_mb)
        self.busy=self.closing=self.full=False
        self.locks=set()
        self.unmuted_volume=1.
        self.display_image=self.request=self.rendered=None
        self.drawing=False
        self.frame_worker=None
        self.last_snapshot=None
        self.timer=self.refit=None
        self.proxy=None
        self.proxy_span=None
        self.next_preview=None
        self.next_ready=None
        self.waiting_next=False
        self.preview_job=None
        self.revision=0
        self.player=Player(root,self.play_frame,self.ended,self.error)
        ClipFitApp._styles(self)
        style = ttk.Style(root)
        style.configure("TCombobox", padding=(5, 5), arrowsize=round(13 * self.scale))
        style.configure("Header.TCombobox", padding=(8, 6), arrowsize=round(13 * self.scale))
        root.option_add("*TCombobox*Listbox.font",("Segoe UI",10))
        self._header()
        self._footer()
        self._timeline()
        self._workspace()
        self._show_framing()
        self._bindings()
        self.sync()
        self.appearance=Appearance(self)
        self.poll_id=root.after(18,self.poll)

    @property
    def total(self):
        return project.duration(self.clips)

    @property
    def aspect(self):
        return project.LAYOUTS[self.layout.get()]

    def _header(self):
        head=self.header=tk.Frame(self.root,bg=self.colors.PAPER,padx=14,pady=11)
        head.pack(fill='x')
        base=Path(sys.executable).parent if getattr(sys,"frozen",False) else Path(__file__).resolve().parents[1]/'packaging'
        logo=base/'assets'/'Square150x150Logo.png'
        if logo.is_file():
            mark=tk.PhotoImage(file=str(logo))
            self.root.iconphoto(True,mark)
            side = round(34 * self.scale)
            with Image.open(logo) as image:
                self.brand = ImageTk.PhotoImage(image.convert("RGBA").resize(
                    (side, side), Image.Resampling.LANCZOS), master=self.root)
            tk.Label(head,bg=self.colors.PAPER,image=self.brand).pack(side="left",padx=(0,9))
        self.wordmark = label(head, "ClipFit Free", 14, bold=True)
        self.wordmark.pack(side="left")
        self.menu=tk.Menu(head,tearoff=0)
        for name,callback in [('New project',self.new),('Open project…',self.open_project),
                ('Save project',self.save),('Save project as…',lambda:self.save(True)),
                ('Add media…',self.choose),('Insert at playhead…',lambda:self.choose(True)),
                ('Save current frame…',self.snapshot),('Keyboard shortcuts',self.help)]:
            self.menu.add_command(label=name,command=callback)
        b=button(head,'Project  ▾',lambda:self.menu.tk_popup(b.winfo_rootx(),b.winfo_rooty()+b.winfo_height()))
        b.pack(side='left',padx=(10,4))
        self.settings_button=button(head,"Settings",self.show_settings)
        self.settings_button.pack(side="left")
        self.export=button(head,'Export MP4',lambda:self.render('export'),'Action')
        self.export.pack(side='right',padx=(10,0))
        label(head,'MB',10,self.colors.MUTED).pack(side='right',padx=(3,0))
        self.size_box=ttk.Combobox(head,style='Header.TCombobox',textvariable=self.limit,values=('10','25','50','100','250','500'),
                                  font=('Segoe UI',10),width=6)
        self.size_box.pack(side='right')
        label(head,'Max',10,self.colors.MUTED).pack(side='right',padx=(11,4))
        self.shape=ttk.Combobox(head,style='Header.TCombobox',textvariable=self.layout,values=tuple(project.LAYOUTS),state='readonly',
                                font=('Segoe UI',10),width=22)
        self.shape.pack(side='right')
        self.shape.bind('<<ComboboxSelected>>',lambda _:self.reframe())
        self.limit.trace_add('write',lambda *_:self.size_changed())
        self.preview_btn=button(head,'Preview 5s',lambda:self.render('preview'),'Light')
        self.preview_btn.pack(side='right',padx=(2,10))
        tk.Frame(self.root,bg=self.colors.BORDER,height=1).pack(fill='x')

    def show_settings(self):
        if self.busy:
            return None
        if self.settings_dialog is not None and self.settings_dialog.winfo_exists():
            self.settings_dialog.lift()
            self.settings_dialog.focus_set()
        else:
            self.settings_dialog=preferences.SettingsDialog(
                self.root, self.prefs, self.appearance.mode, self.apply_settings)
        return self.settings_dialog

    def apply_settings(self, prefs, theme):
        # Defaults are for new imports/projects, not the active project's export.
        previous=getattr(self,"prefs",None)
        self.prefs=prefs
        if previous is not None and previous.preview_quality != prefs.preview_quality:
            self.pause()
            self.revision+=1
            if self.proxy:
                try:self.proxy.unlink(missing_ok=True)
                except OSError:pass
                self.proxy=None
                self.proxy_span=None
            self.request_frame()
        self.tracks.set_thumbnails_visible(prefs.show_thumbnails)
        if theme != self.appearance.mode and not self.appearance.set(theme):
            self.say("Settings saved. The theme changed for this session but could not be saved.")
            return
        self.say("Settings saved. Preview and compression quality apply to current and future work.")

    def _footer(self):
        f=self.footer=tk.Frame(self.root,bg=self.colors.BG,padx=12,pady=4)
        f.pack(side='bottom',fill='x')
        self.status=label(f,"Add a video or photo to begin.",9,self.colors.MUTED,bg=self.colors.BG,width=1)
        self.status.pack(side='left',fill='x',expand=True)
        self.open_result=button(f,"Open video",lambda:self.play_file(self.result),"Light")
        self.stats=label(f,"",9,self.colors.MUTED,bg=self.colors.BG)
        self.stats.pack(side='right')

    def _timeline(self):
        frame=self.timeline_area=tk.Frame(self.root,bg=self.colors.PAPER,height=232)
        frame.pack(side='bottom',fill='x',padx=9)
        frame.pack_propagate(False)
        grip=tk.Frame(frame,height=max(4,round(5*self.scale)),bg=self.colors.BORDER,cursor="sb_v_double_arrow")
        grip.pack(fill="x")
        grip.bind("<ButtonPress-1>",self.begin_timeline_resize)
        grip.bind("<B1-Motion>",self.drag_timeline_resize)
        grip.bind("<ButtonRelease-1>",lambda _:setattr(self,"timeline_drag",None))
        grip.bind("<Double-Button-1>",lambda _:self.reset_timeline_resize())
        toolbar=tk.Frame(frame,bg=self.colors.PAPER,padx=7,pady=4)
        toolbar.pack(fill='x')
        self.scissors=icon('Split',True,round(16 * self.scale),master=self.root)
        self.extra_tools = []
        self.compact_tools = False
        for text,func in [('Undo',self.undo),('Redo',self.redo),('Split',self.split),
                          ('Duplicate',self.duplicate),('Delete',self.remove),
                          ('+ Video track',self.add_layer),('+ Music track',self.add_song),('Watermark',self.watermark_menu)]:
            b=button(toolbar,text,func,'Tool')
            if text=='Split':
                self.split_button=b
                b.configure(image=self.scissors,compound='left',text='  Split')
            if text in ("+ Video track", "+ Music track", "Watermark"):
                self.extra_tools.append((b, func))
            if text=='Watermark':
                self.mark_button=b
            b.pack(side='left',padx=1)
        self.more=tk.Menu(toolbar,tearoff=0)
        self.snap=tk.BooleanVar(self.root,value=False)
        self.more.add_checkbutton(label="Snap layer and audio to edit points",variable=self.snap,
                                  command=lambda:setattr(self.tracks,"snap_enabled",self.snap.get()))
        self.more.add_separator()
        for name,action in [('Insert videos here…',lambda:self.choose(True)),
                 ('Lock or unlock selected track',self.toggle_lock),('Mute or restore sound',self.mute),
                 ('Edit selected music…',self.sound),('Audio mixer…',self.audio_mixer),('Record voice-over…',self.voice),
                 ('Layer motion keyframes…',self.layer_motion),
                 ('Add or rename timeline marker…',self.add_marker),
                 ('Remove marker near playhead',self.remove_marker),
                 ('Previous edit point',lambda:self.jump_edit(-1)),('Next edit point',lambda:self.jump_edit(1)),
                 ('Trim main clip start to playhead',lambda:self.trim_main_to_head('start')),
                 ('Trim main clip end to playhead',lambda:self.trim_main_to_head('end')),
                 ('Detach audio…',self.detach),('Reset selected clip',self.reset_clip),
                 ('Save frame…',self.snapshot)]:
            self.more.add_command(label=name,command=action)
        self.more_btn = button(toolbar, "More  ▾", lambda: self.more.tk_popup(
            self.more_btn.winfo_rootx(), self.more_btn.winfo_rooty() + self.more_btn.winfo_height()))
        self.more_btn.pack(side='left')
        for name,factor in [('+',1.5),('Fit',0),('−',1/1.5)]:
            button(toolbar,name,lambda n=factor:self.tracks.zoom(n),'Light').pack(side='right',padx=1)
        tk.Frame(frame,bg=self.colors.BORDER,height=1).pack(fill='x')
        self.tracks=Tracks(frame,self.select,self.seek,self.trim,self.reorder,on_music_move=self.move_music,on_offset=self.move_extra)
        self.tracks.pack(fill='both',expand=True)
        self.tracks.set_thumbnails_visible(self.prefs.show_thumbnails)

    def _workspace(self):
        body=self.body=tk.Frame(self.root,bg=self.colors.BG)
        body.pack(fill='both',expand=True,padx=9,pady=9)
        body.rowconfigure(0,weight=1)
        body.columnconfigure(0,minsize=self.bin_width)
        body.columnconfigure(1,weight=1)
        body.columnconfigure(2,minsize=self.inspector_width)
        self.library=LibraryPanel(body,self.invoke)
        self.library.grid(row=0,column=0,sticky='nsew')
        self.library.pack_propagate(False)
        right=self.inspector=Inspector(body,self.update)
        right.grid(row=0,column=2,sticky='nsew')
        right.pack_propagate(False)
        mid=self.center=tk.Frame(body,bg=self.colors.PAPER,padx=8,pady=7)
        mid.grid(row=0,column=1,sticky='nsew',padx=8)
        top=tk.Frame(mid,bg=self.colors.PAPER)
        top.pack(fill='x',pady=(0,6))
        self.name=label(top,'Preview',10,self.colors.INK,True,width=1)
        self.name.pack(side='left',fill='x',expand=True)
        self.view_menu=tk.Menu(top,tearoff=0)
        for mode in WORKSPACES:
            self.view_menu.add_command(label=mode,command=lambda value=mode:self.apply_workspace(value))
        self.view_menu.add_separator()
        self.view_menu.add_checkbutton(label="Media panel",variable=self.show_library,command=self.arrange_workspace)
        self.view_menu.add_checkbutton(label="Inspector panel",variable=self.show_inspector,command=self.arrange_workspace)
        self.view_menu.add_checkbutton(label="Taller timeline",variable=self.tall_timeline,command=self.reset_timeline_resize)
        self.view_menu.add_checkbutton(label="Frame timecode (30 fps)",variable=self.show_timecode,command=self.show_time)
        self.view_button=button(top,"View  ▾",lambda:self.view_menu.tk_popup(
            self.view_button.winfo_rootx(),self.view_button.winfo_rooty()+self.view_button.winfo_height()))
        self.view_button.pack(side='right',padx=(4,0))
        self.fit_button=button(top,'Fit',lambda:self.reframe('fit'),'Light')
        self.fill_button=button(top,'Crop to fill',lambda:self.reframe('fill'),'Light')
        self.control=tk.Frame(mid,bg=self.colors.PAPER)
        self.control.pack(fill='x',side='bottom',pady=(6,0))
        transport=tk.Frame(self.control,bg=self.colors.PAPER)
        transport.pack(side='left')
        self.prev_frame_button=button(transport,'Prev',lambda:self.step_frame(-1),'Tool',width=4)
        self.prev_frame_button.pack(side='left',padx=(0,3))
        self.playbtn=button(transport,'Play',self.play,'Action',width=5)
        self.playbtn.pack(side='left')
        self.next_frame_button=button(transport,'Next',lambda:self.step_frame(1),'Tool',width=4)
        self.next_frame_button.pack(side='left',padx=(3,0))
        self.clock=label(self.control,'00:00 / 00:00',9,self.colors.MUTED,width=1)
        self.bigbutton=button(self.control,'Full',self.fullscreen)
        self.bigbutton.pack(side='right')
        self.clock.pack(side='left',padx=8, fill='x', expand=True)
        self.canvas=tk.Canvas(mid,bg='#12151c',width=120,height=110,cursor='hand2',highlightthickness=0)
        self.canvas.pack(fill='both',expand=True)
        self.canvas.bind('<Button-1>',lambda _:self.play() if self.clips else self.choose())
        self.canvas.bind('<Configure>',self.resize)
        self.root.bind('<Configure>',self.resize_body,add='+')
        try:
            self.root.drop_target_register('DND_Files')
            self.root.dnd_bind('<<Drop>>',self.drop)
            self.drop_enabled=True
        except (AttributeError,tk.TclError):
            self.drop_enabled=False

    def resize_body(self, e):
        if e.widget is not self.root:
            return
        width = e.width / self.scale
        title = "⚙" if width < 1060 else "Settings"
        if self.settings_button["text"] != title:
            self.settings_button.configure(text=title)
        name = "ClipFit Free" if width >= 990 else "ClipFit" if width >= 885 else ""
        if self.wordmark["text"] != name:
            self.wordmark.configure(text=name)

        # On small laptops keep zoom, playback and export reachable. Less
        # common track commands remain available from More and the keyboard.
        compact = width < 1010
        if compact != self.compact_tools:
            self.compact_tools = compact
            if compact:
                self.more.insert_separator(0)
                for control, action in reversed(self.extra_tools):
                    control.pack_forget()
                    self.more.insert_command(0, label=control["text"], command=action)
            else:
                self.more.delete(0, len(self.extra_tools))
                for control, _ in self.extra_tools:
                    control.pack(side="left", padx=1, before=self.more_btn)

        self.resize_timeline(e.height)

    def resize_timeline(self, height):
        target=timeline_height(height,self.scale,self.tall_timeline.get())
        custom=getattr(self,"timeline_custom",None)
        if custom is not None:
            target=bounded_timeline_height(height,self.scale,custom)
        if int(self.timeline_area["height"]) != target:
            self.timeline_area.configure(height=target)

    def begin_timeline_resize(self,event):
        self.timeline_drag=(event.y_root,int(self.timeline_area["height"]))

    def drag_timeline_resize(self,event):
        if self.timeline_drag is None:return
        origin,height=self.timeline_drag
        self.timeline_custom=height+origin-event.y_root
        self.resize_timeline(self.root.winfo_height())

    def reset_timeline_resize(self):
        self.timeline_custom=None
        self.arrange_workspace()

    def apply_workspace(self, name):
        self.timeline_custom=None
        library, inspector, tall=WORKSPACES[name]
        self.show_library.set(library)
        self.show_inspector.set(inspector)
        self.tall_timeline.set(tall)
        self.arrange_workspace()

    def arrange_workspace(self):
        rows=((self.library,self.show_library,0,self.bin_width),
              (self.inspector,self.show_inspector,2,self.inspector_width))
        for panel, state, column, width in rows:
            visible=bool(state.get()) and not self.full
            (panel.grid if visible else panel.grid_remove)()
            self.body.columnconfigure(column,minsize=width if visible else 0)
        self.resize_timeline(self.root.winfo_height())

    def step_frame(self, direction):
        if not self.clips or self.busy:
            return
        self.seek(self.position+direction/sequence.FPS)

    def resize(self,_):
        self.draw()
        if self.refit:
            self.root.after_cancel(self.refit)
        self.refit=self.root.after(125,self.request_frame)

    def fullscreen(self):
        if self.busy:return
        self.full=not self.full
        self.pause()
        self.root.attributes('-fullscreen',self.full)
        self.bigbutton.configure(text="Exit full" if self.full else "Full")
        if self.full:
            self.header.pack_forget()
            self.timeline_area.pack_forget()
        else:
            self.header.pack(before=self.body,fill='x')
            self.timeline_area.pack(before=self.body,side='bottom',fill='x',padx=9)
        # Leaving full screen restores the user's workspace, not always both panels.
        self.arrange_workspace()

    def _bindings(self):
        keys={'<Control-o>':self.choose,'<Control-s>':self.save,'<Control-i>':lambda:self.choose(True),
              '<Control-b>':self.split,'<Control-d>':self.duplicate,'<Control-z>':self.undo,
              '<Control-y>':self.redo,'<Control-Return>':lambda:self.render('export'),
              '<Control-m>':self.add_song,'<Control-comma>':self.show_settings,'<F11>':self.fullscreen,'<space>':self.play,
              '<Delete>':self.remove,'<Escape>':self.escape,
              '<Left>':lambda:self.step_frame(-1),'<Right>':lambda:self.step_frame(1),
              '<Home>':lambda:self.seek(0),'<End>':lambda:self.seek(self.total),
              '<Control-Shift-M>':self.add_marker,
              '<Alt-Left>':lambda:self.jump_edit(-1),'<Alt-Right>':lambda:self.jump_edit(1),
              '<Control-Shift-Q>':lambda:self.trim_main_to_head('start'),
              '<Control-Shift-W>':lambda:self.trim_main_to_head('end')}
        def key(e,func):
            widget_class=e.widget.winfo_class()
            if widget_class in ('TButton','Button') and e.keysym=='space':
                return
            if widget_class in ('TEntry','Entry','Text','TCombobox','Spinbox','TSpinbox') and e.keysym not in ('Escape','F11','comma'):
                return
            if not self.busy:
                func()
                return 'break'
        for name,func in keys.items():
            self.root.bind(name,lambda e,f=func:key(e,f))

    def escape(self):
        if self.full:self.fullscreen()
        else:self.pause()

    def help(self):
        messagebox.showinfo("Editing shortcuts",
            "Ctrl+O    Add media\nCtrl+I     Insert at playhead\nCtrl+B    Split\nCtrl+D    Duplicate\n"
            "Ctrl+M    Add or trim music\nCtrl+,    Settings\nCtrl+Z    Undo\nCtrl+Y    Redo\n"
            "Space    Play or pause\nLeft/Right    Previous or next frame\nF11        Full screen\nCtrl+S    Save project\nCtrl+Enter    Export MP4\n\n"
            "Home/End    Start or end of project\nAlt+Left/Right    Previous or next edit point\n"
            "Ctrl+Shift+Q/W    Trim main clip to playhead\n\n"
            "Drag the ends of a clip to trim. Drag the middle of a clip to move it.",parent=self.root)

    def say(self,text):
        self.status.configure(text=text)

    def error(self,reason):
        self.pause()
        self.say('Check your settings and try again.')
        messagebox.showerror("ClipFit Free",str(reason),parent=self.root)

    def play_file(self,path):
        try:open_video(path)
        except OSError as e:self.error(e)

    def cap(self):
        try:
            size=float(self.limit.get().strip())
            if math.isfinite(size) and 0.000001<=size<=100000:return int(size*1_000_000)
        except ValueError:pass
        raise ValueError('Enter a positive maximum file size in MB.')

    def size_changed(self):
        if not hasattr(self,'stats'):return
        self.update_stats()
        self.dirty=bool(self.clips)

    def update_stats(self):
        try:cap=self.cap()
        except ValueError:
            self.stats.configure(text='Enter a size in MB',fg=self.colors.WARN)
            return
        n=len(self.clips)
        text=f"{n} clip{'s' if n!=1 else ''}    ·    {stamp(self.total)}    ·    Up to {cap/1e6:g} MB"
        warn=None
        if self.total and cap*8/self.total<350000:warn='Low detail risk. Shorten the video or raise the size.'
        if self.layout.get().startswith('YouTube Shorts') and self.total>180:
            warn='Over 3 minutes. Trim for a Short.'
        self.stats.configure(text=warn or text,fg=self.colors.WARN if warn else self.colors.MUTED)

    def _show_framing(self):
        if self.aspect=='original':
            self.fit_button.pack_forget()
            self.fill_button.pack_forget()
        else:
            self.fill_button.pack(side='right',padx=1)
            self.fit_button.pack(side='right',padx=1)
            for b,v in [(self.fill_button,'fill'),(self.fit_button,'fit')]:
                b.configure(style='Action.TButton' if self.fit.get()==v else 'Light.TButton')

    def reframe(self,method=None):
        if method:self.fit.set(method)
        self._show_framing()
        if self.aspect!='original':
            self.say('Fit keeps the whole picture. Crop to fill trims the edges.')
        self.changed()

    def record(self,key=None):
        now=time.monotonic()
        if key is None or not self.last_snapshot or key!=self.last_snapshot[0] or now-self.last_snapshot[1]>.65:
            self.history.append(self.history_entry())
            del self.history[:-60]
        self.last_snapshot=(key,now)
        self.future.clear()

    def state(self):
        return deepcopy((self.clips,self.overlays,self.music,self.layers,self.songs,self.selected,self.position,self.markers))

    def history_entry(self):
        return self.state(), self.locks.copy(), self.unmuted_volume

    def restore(self,src,dest):
        if not src or self.busy:return
        dest.append(self.history_entry())
        snapshot,self.locks,self.unmuted_volume=src.pop()
        self.clips,self.overlays,self.music,self.layers,self.songs,self.selected,self.position,self.markers=snapshot
        self.last_snapshot=None
        self.changed()

    def undo(self):self.restore(self.history,self.future)
    def redo(self):self.restore(self.future,self.history)

    def changed(self):
        self.pause()
        self.dirty=True
        self.revision+=1
        self.frames.clear()
        for key,group in (('offset',self.layers),('music_offset',self.songs)):
            for track in group:
                if track.get(key,0)>=self.total:track[key]=max(0.,self.total-.05)
        if self.music.get('music_offset',0)>=self.total and self.music.get('music'):
            self.music['music_offset']=max(0.,self.total-.05)
        if self.proxy:
            try:self.proxy.unlink(missing_ok=True)
            except OSError:pass
            self.proxy=None
            self.proxy_span=None
        self.result=None
        self.open_result.pack_forget()
        self.sync()

    def selected_data(self):
        k,i=self.selected
        if k=='video' and i<len(self.clips):return self.clips[i]
        if k=='text' and i<len(self.overlays):return self.overlays[i]
        if k=='music' and self.music.get('music'):return self.music
        if k=='layer' and i<len(self.layers):return self.layers[i]
        if k=='song' and i<len(self.songs):return self.songs[i]
        return {}

    def show_selection(self):
        k,i=self.selected
        data=self.selected_data()
        self.inspector.update_selection(k,i,data,self.total,self.photos.get(data.get('path')))
        self.name.configure(text=('Preview' if not self.clips else self.clips[project.locate(self.clips,self.position)[0]]['path'].name))

    def select(self,kind,index):
        self.selected=(kind,index)
        self.show_selection()
        self.say('Track locked. Choose More to unlock.' if self.lock_key(kind,index) in self.locks else
                 {'song':'Drag the song to move it. Drag the ends to trim.',
                  'layer':'Drag the layer to move it. Resize and position it on the right.',
                  'music':'Drag the song to reposition it. Drag its ends to trim.',
                  'text':'Edit text on the right or drag it to change its timing.',
                  'video':'Drag the ends to trim or drag a clip to move it.'}.get(kind,''))

    def sync(self):
        self.position=max(0.,min(self.total,self.position))
        self.tracks.update_project(self.clips,self.overlays,self.music,self.selected,self.photos,layers=self.layers,songs=self.songs,markers=self.markers)
        self.library.refresh(self.items,self.photos,self.overlays)
        self.show_selection()
        self.root.title("ClipFit Free   ·   "+(self.path.stem if self.path else 'Untitled project'))
        self.update_stats()
        for b in (self.preview_btn,self.export,self.playbtn,self.prev_frame_button,self.next_frame_button):
            b.state(['!disabled'] if self.clips else ['disabled'])
        self.seek(self.position)

    def lock_key(self,k,index=None):
        # Main video clips and captions each share one row. Every secondary
        # video and music layer has its own independent row and lock.
        if k not in ('layer','song'):return k
        return (k,self.selected[1] if index is None else index)

    def forget_row(self,kind,index):
        (self.songs if kind=='song' else self.layers).pop(index)
        self.locks={(kind,key[1]-1) if isinstance(key,tuple) and key[0]==kind and key[1]>index
                    else key for key in self.locks if key!=(kind,index)}

    def locked(self,k,index=None):
        if self.busy:return True
        if self.lock_key(k,index) in self.locks:
            self.say('This track is locked. Open More to unlock it.')
            return True
        return False

    def toggle_lock(self):
        k=self.selected[0]
        if k:
            key=self.lock_key(k)
            self.locks.symmetric_difference_update({key})
            self.last_snapshot=None
            self.say(k.capitalize()+' track '+('locked.' if key in self.locks else 'unlocked.'))

    def layer_motion(self):
        kind,index=self.selected
        if kind!="layer" or not 0<=index<len(self.layers):
            return self.say("Select a video layer to animate its position.")
        if self.locked(kind,index):return
        self.pause()
        c=self.layers[index]
        source_time=max(c["start"],min(c["end"],c["start"]+(self.position-c["offset"])*c["speed"]))
        def apply(points):
            if index>=len(self.layers) or self.layers[index] is not c or self.locked(kind,index):
                return
            if c.get("motion",[]) == points:return
            self.record()
            c["motion"]=points
            self.changed()
            self.say(f"Saved {len(points)} layer position keyframes.")
        MotionDialog(self.root,c,source_time,apply)

    def jump_edit(self,direction):
        if not self.clips or self.busy:return
        points=project.edit_points(self.clips,self.layers,self.overlays,self.songs,self.music,getattr(self,"markers",[]))
        if direction<0:
            target=next((t for t in reversed(points) if t<self.position-.001),0.)
        else:
            target=next((t for t in points if t>self.position+.001),self.total)
        self.seek(target)

    def add_marker(self):
        if self.busy or not self.clips:return
        self.pause()
        t=round(self.position,3)
        existing=next((row for row in self.markers if abs(row["time"]-t)<.001),None)
        name=simpledialog.askstring("Timeline marker","Marker label (up to 48 characters):",
                                    initialvalue=existing["label"] if existing else "Marker",parent=self.root)
        if name is None:return
        try:
            points=project.normalize_markers([row for row in self.markers if row is not existing]+[dict(time=t,label=name)])
        except ValueError as exc:return self.say(str(exc))
        if points==self.markers:return
        self.record()
        self.markers=points
        self.dirty=True
        self.tracks.set_markers(points)
        self.say("Marker saved at "+stamp(t))

    def remove_marker(self):
        if self.busy or not self.markers:return
        row=min(self.markers,key=lambda item:abs(item["time"]-self.position))
        if abs(row["time"]-self.position)>.15:
            return self.say("Move the playhead near a marker to remove it.")
        self.record()
        self.markers=[item for item in self.markers if item is not row]
        self.dirty=True
        self.tracks.set_markers(self.markers)
        self.say("Timeline marker removed.")

    def trim_main_to_head(self,edge):
        if not self.clips or self.busy or self.locked("video"):return
        if edge not in ("start","end"):return
        index,at=project.locate(self.clips,self.position)
        c=self.clips[index]
        if min(at-c["start"],c["end"]-at)<min(.04,c["end"]-c["start"]):
            return self.say("Place the playhead inside a main clip to trim.")
        self.record()
        c[edge]=at
        self.selected=("video",index)
        self.position=project.duration(self.clips[:index])
        if edge=="end":self.position+=project.length(c)
        self.changed()
        self.say("Trimmed main clip. Other tracks stay at their project times.")

    def update(self,kind,index,changes):
        if changes.get('motion_edit') and (kind,index)==self.selected:return self.layer_motion()
        if changes.get('edit'):return self.sound()
        if self.locked(kind,index):
            self.root.after_idle(self.sync)
            return
        if (kind,index)!=self.selected:return
        self.record((kind,index,tuple(changes)))
        self.selected_data().update(changes)
        if kind=='layer':
            c=self.layers[index]
            if not c['offset']<=self.position<c['offset']+project.length(c):
                self.position=c['offset']
        if kind=='video' and ('start' in changes or 'end' in changes):
            self.position=project.duration(self.clips[:index])
            if 'start' not in changes:self.position+=max(0.,project.length(self.clips[index])-.05)
        self.changed()

    def trim(self,kind,index,start,end):
        if self.locked(kind,index) or start>=end:
            self.sync()
            return
        self.record()
        if kind=='music':
            offset=max(0.,self.music.get('music_offset',0)+start-self.music.get('music_start',0))
            self.music.update(music_start=start,music_end=end,music_offset=offset)
        elif kind=='layer':
            c=self.layers[index]
            c.update(offset=max(0.,c['offset']+(start-c['start'])/c['speed']),start=start,end=end)
            self.position=c['offset']
        elif kind=='song':
            m=self.songs[index]
            m.update(music_offset=max(0.,m.get('music_offset',0.)+start-m['music_start']),music_start=start,music_end=end)
        else:
            (self.clips if kind=='video' else self.overlays)[index].update(start=start,end=end)
        self.changed()

    def move_extra(self,kind,index,seconds):
        if self.locked(kind,index):return self.sync()
        self.record()
        track,key=(self.layers[index],'offset') if kind=='layer' else (self.songs[index],'music_offset')
        track[key]=max(0.,min(self.total-.05,seconds))
        self.say('Track starts at '+stamp(track[key]))
        if kind=='layer':self.position=min(self.total,track[key]+.03)
        self.changed()

    def move_music(self,seconds):
        if self.locked('music'):return self.sync()
        self.record()
        self.music['music_offset']=max(0.,min(self.total-.01,seconds))
        self.say('Music starts at '+stamp(self.music['music_offset']))
        self.changed()

    def reorder(self,a,b):
        if self.locked('video'):return self.sync()
        if a==b:return
        self.record()
        self.clips.insert(b,self.clips.pop(a))
        self.selected=('video',b)
        self.position=project.duration(self.clips[:b])
        self.changed()

    def cut_at_head(self):
        if not self.clips or self.position>=self.total-.02:return len(self.clips)
        index,at=project.locate(self.clips,self.position)
        c=self.clips[index]
        if at-c['start']<.04:return index
        if c['end']-at<.04:return index+1
        self.clips.insert(index+1,dict(c,start=at,transition='Cut'))
        c['end']=at
        return index+1

    def split(self):
        k,i=self.selected
        if k in ('layer','music','song','text'):
            if self.locked(k):return
            c=self.selected_data()
            offset=c.get('offset',0.) if k=='layer' else c.get('music_offset',0.)
            a,b=('music_start','music_end') if k in ('music','song') else ('start','end')
            if k=='text':offset=c['start']
            at=c[a]+(self.position-offset)*c.get('speed',1.)
            if min(at-c[a],c[b]-at)<.04:
                return self.say('Place the playhead inside the selected item to split it.')
            self.record()
            other=c.copy()
            other[a]=at
            c[b]=at
            if k=='layer':
                other.update(offset=self.position,transition='Cut')
                self.layers.append(other)
                self.selected=('layer',len(self.layers)-1)
            elif k=='text':
                self.overlays.append(other)
                self.selected=('text',len(self.overlays)-1)
            else:
                other.pop('original_volume',None)
                other['music_offset']=self.position
                self.songs.append(other)
                self.selected=('song',len(self.songs)-1)
            self.changed()
            return
        if self.locked('video') or not self.clips:return
        i,at=project.locate(self.clips,self.position)
        if min(at-self.clips[i]['start'],self.clips[i]['end']-at)<.04:
            self.say('Move the playhead inside the clip before splitting.')
            return
        self.record()
        self.selected=('video',self.cut_at_head())
        self.say('Clip split. Select either part to edit it.')
        self.changed()

    def remove(self):
        k,i=self.selected
        if not k or self.locked(k):return
        self.record()
        if k=='music':self.music={'original_volume':self.music.get('original_volume',1.)}
        elif k in ('song','layer'):self.forget_row(k,i)
        elif k=='video':
            self.clips.pop(i)
            if not self.clips:
                self.overlays,self.music,self.layers,self.songs=[],{},[],[]
                self.locks.clear()
                self.position=0
        else:self.overlays.pop(i)
        self.selected=('video',min(len(self.clips)-1,i)) if self.clips else (None,0)
        self.changed()
        self.say('Removed from timeline. Undo restores the edit.')

    def duplicate(self):
        k,i=self.selected
        if not k or self.locked(k):return
        self.record()
        c=self.selected_data().copy()
        if k in ('music','song','layer'):
            key='offset' if k=='layer' else 'music_offset'
            duration=project.length(c) if k=='layer' else c['music_end']-c['music_start']
            dest=self.layers if k=='layer' else self.songs
            c.pop('original_volume',None)
            c[key]=c.get(key,0)+duration
            if c[key]>=self.total:c[key]=min(self.position,max(0.,self.total-.1))
            dest.append(c)
            self.selected=('layer' if k=='layer' else 'song',len(dest)-1)
            self.position=c[key]
            self.changed()
            return
        if k=='video':
            self.clips.insert(i+1,c)
            self.position=project.duration(self.clips[:i+1])
        else:
            if c['end']<self.total-.1:
                c.update(start=c['end'],end=min(self.total,c['end']+c['end']-c['start']))
            self.overlays.insert(i+1,c)
            self.position=c['start']
        self.selected=(k,i+1)
        self.changed()

    def reset_clip(self):
        if self.selected[0] in ('video','layer'):
            self.update(*self.selected,dict(**project.DEFAULT,start=0.,end=self.selected_data()['duration']))

    def add_layer(self):
        if self.busy or (not self.clips and self.locked('video')):return
        paths=filedialog.askopenfilenames(parent=self.root,title='Add video layers at the playhead',
            filetypes=[('Videos or photos', self.video_and_photo_patterns()), ('All files', '*')])
        if paths:
            still=self.prefs.photo_seconds
            self.work('Adding video layers…', lambda stop: prepare_import(paths, self.temp, stop, photo_duration=still),
                      lambda result: self.finish_import(result, self.accept_layers))

    def accept_layers(self,batch):
        if not batch:return
        if not self.clips:
            self.accept(batch[:1])
            batch=batch[1:]
            if not batch:return
        self.record()
        t=min(self.position,max(0.,self.total-.1))
        for clip,im in batch:
            p=clip['path']
            self.items[p]=clip.copy()
            self.photos[p]=ImageTk.PhotoImage(im)
            drift=(len(self.layers)%5)*.15
            self.layers.append(dict(clip,offset=t,x=.92-drift,y=.9-drift,scale=.38,opacity=1.))
        self.library.filter.set('All files')
        self.selected=('layer',len(self.layers)-1)
        self.position=t
        self.inspector.tab='Layer'
        self.changed()
        self.say('Drag each layer to move it. The main video sets the project length.')

    @staticmethod
    def video_and_photo_patterns():
        return engine.VIDEO_PATTERNS + " " + " ".join(
            "*" + suffix for suffix in sorted(media_import.PHOTO_EXTENSIONS))

    def choose(self,insert=False):
        if self.busy or (insert and self.locked("video")):return
        visual = self.video_and_photo_patterns()
        patterns = visual if insert else visual + " " + engine.MUSIC_PATTERNS
        paths=filedialog.askopenfilenames(parent=self.root,title="Insert here" if insert else "Add media",
            filetypes=[("Videos and photos" if insert else "Media files", patterns), ("All files", "*")])
        if paths:
            if insert:self.add_files(paths, True)
            else:self.add_media(paths)

    def drop(self,e):
        paths=self.root.tk.splitlist(e.data)
        if not self.busy and paths:
            self.add_media(paths)
        return "copy"

    def add_media(self, paths):
        still, at = self.prefs.photo_seconds, self.position
        self.work("Reading media…", lambda stop: prepare_drop(paths, self.temp, stop, photo_duration=still),
                  lambda result: self.finish_drop(result, at))

    def finish_drop(self, result, at):
        clips, audio, skipped = result
        if clips and self.locked('video'):
            skipped.extend((clip.get('source', Path(clip['path']).name), "The main video track is locked.")
                           for clip, _ in clips)
            clips = []
        # Attach audio to the project only after any new visual clips are in place.
        if clips:
            self.accept(clips)
        if audio and not self.clips:
            skipped.extend((path.name, "Add a video or photo before adding audio.") for path, _ in audio)
            audio = []
        if audio:
            self.add_dropped_audio(audio, at)
        self.report_import(len(clips)+len(audio), skipped)

    def add_dropped_audio(self, audio, at):
        self.record()
        offset=min(at, max(0., self.total-.05))
        for path, duration in audio:
            song=dict(music=path, music_offset=offset, music_start=0., music_end=duration, music_volume=.7)
            if self.music.get('music') or 'music' in self.locks:
                self.songs.append(song)
                self.selected=('song',len(self.songs)-1)
            else:
                self.music=dict(self.music, **song)
                self.selected=('music',0)
        self.changed()
        self.say(f"Added {len(audio)} audio track{'s' if len(audio)!=1 else ''}.")

    def add_files(self,paths,insert=False,example=False):
        if self.locked('video'):return
        still=self.prefs.photo_seconds
        self.work("Reading media…", lambda stop: prepare_import(paths, self.temp, stop, photo_duration=still),
                  lambda result: self.finish_import(result, lambda clips: self.accept(clips, insert, example),
                                                    atomic=insert))

    def finish_import(self, result, accept, *, atomic=False):
        clips, skipped = result
        if atomic and skipped:
            # Inserting is a single edit: never shift an existing cut with a partial batch.
            self.report_import(0, skipped, message="No clips inserted. Your timeline is unchanged.")
            return
        if clips:
            accept(clips)
        self.report_import(len(clips), skipped)

    def report_import(self, accepted, skipped, *, message=None):
        if skipped:
            message = message or f"Imported {accepted}; skipped {len(skipped)}."
            self.say(message)
            details = "\n".join(f"{name}: {reason}" for name, reason in skipped[:5])
            if len(skipped) > 5:
                details += f"\n…and {len(skipped) - 5} more."
            dialog = messagebox.showwarning if accepted else messagebox.showerror
            dialog("ClipFit Free", f"{message}\n\n{details}", parent=self.root)

    def accept(self,batch,insert=False,example=False):
        if not batch:return
        self.record()
        pos=self.cut_at_head() if insert else len(self.clips)
        offset=project.duration(self.clips[:pos])
        for i,(clip,photo) in enumerate(batch):
            p=clip['path']
            self.items[p]=clip.copy()
            if photo:self.photos[p]=ImageTk.PhotoImage(photo)
            self.clips.insert(pos+i,clip.copy())
        if insert:
            extra=sum(project.length(c) for c,_ in batch)
            for t in self.overlays:
                if 'text' in self.locks:break
                if t['start']>=offset:t.update(start=t['start']+extra,end=t['end']+extra)
                elif t['end']>offset:t['end']+=extra
            for i,m in enumerate([self.music,*self.songs]):
                if ('music' if not i else ('song',i-1)) in self.locks:continue
                if m.get('music_offset',0)>offset:m['music_offset']+=extra
            for i,c in enumerate(self.layers):
                if ('layer',i) not in self.locks and c['offset']>offset:c['offset']+=extra
        self.library.filter.set('All files')
        self.selected=('video',pos)
        self.position=offset
        if example:
            self.position=self.total*.42
            self.overlays=[dict(text='Sunset on the lake',start=1.,end=8.,position='Bottom',size=36,color='#ffffff')]
        self.inspector.tab='Clip'
        self.changed()
        self.say("Drag to reorder clips. Drag either end to trim.")
        self.canvas.focus_set()

    def invoke(self,action,value=None):
        if self.busy:return
        if action=='import':return self.choose()
        if action=='insert':return self.choose(True)
        if action=='camera':
            try:
                if sys.platform!='win32':raise OSError('Use the Windows Camera app, then add your recording.')
                os.startfile("microsoft.windows.camera:")
                self.say('Record in Camera, then choose Add videos to import your recording.')
            except OSError as exc:self.error(exc)
            return
        if action=='stock' and not self.locked('video'):
            def generate(_):
                path=self.temp/(value+'.mp4')
                if not path.exists():stock.generate(value,path)
                batch=prepare([path],self.temp)
                batch[0][0]['generated']=True
                return batch
            return self.work('Preparing background…',generate,self.accept)
        if action=='add' and not self.locked('video'):return self.accept([(self.items[value],None)])
        if not self.clips:
            self.say('Add a video or photo first.')
            return
        if action=='music':return self.sound()
        if action=='add_song':return self.add_song()
        if action=='voice':return self.voice()
        if action=='detach':return self.detach()
        if action=='mute':return self.mute()
        if action in ('text','sticker'):return self.title(value,action=='sticker')
        if action=='select_text':
            self.position=self.overlays[value]['start']
            self.selected=('text',value)
            return self.sync()
        if action in ('effects','adjust','transition'):
            if self.selected[0] not in ('video','layer'):self.selected=('video',project.locate(self.clips,self.position)[0])
            self.sync()
            if action=='transition':
                self.update(*self.selected,dict(transition=value))
                self.seek((self.selected_data()['offset'] if self.selected[0]=='layer' else project.duration(self.clips[:self.selected[1]]))+.22)
                self.say(value+' selected for this clip’s entrance.')
            else:self.inspector.show_tab('Effects' if action=='effects' else 'Adjust')
            return
        if action in ('transcript','export_subs'):
            rows=[x for x in self.overlays if not x.get('watermark') and not x.get('sticker')]
            if not rows:return self.say('Import captions or add text first.')
            ext='.txt' if action=='transcript' else '.srt'
            target=filedialog.asksaveasfilename(parent=self.root,title='Save transcript' if ext=='.txt' else 'Save subtitles',
                defaultextension=ext,filetypes=[('Text' if ext=='.txt' else 'Subtitles','*'+ext)])
            if target:
                try:
                    if Path(target).suffix.lower()!=ext:raise ValueError('Choose a '+ext+' filename.')
                    captions.write_captions(Path(target),rows)
                    self.say('Saved '+Path(target).name)
                except Exception as exc:self.error(exc)
            return
        if self.locked('text'):return
        if action=='transcribe':
            return self.work('Transcribing locally…',lambda stop:captions.transcribe(self.clips,progress=self.progress,cancel=stop),
                             self.add_cues)
        if action=='import_subs':
            path=filedialog.askopenfilename(parent=self.root,title="Import captions",filetypes=[("Subtitles","*.srt *.vtt")])
            if path:
                try:self.add_cues(captions.read_captions(Path(path),self.total))
                except Exception as exc:self.error(exc)

    def add_cues(self,cues):
        if not cues:return self.say('No words were found in this selection.')
        self.record()
        self.selected=('text',len(self.overlays))
        self.overlays.extend(cues)
        self.position=cues[0]['start']
        self.changed()
        self.say('Select a caption to edit its words and timing.')

    def watermark_menu(self):
        if not self.clips:return self.say('Add a video or photo first.')
        menu=tk.Menu(self.root,tearoff=0)
        menu.add_command(label="Text watermark",command=lambda:self.title('Your name',watermark=True))
        menu.add_command(label="Logo watermark…",command=self.logo)
        anchor = self.more_btn if self.compact_tools else self.mark_button
        menu.tk_popup(anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height())

    def logo(self):
        path=filedialog.askopenfilename(parent=self.root,title='Choose a logo',filetypes=[('Images','*.png *.jpg *.jpeg *.webp *.bmp')])
        if path:
            try:
                sequence.logo_image(Path(path),160,160)
                self.title(Path(path).name,watermark=True,image=Path(path))
            except Exception as exc:self.error(exc)

    def title(self,text,sticker=False,watermark=False,image=None):
        if self.locked('text') or not self.clips:return
        start=0 if watermark else min(self.position,max(0,self.total-1.))
        data=dict(text=text,start=start,end=self.total if watermark else min(start+4.,self.total),
                  position='Center',color='#ffffff',size=70 if sticker else 42)
        if sticker:data.update(sticker=True,color='#ffde6b')
        if watermark:
            data.update(watermark=True,x=.94,y=.92,opacity=.7,size=20 if image else 34)
            if image:data.update(image=image)
        self.record()
        self.overlays.append(data)
        self.selected=('text',len(self.overlays)-1)
        if not watermark:self.position=start
        self.changed()
        self.say('Adjust the selected layer on the right. Drag its ends to change the timing.')

    def add_song(self,path=None):
        if not self.clips:return self.say('Add a main video or photo first.')
        if self.busy:return
        self.pause()
        t=min(self.position,max(0.,self.total-.1))
        initial={'original_volume':self.music.get('original_volume',1.)}
        if path:initial.update(music=path,music_start=0.,music_end=None)
        def added(data):
            if not data.get('music'):
                self.record()
                self.music['original_volume']=data.get('original_volume',1.)
                self.changed()
                return
            self.record()
            data['music_offset']=t
            if self.music.get('music'):
                self.music['original_volume']=data.pop('original_volume',1.)
                self.songs.append(data)
                self.selected=('song',len(self.songs)-1)
            else:
                self.music=data
                self.selected=('music',0)
            self.changed()
            self.say('Drag the song to move it, trim either end, or split it at the playhead.')
        dialog=MusicDialog(self.root,initial,self.total,added,self.play_file,self.preview_dirs)
        if not path:dialog.after_idle(dialog.choose)

    def sound(self,path=None):
        if not self.clips:return self.say('Add a video or photo first.')
        if self.selected[0]!='song' and self.locked('music'):return
        self.pause()
        if self.selected[0]=='song':
            if self.locked('song'):return
            i=self.selected[1]
            original=self.songs[i]
            def edit(data):
                self.record()
                self.music['original_volume']=data.pop('original_volume',1.)
                if data.get('music'):
                    data['music_offset']=original.get('music_offset',0.)
                    self.songs[i]=data
                else:
                    self.forget_row("song",i)
                    self.selected=('video',0)
                self.changed()
            return MusicDialog(self.root,dict(original,original_volume=self.music.get('original_volume',1.)),self.total,
                               edit,self.play_file,self.preview_dirs)
        settings=self.music.copy()
        if path:settings.update(music=path,music_start=0.,music_end=None)
        MusicDialog(self.root,settings,self.total,self.apply_music,self.play_file,self.preview_dirs)

    def apply_music(self,data):
        self.record()
        data['music_offset']=self.music.get('music_offset',0) if data.get('music')==self.music.get('music') else 0.
        self.music=data
        self.selected=('music',0) if data.get('music') else ('video',0)
        self.changed()
        self.say('Drag the song to move it. Drag either end to trim.' if data.get('music') else 'Original audio updated.')

    def voice(self):
        if not self.clips:return self.say('Add a video or photo first.')
        if self.busy:return
        self.pause()
        soundtools.VoiceDialog(self.root,self.add_song,self.temp)

    def audio_mixer(self):
        if not self.clips or self.busy:return self.say("Add a video or photo before mixing audio.")
        self.pause()
        available=mixer.rows(self.clips,self.layers,self.music,self.songs)
        locked={key for key,_,_,_ in available if self.lock_key("music" if key[0]=="camera" else key[0],key[1]) in self.locks}
        def apply(changes):
            current=mixer.rows(self.clips,self.layers,self.music,self.songs)
            editable=[row for row in current if self.lock_key("music" if row[0][0]=="camera" else row[0][0],row[0][1]) not in self.locks]
            try:changes=mixer.validate(changes,editable)
            except ValueError as exc:return self.say(str(exc))
            if not changes:return
            self.record()
            mixer.apply(changes,self.clips,self.layers,self.music,self.songs)
            self.changed()
            self.say("Audio mix updated. Preview or export to hear the changes.")
        mixer.MixerDialog(self.root,available,locked,apply)

    def mute(self):
        if self.locked('music'):return
        self.record()
        volume=self.music.get('original_volume',1.)
        if volume:self.unmuted_volume=volume
        self.music['original_volume']=0. if volume else self.unmuted_volume
        self.changed()
        self.say('Original sound restored.' if self.music['original_volume'] else 'Original sound muted.')

    def detach(self):
        if not self.clips or self.locked('video'):return
        i=self.selected[1] if self.selected[0]=='video' else project.locate(self.clips,self.position)[0]
        c=self.clips[i]
        if not c['has_audio']:return self.say('This clip has no audio to detach.')
        name=filedialog.asksaveasfilename(parent=self.root,title='Save detached audio',defaultextension='.wav',
                       filetypes=[('Wave audio','*.wav')],initialfile=c['path'].stem+' sound.wav')
        if not name:return
        def detached(p):
            self.record()
            c['volume']=0.
            self.changed()
            self.say('Audio saved separately. Drag the WAV file back to position it as music.')
        self.work('Detaching audio…',lambda stop:soundtools.detach(c,Path(name),stop),detached)

    def seek(self,t):
        self.pause()
        self.position=max(0,min(t,self.total))
        self.show_time()
        self.request_frame()

    def show_time(self):
        self.tracks.seek(self.position)
        formatter=timecode if getattr(self,"show_timecode",None) is not None and self.show_timecode.get() else stamp
        self.clock.configure(text=f"{formatter(self.position)}  /  {formatter(self.total)}")
        if self.clips:
            i,_=project.locate(self.clips,self.position)
            self.name.configure(text=self.clips[i]['path'].name)

    def request_frame(self):
        if self.closing or self.player.playing:return
        if not self.clips:
            self.request=self.rendered=self.display_image=None
            return self.draw()
        i,at=project.locate(self.clips,self.position)
        first=self.clips[0]
        w,h=first['width'],first['height']
        if first['rotate'] in (90,270):w,h=h,w
        x,y=engine._SHAPES.get(self.aspect,(w,h))
        edge=preview_edge(self.canvas.winfo_width(),self.canvas.winfo_height(),x,y)
        # While scrubbing, decode fewer pixels; the final pointer release requests
        # a sharp still again, and neither path can change final export quality.
        drag=getattr(getattr(self,"tracks",None),"drag",None)
        if drag is not None and self.tracks._is_scrubbing(drag[0],drag[2]):
            mode=getattr(getattr(self,"prefs",None),"preview_quality","smooth")
            edge=min(edge,{"fast":480,"smooth":640,"sharp":960}[mode])
        self.request=(self.revision,i,round(at,4),self.position,edge,self.aspect,self.fit.get(),(w,h))
        if self.request in self.frames:
            self.frames.move_to_end(self.request)
            self.rendered=self.request
            self.display_image=self.frames[self.request]
            self.draw()
            return
        self.launch_frame()

    def launch_frame(self):
        req=self.request
        if self.drawing or req is None or req==self.rendered or self.player.playing:return
        _,i,at,t,width,aspect,fit,dims=req
        c=self.clips[i].copy()
        visible=[o.copy() for o in self.overlays if o['start']<=t<o['end']]
        layers=[v.copy() for v in self.layers if v['offset']<=t<v['offset']+project.length(v)]
        self.drawing=True
        messages=self.events
        def worker():
            try:
                data=sequence.frame(c,visible,t,at,aspect=aspect,fit=fit,width=width,canvas=dims,layers=layers)
                messages.put(('frame',req,data,None))
            except Exception as exc:messages.put(('frame',req,None,str(exc)))
        self.frame_worker=threading.Thread(target=worker,daemon=True)
        self.frame_worker.start()

    def draw(self):
        cv=self.canvas
        x=cv.winfo_width()/2
        y=cv.winfo_height()/2
        if self.display_image and self.clips:
            if cv.find_withtag("preview-picture"):
                cv.coords("preview-picture", x, y)
                cv.itemconfigure("preview-picture", image=self.display_image)
            else:
                cv.delete("all")
                cv.create_image(x,y,image=self.display_image,tags="preview-picture")
        else:
            cv.delete("all")
            width = max(1, int(2*x) - 24)
            roomy = y > 86 * self.scale and x > 128 * self.scale
            if not self.clips and roomy:
                r = round(23 * self.scale)
                mid = y - round(35 * self.scale)
                cv.create_oval(x-r, mid-r, x+r, mid+r, fill="#26304b", outline="")
                cv.create_polygon(x-.22*r, mid-.4*r, x-.22*r, mid+.4*r,
                                  x+.42*r, mid, fill="#bfcbff", outline="")
            title = ("Loading preview…" if self.clips else
                     "Drop videos or photos here" if self.drop_enabled else "Choose videos or photos")
            cv.create_text(x, y + (13 * self.scale if roomy and not self.clips else 0),
                           text=title, fill="white", width=width, justify="center",
                           font=("Segoe UI", 12 if roomy else 10, "bold"))
            if not self.clips and roomy:
                cv.create_text(x, y + 42*self.scale, text="Click to browse  ·  Ctrl+O",
                               font=("Segoe UI", 10), fill="#bfc8d9", width=width, justify="center")

    def snapshot(self):
        if not self.clips:return
        self.pause()
        path=filedialog.asksaveasfilename(title='Save current frame',parent=self.root,defaultextension='.png',
                                         filetypes=[('PNG image','*.png')])
        if not path:return
        if Path(path).suffix.lower()!='.png' or Path(path).exists():
            return self.say('Choose a new PNG filename.')
        self.request_frame()
        _,i,at,t,_,aspect,fit,dims=self.request
        def write(_):
            data=sequence.frame(self.clips[i],self.overlays,t,at,aspect=aspect,fit=fit,width=1920,canvas=dims,layers=self.layers)
            with open(path,'xb') as f:f.write(data)
        self.work('Saving frame…',write,lambda _:self.say('Saved '+Path(path).name))

    def pause(self, *, keep_ready=False):
        # Only a playback toggle can reuse the decoder. Seeking or editing
        # must also release a paused session, including handles to a proxy.
        pending=getattr(self,"preview_job",None)
        if pending is not None:
            pending[0].set()
        if keep_ready:self.player.pause()
        else:
            self.player.stop()
            self.cancel_next_preview()
        self.playbtn.configure(text='Play')

    def play(self):
        if not self.clips or self.busy:return
        pending=getattr(self,"preview_job",None)
        if pending is not None or getattr(self,"waiting_next",False):
            self.pause()
            self.say("Stopping preview preparation…")
            return
        if self.player.playing:
            self.pause(keep_ready=True)
            return
        if self.position>=self.total:
            self.position=0.
            self.show_time()
        c=self.clips[0]
        plain=(len(self.clips)==1 and all(c[k]==v for k,v in project.DEFAULT.items()) and
               not self.layers and not self.songs and not self.overlays and self.aspect=='original' and not self.music.get('music') and self.music.get('original_volume',1)==1)
        if plain:return self.play_path(c['path'],c['start'])
        if self.proxy and self.proxy.exists():
            span=getattr(self,"proxy_span",None)
            if span is None:return self.play_path(self.proxy)
            if span[0]<=self.position<span[1]:
                self.play_path(self.proxy,-span[0],span[1])
                return self.prefetch_next()
            self.discard_proxy()
        self.render('play')

    def play_path(self,path,offset=0.,end=None):
        self.play_offset=offset
        end=self.total if end is None else end
        self.playbtn.configure(text='Pause')
        width,height=self.canvas.winfo_width(),self.canvas.winfo_height()
        prefs=getattr(self,"prefs",None)
        if prefs is None:
            self.player.play(path,self.position+offset,end+offset,width,height)
        else:
            limit,fps={"fast":(640,20),"smooth":(960,30),"sharp":(1920,24)}[prefs.preview_quality]
            ratio=min(1.,limit/max(width,height,1))
            self.player.play(path,self.position+offset,end+offset,
                             max(2,round(width*ratio)),max(2,round(height*ratio)),fps=fps)

    def play_frame(self,image,t):
        # A still queued before Play must never replace the paused frame.
        self.request=self.rendered=None
        self.display_image=image
        self.position=max(0.,min(self.total,t-self.play_offset))
        self.draw()
        self.show_time()

    def discard_proxy(self):
        path,self.proxy=self.proxy,None
        self.proxy_span=None
        if path:
            try:path.unlink(missing_ok=True)
            except OSError:pass

    def cancel_next_preview(self):
        self.waiting_next=False
        pending=getattr(self,"next_preview",None)
        if pending is not None:pending[0].set()
        ready=getattr(self,"next_ready",None)
        self.next_ready=None
        if ready:
            try:ready[0].unlink(missing_ok=True)
            except OSError:pass

    def prefetch_next(self):
        span=getattr(self,"proxy_span",None)
        if not span or span[1]>=self.total-.001 or getattr(self,"next_preview",None) or getattr(self,"next_ready",None):
            return
        batch=deepcopy((self.clips,self.overlays,self.layers,self.songs,self.music))
        plan=windowed.plan(*batch,span[1])
        if plan is None:return
        stop=threading.Event()
        target=self.temp/(uuid4().hex+".mp4")
        revision=self.revision
        self.next_preview=(stop,target,revision,(plan.start,plan.end))
        edge={"fast":480,"smooth":640,"sharp":960}[getattr(self.prefs,"preview_quality","smooth")]
        aspect,fit=self.aspect,self.fit.get()
        cache=self.proxy_cache
        messages=self.events
        def worker():
            error=None
            try:sequence.render(plan.clips,plan.overlays,target,1,proxy=True,aspect=aspect,fit=fit,
                                cancel=stop,layers=plan.layers,songs=plan.songs,proxy_cache=cache,
                                proxy_edge=edge,proxy_canvas=plan.canvas,**plan.music)
            except Exception as exc:error=exc
            messages.put(("next-preview",stop,error))
        threading.Thread(target=worker,daemon=True).start()

    def finish_next_preview(self,stop,error):
        pending=getattr(self,"next_preview",None)
        if pending is None or pending[0] is not stop:return
        self.next_preview=None
        _,target,revision,span=pending
        if error or stop.is_set() or revision!=self.revision or self.closing or self.busy:
            try:target.unlink(missing_ok=True)
            except OSError:pass
            if self.waiting_next:
                self.waiting_next=False
                self.playbtn.configure(text="Play")
                if error and not stop.is_set():self.error(error)
                elif not self.closing and not self.busy:self.advance_preview()
            # Restart only an explicitly cancelled stale prefetch; a rendering
            # error must not spin in the background.
            elif stop.is_set() and self.player.playing and not self.closing and not self.busy:self.prefetch_next()
            return
        self.next_ready=(target,span,revision)
        if self.waiting_next:self.advance_preview()

    def advance_preview(self):
        ready=getattr(self,"next_ready",None)
        if ready and ready[2]==self.revision and abs(ready[1][0]-self.position)<.05:
            self.next_ready=None
            self.waiting_next=False
            self.discard_proxy()
            self.proxy,self.proxy_span=ready[:2]
            self.play_path(self.proxy,-self.proxy_span[0],self.proxy_span[1])
            self.prefetch_next()
        elif getattr(self,"next_preview",None):
            self.waiting_next=True
            self.playbtn.configure(text="Stop")
            self.say("Preparing the next playback section…")
        else:
            self.waiting_next=False
            self.discard_proxy()
            self.render("play")

    def ended(self):
        span=getattr(self,"proxy_span",None)
        if span and span[1]<self.total-.001:
            self.position=span[1]
            self.show_time()
            self.advance_preview()
            return
        self.pause()
        self.position=self.total
        self.show_time()
        self.request_frame()

    def render(self,mode):
        if self.busy or not self.clips:return
        self.pause()
        if mode == "play":
            cap = 1  # Playback is independent of the output size field.
        else:
            try:cap=self.cap()
            except ValueError as e:return self.error(e)
        if mode=='export':
            path=filedialog.asksaveasfilename(parent=self.root,title='Export MP4',defaultextension='.mp4',
                      initialfile=(self.path.stem if self.path else self.clips[0]['path'].stem)+'-clipfit.mp4',
                      filetypes=[('MP4 video','*.mp4')],confirmoverwrite=True)
            if not path:return
            target=Path(path)
            if any(target.exists() and p.exists() and p.samefile(target) for p in self.items):
                return self.error('Choose a new filename to keep your original videos safe.')
        else:
            target=self.temp/(uuid4().hex+'.mp4')
        overwrite=target.exists()
        play_from=(self.revision,self.position)
        aspect,fit=self.aspect,self.fit.get()
        clips,overlays,music,layers,songs=deepcopy((self.clips,self.overlays,self.music,self.layers,self.songs))
        prefs=getattr(self,"prefs",None)
        quality=getattr(prefs,"export_quality","balanced")
        max_edge={"Auto":None,"720p":1280,"1080p":1920,"4K":3840}[getattr(prefs,"export_resolution","Auto")]
        rate=getattr(prefs,"export_fps","Auto")
        frame_rate=None if rate=="Auto" else int(rate)
        preserve=getattr(prefs,"preserve_resolution",False)
        hardware=getattr(prefs,"hardware_encoding",False)
        plan=windowed.plan(clips,overlays,layers,songs,music,self.position) if mode=="play" else None
        if plan:
            clips,overlays,layers,songs,music=plan.clips,plan.overlays,plan.layers,plan.songs,plan.music
        cache=getattr(self,"proxy_cache",None)
        preview_quality=getattr(getattr(self,"prefs",None),"preview_quality","smooth")
        proxy_edge={"fast":480,"smooth":640,"sharp":960}[preview_quality]
        def export(stop):
            return sequence.render(clips,overlays,target,cap,sample=mode=='preview',proxy=mode=='play',aspect=aspect,fit=fit,
                        overwrite=overwrite,progress=self.progress,cancel=stop,layers=layers,songs=songs,
                         proxy_cache=cache,proxy_edge=proxy_edge,quality=quality,
                         max_edge=max_edge,frame_rate=frame_rate,preserve_resolution=preserve,
                         hardware_encoding=hardware and mode!="play",proxy_canvas=plan.canvas if plan else None,**music)
        def done(result, stop=None):
            if mode=='export':
                self.result=result.path
                self.open_result.pack(side='right',padx=6)
                encoder=getattr(result,"encoder","cpu")
                method="GPU" if encoder=="gpu" else "Original copy" if encoder=="copy" else "CPU fallback" if hardware else "CPU"
                self.say(f"Saved and checked   ·   {result.size_bytes/1e6:.2f} MB   ·   {method}   ·   {result.path.name}")
            elif mode=='play':
                # A cancel or seek can arrive between finishing the render
                # and Tk collecting its result. Never auto-play that result.
                active_stop = stop if stop is not None else self.stop
                if active_stop.is_set() or self.closing or play_from!=(self.revision,self.position):
                    try:target.unlink(missing_ok=True)
                    except OSError:pass
                    self.say('Playback cancelled.')
                    return
                self.proxy=result.path
                self.proxy_span=(plan.start,plan.end) if plan else None
                if plan:
                    self.play_path(self.proxy,-plan.start,plan.end)
                    self.prefetch_next()
                else:self.play_path(self.proxy)
            else:
                self.say('Preview ready. Check the picture and sound in your player.')
                self.play_file(result.path)
        if mode == "play" and hasattr(self, "preview_job"):
            self.start_preview(export, done, target)
        else:
            self.work(dict(play='Preparing playback…',preview='Making a short preview…',export='Exporting your MP4…')[mode],export,done)

    def start_preview(self, worker, done, target):
        # No modal grab: edits and seeking can cancel preparation while the
        # UI remains responsive. Limit the job to one worker until it exits.
        if self.preview_job is not None:
            self.say("Stopping previous preview. Press Play again when ready.")
            return
        stop = threading.Event()
        self.preview_job = (stop, done, target)
        self.playbtn.configure(text="Stop")
        self.say("Preparing playback in the background…")
        messages = self.events
        def run():
            try:
                result = worker(stop)
                messages.put(("preview-finished",stop,result,None))
            except Exception as exc:
                messages.put(("preview-finished",stop,None,exc))
        threading.Thread(target=run,daemon=True).start()

    def finish_preview(self, stop, value, error):
        pending = self.preview_job
        if pending is None or pending[0] is not stop:
            return
        self.preview_job = None
        _,done,target = pending
        if stop.is_set() or self.closing or self.busy:
            try:target.unlink(missing_ok=True)
            except OSError:pass
            if not self.busy and not self.closing:
                self.playbtn.configure(text="Play")
                self.say("Playback preparation cancelled.")
        elif error:
            self.playbtn.configure(text="Play")
            self.error(error)
        else:
            try:
                self.say("Playback ready.")
                done(value,stop)
            except Exception as exc:
                self.playbtn.configure(text="Play")
                self.error(exc)

    def work(self,title,worker,done):
        if self.busy:return
        self.pause()
        self.busy=True
        self.stop=threading.Event()
        self.done=done
        self.say(title)
        window=self.waitbox=tk.Toplevel(self.root)
        window.title('ClipFit Free')
        window.configure(bg=self.colors.PAPER)
        window.transient(self.root)
        window.resizable(False,False)
        x=self.root.winfo_rootx()+self.root.winfo_width()//2-174
        y=self.root.winfo_rooty()+self.root.winfo_height()//2-74
        window.geometry(f"+{max(0,x)}+{max(0,y)}")
        label(window,title,12,self.colors.INK,True).pack(anchor='w',padx=18,pady=(18,12))
        self.bar=ttk.Progressbar(window,length=315,mode='indeterminate')
        self.bar.pack(padx=18)
        self.bar.start(16)
        def cancel():
            self.stop.set()
            cancelbtn.configure(text='Stopping…',state='disabled')
        cancelbtn=button(window,'Cancel',cancel,'Light')
        cancelbtn.pack(anchor='e',padx=18,pady=12)
        window.protocol('WM_DELETE_WINDOW',cancel)
        window.bind('<Escape>',lambda _:cancel())
        window.grab_set()
        def run():
            try:
                value=worker(self.stop)
                self.events.put(('finished',value,None))
            except Exception as exc:self.events.put(('finished',None,exc))
        threading.Thread(target=run,daemon=True).start()

    def progress(self,value):
        self.events.put(('progress',value))

    def poll(self):
        for _ in range(100):
            try:msg=self.events.get_nowait()
            except queue.Empty:break
            if msg[0]=='frame':
                _,req,data,error=msg
                self.drawing=False
                if req==self.request and not self.player.playing:
                    self.rendered=req
                    if data:
                        self.display_image=tk.PhotoImage(data=data,format='png')
                        # Limit cached decoded frame memory to roughly 24 MiB.
                        capacity=max(1,min(48,6_000_000//max(1,self.display_image.width()*self.display_image.height())))
                        self.frames[req]=self.display_image
                        while len(self.frames)>capacity:self.frames.popitem(last=False)
                        self.draw()
                    else:self.say(error or 'Preview unavailable.')
                self.launch_frame()
            elif msg[0]=="next-preview":
                self.finish_next_preview(*msg[1:])
            elif msg[0]=="preview-finished":
                self.finish_preview(*msg[1:])
            elif msg[0]=='progress' and self.busy:
                self.bar.stop()
                self.bar.configure(mode='determinate',value=100*msg[1])
            elif msg[0]=='finished':
                _,value,error=msg
                self.busy=False
                self.bar.stop()
                self.waitbox.destroy()
                if isinstance(error,engine.Cancelled) or (self.stop.is_set() and not hasattr(value,'size_bytes')):
                    self.say('Cancelled.')
                elif error:self.error(error)
                else:
                    self.say('Ready.')
                    try:self.done(value)
                    except Exception as e:self.error(e)
        self.poll_id=self.root.after(18,self.poll)

    def save(self,save_as=False):
        if not self.clips:return False
        dest=self.path
        if not dest or save_as:
            result=filedialog.asksaveasfilename(parent=self.root,title='Save ClipFit project',defaultextension='.clipfit',
                filetypes=[('ClipFit project','*.clipfit')],initialfile='My video.clipfit')
            if not result:return False
            dest=Path(result)
        try:
            self.cap()
            project.save(dest,self.clips,self.overlays,self.music,self.layout.get(),self.fit.get(),self.limit.get(),layers=self.layers,songs=self.songs,markers=self.markers)
        except Exception as exc:
            self.error(exc)
            return False
        self.path=dest
        self.dirty=False
        self.root.title("ClipFit Free   ·   "+dest.stem)
        self.say('Project saved. Keep your original media in place.')
        return True

    def confirm(self):
        if not self.dirty or not self.clips:return True
        answer=messagebox.askyesnocancel("Save changes?","Save this project before continuing?",parent=self.root)
        return answer is False or (answer is True and self.save())

    def clear(self):
        cache=getattr(self,"proxy_cache",None)
        if cache is not None:cache.clear()
        self.history.clear()
        self.future.clear()
        self.locks.clear()
        self.unmuted_volume=1.
        self.library.filter.set("All files")
        self.library.show("Media")
        self.items.clear()
        self.photos.clear()
        self.selected=(None,0)
        self.clips,self.overlays,self.music=[],[],{}
        self.layers,self.songs=[],[]
        self.markers=[]
        self.frames=OrderedDict()
        self.path=None
        self.position=0.
        self.display_image=None

    def new(self):
        if not self.confirm():return
        self.clear()
        self.layout.set(self.prefs.layout)
        self.fit.set(self.prefs.fit)
        self.limit.set(self.prefs.limit_mb)
        self.reframe()
        self.dirty=False
        self.library.show('Media')
        self.say('Add a video or photo to begin.')

    def open_project(self):
        if not self.confirm():return
        filename=filedialog.askopenfilename(parent=self.root,title='Open project',filetypes=[('ClipFit project','*.clipfit')])
        if not filename:return
        def load(_):
            values=project.read(Path(filename),with_tracks=True,with_markers=True)
            return values,{p:thumbnail(p) for p in set(c['path'] for c in values[0]+values[6])}
        def opened(result):
            self.clear()
            (self.clips,self.overlays,self.music,shape,fit,limit,self.layers,self.songs,self.markers),pictures=result
            self.path=Path(filename)
            self.layout.set(shape)
            self.fit.set(fit)
            self.limit.set(limit)
            self.selected=('video',0)
            for c in self.clips+self.layers:
                self.items[c['path']]=dict(c,**project.DEFAULT,start=0.,end=c['duration'])
            self.photos.update({p:ImageTk.PhotoImage(im) for p,im in pictures.items()})
            self.reframe()
            self.dirty=False
            self.say('Project opened.')
        self.work('Opening project…',load,opened)

    def close(self):
        self.pause()
        if self.busy:
            self.stop.set()
            return
        if getattr(self,"preview_job",None) is not None or getattr(self,"next_preview",None) is not None:
            self.say("Stopping preview preparation. Close again when ready.")
            return
        if not self.confirm():return
        self.closing=True
        self.root.after_cancel(self.poll_id)
        if self.refit:self.root.after_cancel(self.refit)
        if self.frame_worker is not None:
            self.frame_worker.join()
            self.frame_worker=None
        for path in self.preview_dirs:shutil.rmtree(path,ignore_errors=True)
        self.root.destroy()


def main(path=None,example=False):
    enable_system_dpi()
    try:
        from tkinterdnd2 import TkinterDnD
        root=TkinterDnD.Tk()
    except (ImportError, RuntimeError):root=tk.Tk()
    editor=Studio(root)
    if path:
        root.after(220,lambda:editor.add_files([Path(path)],example=example))
    root.mainloop()
