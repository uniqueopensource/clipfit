"""Small, non-destructive layer motion editor: changes apply only on confirmation."""
from __future__ import annotations
import tkinter as tk
from tkinter import ttk
from . import motion
from .appearance import colors
from .timeline import stamp


class MotionDialog(tk.Toplevel):
    def __init__(self,parent,layer,source_time,on_apply):
        super().__init__(parent)
        self.title("Layer position keyframes")
        self.transient(parent)
        self.resizable(False,False)
        p=colors(parent)
        self.configure(bg=p.PAPER)
        self.layer=dict(layer)
        self.duration=float(layer["duration"])
        self.points=motion.normalize(layer.get("motion",[]),self.duration)
        self.on_apply=on_apply
        self.source_time=max(0.,min(self.duration,source_time))
        x,y=motion.position(self.points,self.source_time,(layer.get("x",.5),layer.get("y",.5)))
        self.time=tk.StringVar(self,f"{self.source_time:.3f}")
        self.x=tk.StringVar(self,f"{x*100:.1f}")
        self.y=tk.StringVar(self,f"{y*100:.1f}")
        def text(value,**kw):
            return tk.Label(self,text=value,bg=p.PAPER,fg=p.INK,anchor="w",
                            font=("Segoe UI",10),**kw)
        text("Animate this layer between positions").pack(fill="x",padx=14,pady=(12,4))
        text("Times are source seconds; X/Y are 0–100%. Motion is linear.",wraplength=440,justify="left").pack(fill="x",padx=14)
        frame=tk.Frame(self,bg=p.PAPER)
        frame.pack(fill="x",padx=14,pady=10)
        for col,(name,var) in enumerate((("Source time (s)",self.time),("X (%)",self.x),("Y (%)",self.y))):
            frame.columnconfigure(col,weight=1)
            tk.Label(frame,text=name,bg=p.PAPER,fg=p.INK).grid(row=0,column=col,sticky="w")
            ttk.Entry(frame,textvariable=var,width=13).grid(row=1,column=col,sticky="ew",padx=(0,4))
        controls=tk.Frame(self,bg=p.PAPER)
        controls.pack(fill="x",padx=14)
        ttk.Button(controls,text="Add / replace",command=self.add).pack(side="left")
        ttk.Button(controls,text="Use playhead",command=self.use_playhead).pack(side="left",padx=4)
        ttk.Button(controls,text="Remove selected",command=self.remove).pack(side="left")
        self.listbox=tk.Listbox(self,height=8,width=48,bg=p.SOFT,fg=p.INK,
                               selectbackground=p.ACCENT,selectforeground=p.PAPER,
                               exportselection=False)
        self.listbox.pack(fill="x",padx=14,pady=(9,4))
        self.listbox.bind("<<ListboxSelect>>",self.selected)
        self.error=tk.Label(self,text="",bg=p.PAPER,fg=p.ERROR,anchor="w",wraplength=430)
        self.error.pack(fill="x",padx=14)
        bar=tk.Frame(self,bg=p.PAPER)
        bar.pack(fill="x",padx=14,pady=12)
        ttk.Button(bar,text="Cancel",command=self.destroy).pack(side="right")
        ttk.Button(bar,text="Apply motion",command=self.apply).pack(side="right",padx=6)
        self.bind("<Escape>",lambda _:self.destroy())
        self.refresh()
        self.update_idletasks()
        self.geometry(f"+{max(0,parent.winfo_rootx()+40)}+{max(0,parent.winfo_rooty()+40)}")
        self.grab_set()

    def refresh(self):
        self.listbox.delete(0,"end")
        for row in self.points:
            self.listbox.insert("end",f'{stamp(row["time"])}     X {row["x"]*100:.1f}%       Y {row["y"]*100:.1f}%')
        self.error.configure(text=f"{len(self.points)}/{motion.MAX_POINTS} points")

    def use_playhead(self):
        self.time.set(f"{self.source_time:.3f}")
        x,y=motion.position(self.points,self.source_time,(self.layer.get("x",.5),self.layer.get("y",.5)))
        self.x.set(f"{x*100:.1f}")
        self.y.set(f"{y*100:.1f}")

    def selected(self,_=None):
        indexes=self.listbox.curselection()
        if indexes:
            row=self.points[indexes[0]]
            self.time.set(f'{row["time"]:.3f}')
            self.x.set(f'{row["x"]*100:.1f}')
            self.y.set(f'{row["y"]*100:.1f}')

    def add(self):
        try:
            t=float(self.time.get())
            row={"time":t,"x":float(self.x.get())/100,"y":float(self.y.get())/100}
            items=[p for p in self.points if abs(p["time"]-t)>=.001]+[row]
            self.points=motion.normalize(items,self.duration)
        except (ValueError,OverflowError) as exc:
            self.error.configure(text=str(exc))
            return
        self.refresh()

    def remove(self):
        indexes=self.listbox.curselection()
        if indexes:
            self.points=[row for i,row in enumerate(self.points) if i not in indexes]
            self.refresh()

    def apply(self):
        points=motion.normalize(self.points,self.duration)
        self.destroy()
        self.on_apply(points)
