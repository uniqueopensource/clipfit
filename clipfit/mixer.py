"""One local audio mixing panel, using the editor's existing per-track gain model."""
from __future__ import annotations
from pathlib import Path
import math
import tkinter as tk
from tkinter import ttk
from .appearance import colors

def rows(clips,layers,music,songs):
    """Return stable row keys, labels, maximum gains, and current gain values."""
    result=[(("camera",0),"Original video audio · master",1.,music.get("original_volume",1.))]
    for i,c in enumerate(clips):
        if c.get("has_audio",True):
            result.append((("video",i),f"Clip {i+1} · {Path(c['path']).name}",2.,c.get("volume",1.)))
    for i,c in enumerate(layers):
        if c.get("has_audio",True):
            result.append((("layer",i),f"Video layer {i+2} · {Path(c['path']).name}",2.,c.get("volume",1.)))
    if music.get("music"):
        result.append((("music",0),f"Music 1 · {Path(music['music']).name}",1.,music.get("music_volume",.5)))
    for i,c in enumerate(songs):
        if c.get("music"):
            result.append((("song",i),f"Music {i+2} · {Path(c['music']).name}",2.,c.get("music_volume",1.)))
    return result

def validate(changes, available):
    """Validate a complete staged subset before touching any live project state."""
    allowed={key:(maximum,current) for key,_,maximum,current in available}
    result={}
    for key,value in changes.items():
        if key not in allowed or type(value) not in (float,int) or not math.isfinite(value) or not 0<=value<=allowed[key][0]:
            raise ValueError("Invalid audio mixer level.")
        if value!=allowed[key][1]:
            result[key]=float(value)
    return result

def apply(changes,clips,layers,music,songs):
    for (kind,index),value in changes.items():
        if kind=="camera":music["original_volume"]=value
        elif kind=="video":clips[index]["volume"]=value
        elif kind=="layer":layers[index]["volume"]=value
        elif kind=="music":music["music_volume"]=value
        elif kind=="song":songs[index]["music_volume"]=value

class MixerDialog(tk.Toplevel):
    def __init__(self,parent,available,locked,on_apply):
        super().__init__(parent)
        self.title("Audio mixer")
        self.transient(parent)
        self.resizable(True,True)
        p=colors(parent)
        self.configure(bg=p.PAPER)
        self.on_apply=on_apply
        self.available=available
        self.vars={}
        self.restore={}
        self.locked=set(locked)
        tk.Label(self,text="Audio mixer",bg=p.PAPER,fg=p.INK,font=("Segoe UI",14,"bold"),
                 anchor="w").pack(fill="x",padx=16,pady=(12,4))
        tk.Label(self,text="Set clip and track levels. Mute preserves the previous gain until Apply.",
                 bg=p.PAPER,fg=p.MUTED,anchor="w",wraplength=530).pack(fill="x",padx=16)
        viewport=tk.Frame(self,bg=p.PAPER)
        viewport.pack(fill="both",expand=True,padx=16,pady=10)
        canvas=tk.Canvas(viewport,bg=p.PAPER,width=530,height=310,highlightthickness=0)
        scroll=ttk.Scrollbar(viewport,orient="vertical",command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y")
        canvas.pack(side="left",fill="both",expand=True)
        inner=tk.Frame(canvas,bg=p.PAPER)
        item=canvas.create_window(0,0,window=inner,anchor="nw")
        inner.bind("<Configure>",lambda _:canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>",lambda e:canvas.itemconfigure(item,width=e.width))
        inner.columnconfigure(0,weight=1)
        for i,(key,name,maximum,current) in enumerate(available):
            variable=self.vars[key]=tk.DoubleVar(self,value=current)
            self.restore[key]=current or min(1.,maximum)
            text=name if len(name)<=58 else name[:55]+"…"
            tk.Label(inner,text=text,bg=p.PAPER,fg=p.INK,anchor="w",font=("Segoe UI",10)).grid(
                     row=2*i,column=0,columnspan=3,sticky="ew",pady=(6,1))
            readout=tk.Label(inner,text=f"{current:.0%}",bg=p.PAPER,fg=p.MUTED,width=7)
            readout.grid(row=2*i+1,column=1,padx=5)
            slider=ttk.Scale(inner,from_=0.,to=maximum,variable=variable,orient="horizontal",
                              command=lambda val,l=readout:l.configure(text=f"{float(val):.0%}"))
            slider.grid(row=2*i+1,column=0,sticky="ew")
            mute=ttk.Button(inner,text="Mute" if current else "Restore")
            def toggle(k=key,v=variable,label=readout,b=mute):
                value=v.get()
                if value:self.restore[k]=value
                v.set(0. if value else self.restore[k])
                label.configure(text=f"{v.get():.0%}")
                b.configure(text="Restore" if value else "Mute")
            mute.configure(command=toggle)
            def slid(value,label=readout,b=mute):
                gain=float(value)
                label.configure(text=f"{gain:.0%}")
                b.configure(text="Restore" if gain==0. else "Mute")
            slider.configure(command=slid)
            mute.grid(row=2*i+1,column=2,sticky="e")
            if key in locked:
                slider.state(["disabled"])
                mute.state(["disabled"])
        footer=tk.Frame(self,bg=p.PAPER)
        footer.pack(fill="x",padx=16,pady=(0,12))
        ttk.Button(footer,text="Cancel",command=self.destroy).pack(side="right")
        ttk.Button(footer,text="Apply mix",command=self.commit).pack(side="right",padx=6)
        self.bind("<Escape>",lambda _:self.destroy())
        self.update_idletasks()
        self.geometry(f"+{max(0,parent.winfo_rootx()+30)}+{max(0,parent.winfo_rooty()+30)}")
        self.grab_set()

    def commit(self):
        changes=validate({key:round(var.get(),4) for key,var in self.vars.items() if key not in self.locked},
                         self.available)
        self.destroy()
        self.on_apply(changes)
