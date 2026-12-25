"""Validated position keyframes for visual layers, evaluated on source time."""
from __future__ import annotations
import math
from bisect import bisect_right

MAX_POINTS = 16

def _number(value, low, high):
    if type(value) not in (int,float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError("Keyframe time or position is outside its valid range.")
    return float(value)

def normalize(points, duration):
    if not isinstance(points,list) or len(points)>MAX_POINTS:
        raise ValueError(f"Use up to {MAX_POINTS} position keyframes per layer.")
    duration=_number(duration,0,math.inf)
    result=[]
    for row in points:
        if not isinstance(row,dict) or set(row)!={"time","x","y"}:
            raise ValueError("Each keyframe needs a source time and two positions.")
        result.append({"time":_number(row["time"],0,duration),
                       "x":_number(row["x"],0,1),"y":_number(row["y"],0,1)})
    result.sort(key=lambda row:row["time"])
    if any(b["time"]-a["time"]<.001 for a,b in zip(result,result[1:])):
        raise ValueError("Keyframes must be at least one millisecond apart.")
    return result

def position(points, t, fallback=(.5,.5)):
    if not points:return fallback
    i=bisect_right([row["time"] for row in points],t)
    if i==0:return points[0]["x"],points[0]["y"]
    if i==len(points):return points[-1]["x"],points[-1]["y"]
    a,b=points[i-1],points[i]
    u=(t-a["time"])/(b["time"]-a["time"])
    return tuple(a[k]+(b[k]-a[k])*u for k in ("x","y"))

def expression(points, axis, base, speed, pixels):
    """FFmpeg overlay expression: only validated numeric values and built-in functions."""
    if axis not in ("x","y") or not points:
        raise ValueError("Choose an animated position axis.")
    t=f"(t*{speed:.9f}+({base:.9f}))"
    expr=f"{points[-1][axis]:.9f}"
    for a,b in reversed(list(zip(points,points[1:]))):
        slope=(b[axis]-a[axis])/(b["time"]-a["time"])
        interp=f"({a[axis]:.9f}+({t}-{a['time']:.9f})*({slope:.9f}))"
        expr=f"if(lt({t},{b['time']:.9f}),{interp},{expr})"
    expr=f"if(lt({t},{points[0]['time']:.9f}),{points[0][axis]:.9f},{expr})"
    return f"'2*round({pixels}*({expr})/2)'"
