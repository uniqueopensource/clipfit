"""Bounded, non-destructive playback plans for safe, time-independent edits.

Complex temporal effects use the existing exact whole-project renderer rather
than silently restarting their clocks at a window boundary.
"""
from dataclasses import dataclass
import math
from . import project

WINDOW = 8.
MIN_PROJECT = 24.
_STATIC = {"None","Warm","Cool","Mono","Vintage","Vivid","Blur","Vignette","Negative",
           "Mosaic","Glow","Retro","Sepia","Motion blur","Sharpen","Edges","Mirror"}


@dataclass(frozen=True)
class Window:
    start: float
    end: float
    clips: list
    overlays: list
    layers: list
    songs: list
    music: dict
    canvas: tuple


def eligible(clips, overlays, layers, songs, music):
    if not clips or project.duration(clips) < MIN_PROJECT:
        return False
    for c in [*clips,*layers]:
        if (c.get("speed",1.) != 1. or c.get("fade",0.) or c.get("transition","Cut") != "Cut"
                or c.get("effect","None") not in _STATIC):
            return False
    for row in [*songs,music]:
        if row.get("music") and (row.get("music_end") is None or row.get("fade",0.) or row.get("speed",1.)!=1.):
            return False
    return all(k in clips[0] for k in ("width","height"))


def plan(clips, overlays, layers, songs, music, position):
    if not eligible(clips,overlays,layers,songs,music):
        return None
    total=project.duration(clips)
    begin=max(0.,min(total,math.floor(position*30+1e-6)/30))
    if begin>=total:
        return None
    end=min(total,begin+WINDOW)
    if end-begin<1/30:
        begin=max(0.,begin-1/30)
    first=clips[0]
    canvas=(first["width"],first["height"])
    if first.get("rotate") in (90,270):
        canvas=canvas[::-1]
    rows=[]
    offset=0.
    for c in clips:
        stop=offset+project.length(c)
        lo,hi=max(begin,offset),min(end,stop)
        if hi-lo>1e-6:
            rows.append(dict(c,start=c["start"]+lo-offset,end=c["start"]+hi-offset))
        offset=stop
    text=[]
    for row in overlays:
        lo,hi=max(begin,row["start"]),min(end,row["end"])
        if hi-lo>1e-6:
            text.append(dict(row,start=lo-begin,end=hi-begin))
    visual=[]
    for row in layers:
        offset=row["offset"];stop=offset+project.length(row)
        lo,hi=max(begin,offset),min(end,stop)
        if hi-lo>1e-6:
            visual.append(dict(row,start=row["start"]+lo-offset,end=row["start"]+hi-offset,offset=lo-begin))
    def sound(row):
        if not row.get("music"):return None
        offset=row.get("music_offset",0.)
        stop=offset+row["music_end"]-row.get("music_start",0.)
        lo,hi=max(begin,offset),min(end,stop)
        if hi-lo<=1e-6:return None
        return dict(row,music_start=row.get("music_start",0.)+lo-offset,
                    music_end=row.get("music_start",0.)+hi-offset,music_offset=lo-begin)
    audio=[s for row in songs if (s:=sound(row)) is not None]
    primary=sound(music) or {}
    primary["original_volume"]=music.get("original_volume",1.)
    return Window(begin,end,rows,text,visual,audio,primary,canvas)
