"""Compose local media, titles and sound before the final byte-limited export.

All editor timings except clip in/out points are in project seconds. Edits are
applied to temporary files. Playback proxies are separate from checked exports.
"""
from __future__ import annotations

from functools import lru_cache
from io import BytesIO
from pathlib import Path
import math
import os
import re
import tempfile

from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import engine, preview, motion
from .engine import ClipFitError
from .proxy_cache import segment_key

FPS = 30
# Sample the frame visible at the selected millisecond. Trimming each input
# before applying effects prevents the overlay graph from buffering duplicates.
_SCRUB_TIMING = "fps=1000:start_time=0:round=up:eof_action=pass,trim=end_frame=1"
_EFFECTS = {
    "None": "",
    "Warm": "colorbalance=rs=.15:gm=.02:bs=-.14:rm=.12:bm=-.1",
    "Cool": "colorbalance=rs=-.12:bs=.14:rm=-.09:bm=.13",
    "Mono": "hue=s=0",
    "Vintage": "colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131",
    "Vivid": "eq=saturation=1.65:contrast=1.08",
    "Blur": "gblur=sigma=7",
    "Vignette": "vignette=angle=PI/4",
    "Negative": "negate",
    "Grain": "noise=alls=36:allf=t+u",
    "Mosaic": "pixelize=w=16:h=16:mode=avg",
    "Glow": "gblur=sigma=3,eq=brightness=.12:saturation=1.25",
    "Retro": "eq=contrast=.84:brightness=.06:saturation=.80,vignette=angle=PI/5",
    "VHS": "chromashift=cbh=5:crh=-4,noise=alls=20:allf=t+u",
    "Sepia": "hue=s=0,colorbalance=rm=.17:gm=.07:bm=-.1:rh=.09:bh=-.1",
    "Motion blur": "avgblur=sizeX=19:sizeY=1",
    "Sharpen": "unsharp=5:5:1.5:5:5:0",
    "Edges": "edgedetect=low=.06:high=.18:mode=colormix",
    "Mirror": "hflip",
    "Pulse": "eq=brightness='0.13*sin(11*t)':eval=frame",
    "Shake": "rotate=angle='0.023*sin(47*t)+0.012*cos(29*t)':fillcolor=black",
}
EFFECTS = tuple(_EFFECTS)
TRANSITIONS = ("Cut", "Wipe", "Slide", "Circle", "Fade")


def _number(value, low, high):
    try:
        val = float(value)
        if low <= val <= high and math.isfinite(val):
            return val
    except (ValueError, TypeError, OverflowError):
        pass
    raise ClipFitError("Check the time, speed and adjustment values in the editor.")


def _clip(item, source):
    c = dict(item)
    info = source.info
    c["start"] = _number(c.get("start", 0), 0, info.duration)
    c["end"] = min(info.duration, _number(c.get("end", info.duration), 0, info.duration + .001))
    for key, default, lo, hi in (("speed", 1, .5, 2), ("volume", 1, 0, 2),
                                 ("brightness", 0, -.5, .5), ("contrast", 1, .5, 2),
                                 ("intensity", 1, 0, 1), ("zoom", 1, 1, 2), ("fade", 0, 0, 1)):
        c[key] = _number(c.get(key, default), lo, hi)
    c["duration"] = (c["end"] - c["start"]) / c["speed"]
    if c["duration"] <= 0:
        raise ClipFitError("End each clip after its start.")
    c["effect"] = c.get("effect") or "None"
    c["rotate"] = c.get("rotate", 0)
    c["transition"] = c.get("transition") or "Cut"
    if c["transition"] not in TRANSITIONS:
        raise ClipFitError("Choose a supported transition.")
    if c["effect"] not in _EFFECTS or c["rotate"] not in (0, 90, 180, 270):
        raise ClipFitError("Choose a supported effect and rotation.")
    c["fade"] = min(c["fade"], c["duration"]/2)
    return c


def _plain(c):
    return (c["transition"] == "Cut" and c["speed"] == c["zoom"] == c["contrast"] == c["volume"] == 1
            and not (c["rotate"] or c.get("flip") or c["fade"] or c["brightness"])
            and (c["effect"] == "None" or not c["intensity"]))


def _dimensions(c, info, aspect, edge, canvas=None, max_edge=1920):
    if aspect in engine._SHAPES:
        w, h = engine._SHAPES[aspect]
        k = max(2, min(edge//max(w, h), (max_edge if w > h else max_edge*9//16)//w)//2*2)
        return w*k, h*k
    if aspect != "original":
        raise ClipFitError("Choose a video shape.")
    w, h = canvas or (info.width, info.height)
    if not canvas and c["rotate"] in (90, 270):
        w, h = h, w
    scale = min(1, edge/max(w, h))
    return max(2, int(w*scale)//2*2), max(2, int(h*scale)//2*2)


def _picture(c, size, fit, stream, timing, *, at=None):
    """Build a graph using only numeric values and fixed filter names."""
    w, h = size
    stages = [timing]
    if at is not None:
        stages.append(f"setpts=PTS-STARTPTS+{at:.6f}/TB")
    if c["rotate"]:
        stages.append({90: "transpose=clock", 180: "hflip,vflip", 270: "transpose=cclock"}[c["rotate"]])
    if c.get("flip"):
        stages.append("hflip")
    if c["zoom"] != 1:
        stages.append(f"crop=w='max(2,trunc(iw/{c['zoom']}/2)*2)':h='max(2,trunc(ih/{c['zoom']}/2)*2)'")
    if fit == "fill":
        stages.append(f"crop=w='max(2,2*floor(min(iw,ih*{w}/({h}*sar))/2))':"
                      f"h='max(2,2*floor(min(ih,iw*sar*{h}/{w})/2))',scale={w}:{h},setsar=1")
    elif fit == "fit":
        stages.append(f"scale=w='max(2,2*floor(min({w},{h}*dar)/2))':"
                      f"h='max(2,2*floor(min({h},{w}/dar)/2))',setsar=1")
    else:
        raise ClipFitError("Choose Fit or Fill.")
    stages.append("format=yuv420p")
    if c["brightness"] or c["contrast"] != 1:
        stages.append(f"eq=brightness={c['brightness']:.6f}:contrast={c['contrast']:.6f}")
    effect, amount = _EFFECTS[c["effect"]], c["intensity"]
    if effect and amount:
        if amount == 1:
            stages.extend([effect, "format=yuv420p"])
        else:
            stages.append(f"split[base][edit];[edit]{effect},format=yuv420p[fx];"
                          f"[base][fx]blend=all_expr='A*{1-amount:.6f}+B*{amount:.6f}'")
    if fit == "fit":
        stages.append(f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black")
    transition = c["transition"]
    duration = min(c["duration"], .45)
    if transition == "Fade":
        stages.append(f"fade=t=in:st=0:d={duration:.8f}")
    elif transition == "Slide":
        stages.append(f"pad=2*iw:ih:iw:0:color=black,crop=w=iw/2:h=ih:x='min(t/{duration:.8f},1)*ow':y=0")
    elif transition in ("Wipe", "Circle"):
        distance = "X/W" if transition == "Wipe" else "hypot(X-W/2,Y-H/2)*2/hypot(W,H)"
        show = f"lt({distance},T/{duration:.8f})"
        stages.append(f"geq=lum='if({show},lum(X,Y),16)':cb='if({show},cb(X,Y),128)':"
                      f"cr='if({show},cr(X,Y),128)':enable='lt(t,{duration:.8f})'")
    fade = c["fade"]
    if fade:
        stages.extend([f"fade=t=in:st=0:d={fade:.6f}",
                       f"fade=t=out:st={c['duration']-fade:.6f}:d={fade:.6f}"])
    if at is not None:
        stages.append("setpts=PTS-STARTPTS")
    return f"[0:{stream}]" + ",".join(stages) + "[picture]"


def _font(size, text):
    win = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    symbols = any(0x2190 <= ord(c) <= 0x2bff for c in text)
    fonts = ([win / "seguisym.ttf", Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")]
             if symbols else [])
    for path in (*fonts, win / "segoeuib.ttf", win / "arialbd.ttf",
                 Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
                 Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf")):
        if path.exists():
            try:
                return ImageFont.truetype(str(path), size)
            except OSError:
                pass
    return ImageFont.load_default(size=size)


@lru_cache(maxsize=6)
def _scaled_logo(path, width, height, modified_ns, file_size):
    # Caching only the resized logo avoids repeatedly decoding it for every cue.
    # A replaced logo is picked up when its file size or modification time changes.
    with Image.open(path, formats=("PNG", "JPEG", "WEBP", "BMP")) as original:
        if original.width * original.height > 32_000_000:
            raise ClipFitError("Choose a smaller logo image, up to 32 megapixels.")
        image = ImageOps.exif_transpose(original).convert("RGBA")
    scale = min(width / image.width, height / image.height)
    target = max(1, round(image.width * scale)), max(1, round(image.height * scale))
    return image.resize(target, Image.Resampling.LANCZOS)


def logo_image(source, width, height):
    """Return a read-only local logo at a size that keeps its original proportions."""
    try:
        path = Path(source)
        if str(path).startswith(("//", "\\\\")) or not path.is_file():
            raise ClipFitError("Choose a logo image on this computer.")
        metadata = path.stat()
        return _scaled_logo(path.resolve(), width, height, metadata.st_mtime_ns, metadata.st_size)
    except (OSError, TypeError, ValueError, Image.DecompressionBombError) as exc:
        raise ClipFitError("Could not read the watermark. Choose a PNG or JPEG logo.") from exc


def _place_watermark(target, mark, row):
    opacity = _number(row.get("opacity", .7), 0, 1)
    x = _number(row.get("x", .94), 0, 1)
    y = _number(row.get("y", .92), 0, 1)
    if mark.width > target.width or mark.height > target.height:
        scale = min(target.width / mark.width, target.height / mark.height)
        size = max(1, round(mark.width * scale)), max(1, round(mark.height * scale))
        mark = mark.resize(size, Image.Resampling.LANCZOS)
    if opacity < 1:
        # Preserve partial transparency at the edges and holes in PNG logos.
        mark = mark.copy()
        mark.putalpha(mark.getchannel("A").point(lambda alpha: round(alpha * opacity)))
    target.alpha_composite(mark, (round((target.width - mark.width) * x),
                                  round((target.height - mark.height) * y)))


def _title_image(size, items):
    w, h = size
    rgba = Image.new("RGBA", size)
    draw = ImageDraw.Draw(rgba)
    for row in items:
        watermark = row.get("watermark", False)
        if watermark and row.get("image"):
            percent = _number(row.get("size", 20), 12, 96)
            mark = logo_image(row["image"], max(1, round(w * percent / 100)), h)
            _place_watermark(rgba, mark, row)
            continue
        text = str(row.get("text", "")).strip()
        if not text:
            continue
        if len(text) > 2000:
            raise ClipFitError("Split long text into shorter captions.")
        color = row.get("color", "#ffffff")
        if not re.fullmatch(r"#[a-fA-F0-9]{6}", color):
            raise ClipFitError("Choose a text color.")
        font_size = max(4, round(h*_number(row.get("size", 34), 12, 96)/720))
        # Pixel widths rather than character counts keep words inside the frame.
        while True:
            font = _font(font_size, text)
            stroke = 0 if watermark else max(1, round(font_size/18))
            lines = []
            for line in text.splitlines():
                current = ""
                for word in line.split():
                    if current and font.getlength(current+" "+word) > w*.90:
                        lines.append(current)
                        current = ""
                    current = (current+" "+word).strip()
                lines.append(current)
            words = "\n".join(lines)
            kwargs = dict(font=font, stroke_width=stroke, spacing=stroke*2, align="center")
            left, top, right, bottom = draw.multiline_textbbox((0, 0), words, **kwargs)
            tw, th = right-left, bottom-top
            if (tw <= w*.94 and th <= h*.86) or font_size <= 4:
                break
            font_size = max(4, int(font_size*min(.92, w*.93/max(1, tw), h*.85/max(1, th))))
        if watermark:
            mark = Image.new("RGBA", (max(1, math.ceil(tw)), max(1, math.ceil(th))))
            ImageDraw.Draw(mark).multiline_text((-left, -top), words, fill=color, **kwargs)
            _place_watermark(rgba, mark, row)
            continue
        y = {"Top": h*.07, "Center": (h-th)/2, "Bottom": h*.93-th}.get(row.get("position"), h*.93-th)
        draw.multiline_text(((w-tw)/2-left, y-top), words, fill=color, stroke_fill="black", **kwargs)
    return rgba


def _visible(rows, t):
    return [m for m in rows if float(m["start"]) <= t < float(m["end"])]


@lru_cache(maxsize=128)
def _metadata(path, mtime_ns, size, device, inode, changed_ns):
    """Reuse probe results during scrubbing. Actual exports always probe afresh."""
    return engine._inspect(path)


def _scrub_source(p):
    st = p.stat()
    return _metadata(p, st.st_mtime_ns, st.st_size, st.st_dev, st.st_ino, st.st_ctime_ns)


def _layer(row, source):
    clip = _clip(row, source)
    clip["offset"] = _number(row.get("offset", 0.), 0., 1e9)
    clip["opacity"] = _number(row.get("opacity", 1.), 0., 1.)
    clip["scale"] = _number(row.get("scale", 1.), .1, 1.)
    for k in ("x", "y"):
        clip[k] = _number(row.get(k, .5), 0., 1.)
    try:
        clip["motion"]=motion.normalize(row.get("motion",[]),source.info.duration)
    except ValueError as exc:
        raise ClipFitError(str(exc)) from exc
    return clip, source


def _placement(c, source, size):
    w, h = size
    sw, sh = source.info.width, source.info.height
    if c["rotate"] in (90, 270):
        sw, sh = sh, sw
    factor = min(w/sw, h/sh)*c["scale"]
    # Even sizes and positions keep the YUV 4:2:0 chroma planes aligned.
    nw = min(w, max(2, round(sw*factor/2)*2))
    nh = min(h, max(2, round(sh*factor/2)*2))
    return (nw, nh), round((w-nw)*c["x"]/2)*2, round((h-nh)*c["y"]/2)*2


def _inputs_and_graph(group, graph, size, offset, duration=None, fps=FPS):
    """Overlay the visible videos in order on the same clock as the main clip.

    Input seeking is repeated at each cut so an overlay may span any number
    of main-track clips. Its own fade, effect and speed clock continues across
    each join. Scrubbing uses precisely the same placement and filters.
    """
    output = "[picture]"
    inputs = []
    for i, (c, source) in enumerate(group, 1):
        local = max(0., offset-c["offset"])
        start = max(0., c["offset"]-offset)
        placement, x, y = _placement(c, source, size)
        speed = c["speed"]
        if c.get("motion"):
            if duration is None:
                mx,my=motion.position(c["motion"], c["start"]+local*speed,(c["x"],c["y"]))
                x=round((size[0]-placement[0])*mx/2)*2
                y=round((size[1]-placement[1])*my/2)*2
            else:
                base=c["start"]+(offset-c["offset"])*speed
                x=motion.expression(c["motion"],"x",base,speed,size[0]-placement[0])
                y=motion.expression(c["motion"],"y",base,speed,size[1]-placement[1])
        source_start = min(c["start"]+local*speed, max(c["start"], c["end"]-.001))
        inputs.extend([*engine._INPUT, *engine._seek(source_start, keyframe=True),
                       "-threads", "1", "-i", str(c["path"])])
        if duration is None:
            timing = _SCRUB_TIMING
            when = ""
        else:
            stop = min(duration, c["offset"]+c["duration"]-offset)
            timing = (f"setpts=PTS/{speed:.8f},fps={fps}:start_time=0,"
                      f"tpad=stop_mode=clone:stop_duration={stop-start:.6f},"
                      f"trim=duration={stop-start:.8f},setpts=PTS-STARTPTS+{local:.8f}/TB")
            when = f":enable='gte(t,{start:.9f})*lt(t,{stop:.9f})'"
        # Give split/blend and picture labels a unique stream namespace.
        sub = _picture(c, placement, "fill", source.video, timing,
                       at=local if duration is None else None)
        sub = sub.replace("[0:", f"[{i}:")
        for tag in ("base", "edit", "fx", "picture"):
            sub = sub.replace(f"[{tag}]", f"[{tag}{i}]")
        if duration is not None or c["opacity"] < 1:
            alpha = (f",format=yuva420p,lut=a='val*{c['opacity']:.8f}'" if c["opacity"] < 1 else "")
            sub = sub.removesuffix(f"[picture{i}]")
            sub += f",setpts=PTS-STARTPTS+{start:.8f}/TB{alpha}[picture{i}]"
        graph += f";{sub};{output}[picture{i}]overlay=x={x}:y={y}:repeatlast=1{when}[merged{i}]"
        output = f"[merged{i}]"
    return inputs, graph, output


# Process arbitrarily deep layer stacks in small groups to bound concurrent
# decoders and stay within Windows' command-line and file-handle limits.
def _groups(layers, offset, length=None):
    group = []
    for c, source in layers:
        if not c["opacity"] or c["offset"]+c["duration"] <= offset:
            continue
        if ((length is None and c["offset"] > offset) or
                (length is not None and c["offset"] >= offset+length)):
            continue
        group.append((c, source))
        # Animated expressions are longer; limit group width on Windows.
        if len(group) >= (4 if any(row.get("motion") for row,_ in group) else 8):
            yield group
            group = []
    if group:
        yield group


def _frame_group(inputs, graph, group, size, t):
    extra, graph, output = _inputs_and_graph(group, graph, size, t)
    data = engine._read_tool("ffmpeg", [
        "-nostdin", *inputs, *extra,
        "-filter_complex_threads", "2", "-filter_complex", graph, "-map", output,
        "-frames:v", "1", "-threads", "1", "-c:v", "png", "-f", "image2pipe", "pipe:1"], 30)
    if not data:
        raise ClipFitError("Could not read a preview frame.")
    return data


def frame(clip, overlays, t, local_time, *, aspect="original", fit="fit", width=480, canvas=None,
          layers=None):
    """Return a PNG at an absolute source position with project-time titles."""
    path = Path(clip["path"]).resolve()
    source = _scrub_source(path)
    c = _clip(clip, source)
    edge = int(_number(width, 2, 2048))
    at = min(max(c["start"], float(local_time)), max(c["start"], c["end"]-.001))
    size = _dimensions(c, source.info, aspect, edge, canvas)
    graph = _picture(c, size, fit, source.video, _SCRUB_TIMING,
                     at=(at-c["start"])/c["speed"])
    inputs = [*engine._INPUT, *engine._seek(at, keyframe=True), "-i", str(path)]
    active = []
    for row in layers or ():
        offset = row.get("offset", 0.)
        if offset > t or (row.get("end") is not None and
                         (t-offset)*row.get("speed", 1.) >= row["end"]-row.get("start", 0.)):
            continue
        p = Path(row["path"]).resolve()
        active.append(_layer(dict(row, path=p), _scrub_source(p)))
    batches = iter(_groups(active, t))
    data = _frame_group(inputs, graph, next(batches, []), size, t)
    for group in batches:
        with tempfile.TemporaryDirectory(prefix="clipfit-frame-") as tmp:
            staged = Path(tmp)/"base.png"
            staged.write_bytes(data)
            data = _frame_group(["-protocol_whitelist", "file", "-i", str(staged)],
                                "[0:v]format=yuv420p[picture]", group, size, t)
    visible = _visible(overlays, t)
    if not visible:
        return data
    image = Image.open(BytesIO(data)).convert("RGBA")
    image.alpha_composite(_title_image(size, visible))
    result = BytesIO()
    image.convert("RGB").save(result, format="PNG")
    return result.getvalue()


def _titles(rows, offset, duration, size, work, cancel):
    """A local image sequence lets large subtitle imports use one FFmpeg input."""
    end = offset + duration
    relevant = [r for r in rows if float(r["start"]) < end and float(r["end"]) > offset]
    if not relevant:
        return []
    times = sorted({offset, end} | {float(r[k]) for r in relevant for k in ("start", "end")
                                  if offset < float(r[k]) < end})
    manifest = []
    for i, (start, stop) in enumerate(zip(times, times[1:])):
        engine._check_cancel(cancel)
        name = f"caption{i}.png"
        _title_image(size, _visible(relevant, start)).save(work / name, compress_level=1)
        manifest.extend([f"file {name}", f"duration {stop-start:.6f}"])
    manifest.append(f"file {name}")
    (work / "titles.txt").write_text("\n".join(manifest)+"\n", encoding="ascii")
    return ["-protocol_whitelist", "file", "-f", "concat", "-safe", "1", "-i", "titles.txt"]


def _segment(c, source, offset, frames, size, fit, overlays, audio, filename, work, update, cancel,
             *, proxy=False, layers=(), fps=FPS):
    length = frames/fps
    speed = c["speed"]
    title_input = _titles(overlays, offset, length, size, work, cancel)
    timing = (f"setpts=PTS/{speed:.8f},fps={fps}:start_time=0,"
              f"tpad=stop_mode=clone:stop_duration={length:.6f},trim=end_frame={frames},setpts=PTS-STARTPTS")
    graph = _picture(c, size, fit, source.video, timing)
    inputs = [*engine._INPUT, *engine._seek(c["start"], keyframe=True),
              "-i", str(c["path"])]
    maps = []
    if audio:
        if source.audio is None or not c["volume"]:
            sound = "anullsrc=r=48000:cl=stereo"
        else:
            sound = (f"[0:{source.audio}]atrim=start=0:end={min(c['end']-c['start'], length*speed):.6f},asetpts=PTS-STARTPTS,"
                     f"aresample=48000,aformat=channel_layouts=stereo,atempo={speed:.6f},"
                     f"volume={c['volume']:.6f},apad")
            if c["fade"]:
                sound += (f",afade=t=in:st=0:d={c['fade']:.6f},"
                          f"afade=t=out:st={c['duration']-c['fade']:.6f}:d={c['fade']:.6f}")
        graph += f";{sound},atrim=end_sample={frames*48000//fps},asetpts=PTS-STARTPTS[a]"
        maps.extend(["-map", "[a]", "-c:a", "pcm_s16le"])
    # One-second keyframe intervals keep seeking responsive in the player.
    quality = (["-preset", "ultrafast", "-crf", "21", "-g", str(fps)] if proxy else
               ["-preset", "veryfast", "-crf", "14"])
    groups = list(_groups(layers, offset, length)) or [[]]
    previous = None
    for index, group in enumerate(groups):
        engine._check_cancel(cancel)
        last = index == len(groups)-1
        target = filename if last else f"stack{index}.mkv"
        extra, graph, output = _inputs_and_graph(group, graph, size, offset, length, fps)
        if last and title_input:
            graph += f";{output}[{len(group)+1}:v]overlay=x=0:y=0:repeatlast=1[captioned]"
            output = "[captioned]"
            extra.extend(title_input)
        args = [*inputs, *extra, "-filter_complex_threads", "2", "-filter_complex", graph,
                "-map", output, *maps, "-map_metadata", "-1", "-map_chapters", "-1",
                "-t", f"{length:.6f}", "-c:v", "libx264", "-threads", "4", *quality,
                "-pix_fmt", "yuv420p", "-bf", "0", target]
        engine._run(args, work, length, lambda f: update((index+f)/len(groups)), cancel)
        if previous:
            previous.unlink()
        if not last:
            previous = work/target
            inputs = [*engine._INPUT, "-i", str(previous)]
            graph = "[0:v]null[picture]"
            maps = ["-map", "0:a:0", "-c:a", "copy"] if audio else []


def _join_proxy(work, first_segment, destination, length, size, report, cancel, overwrite, *,
                music=None, music_start=0., music_end=None, music_volume=1.,
                original_volume=1., music_offset=0., songs=None):
    """Join the already encoded picture and mix all sound in a single AAC pass."""
    engine._check_cancel(cancel)
    track = Path(music).resolve() if music is not None else None
    if track is not None and destination.exists() and track.exists() and destination.samefile(track):
        raise ClipFitError("Keep playback separate from your music.")
    # All segments have identical stream layouts. The audio graph can read the
    # concatenated PCM stream directly, avoiding both an AAC transcode and a
    # second H.264 video pass.
    inputs, audio_map = engine._audio_plan(
        engine._inspect(first_segment), length, track, music_start, music_end,
        music_volume, original_volume, music_offset, songs=songs, work=work, cancel=cancel)
    video_input = ["-protocol_whitelist", "file", "-f", "concat", "-safe", "1", "-i", "clips.txt"]
    inputs, audio = engine._prepare_mix(
        video_input, inputs, audio_map, work, length, 128000, lambda f: report(.88 + .065*f), cancel)
    staged = work / "playback.mp4"
    args = [*video_input,
            *inputs, "-map", "0:v:0", "-c:v", "copy", *audio, "-map_metadata", "-1",
            "-map_chapters", "-1", str(staged)]
    engine._run(args, work, length, lambda f: report(.945 + .045*f), cancel)
    info = engine.probe(staged)
    if (abs(info.duration-length) > max(.1, .002*length)
            or (info.width, info.height) != size or info.has_audio != bool(audio_map)):
        raise ClipFitError("Could not prepare playback. Check the clips and music on the timeline.")
    engine._check_cancel(cancel)
    engine._publish(staged, destination, overwrite)
    report(1.)
    return engine.EncodeResult(destination, info.size_bytes, info.duration)


def render(clips, overlays, destination, cap, *, sample=False, proxy=False, aspect="original",
           fit="fit", progress=None, cancel=None, overwrite=False, layers=None, songs=None,
           proxy_cache=None, proxy_edge=640, quality="balanced", max_edge=None, frame_rate=None,
           preserve_resolution=False, hardware_encoding=False, proxy_canvas=None, **music_settings):
    """Produce an export or a size-matched sample. Only internal playback ignores the byte limit."""
    engine._check_cancel(cancel)
    if not clips:
        raise ClipFitError("Add a video to the timeline.")
    if max_edge is not None and (type(max_edge) is not int or max_edge not in (1280,1920,3840)):
        raise ClipFitError("Choose Auto, 720p, 1080p or 4K export resolution.")
    if frame_rate is not None and (type(frame_rate) is not int or frame_rate not in (24,30,60)):
        raise ClipFitError("Choose Auto, 24, 30 or 60 fps.")
    fps = FPS if proxy else (frame_rate or FPS)
    if type(preserve_resolution) is not bool or type(hardware_encoding) is not bool:
        raise ClipFitError("Choose valid export options.")
    ceiling = max_edge or (3840 if preserve_resolution else 1920)
    if proxy and proxy_edge not in (480,640,960):
        raise ClipFitError("Choose Fast, Smooth, or Sharp playback.")
    if proxy and sample:
        raise ClipFitError("Choose playback or a quality sample.")
    if not proxy and (not isinstance(cap, int) or cap <= 0):
        raise ClipFitError("Choose a positive size limit.")
    dest = Path(destination)
    if dest.suffix.lower() != ".mp4" or not dest.parent.is_dir():
        raise ClipFitError("Choose an MP4 file in an existing folder.")
    if dest.is_symlink() or (dest.exists() and (not overwrite or not dest.is_file())):
        raise ClipFitError("Choose a new MP4 filename.")
    sources, edits = {}, []
    for item in clips:
        engine._check_cancel(cancel)
        p = Path(item["path"]).resolve()
        if dest.exists() and p.exists() and p.samefile(dest):
            raise ClipFitError("Save the video separately from your original files.")
        if p not in sources:
            sources[p] = _scrub_source(p) if proxy else engine._inspect(p)
        edits.append(_clip(dict(item, path=p), sources[p]))
    audio = any(s.info.has_audio for s in sources.values())
    tracks = list(songs or ())
    stack = []
    for row in layers or ():
        engine._check_cancel(cancel)
        p = Path(row["path"]).resolve()
        if dest.exists() and p.exists() and p.samefile(dest):
            raise ClipFitError("Keep your video layers separate from the export.")
        if p not in sources:
            sources[p] = _scrub_source(p) if proxy else engine._inspect(p)
        layer, source = _layer(dict(row, path=p), sources[p])
        stack.append((layer, source))
        if source.audio is not None and layer["volume"]:
            tracks.append(dict(music=p, music_start=layer["start"], music_end=layer["end"],
                               music_volume=layer["volume"], music_offset=layer["offset"],
                               video_audio=True, stream_index=source.audio,
                               speed=layer["speed"], fade=layer["fade"]))
    engine._track_paths(tracks, dest)
    if tracks:
        music_settings["songs"] = tracks
    options = dict(aspect=aspect, fit=fit, cancel=cancel, quality=quality, max_edge=max_edge, frame_rate=frame_rate,preserve_resolution=preserve_resolution,hardware_encoding=hardware_encoding, **music_settings)
    first = edits[0]
    if not proxy and len(edits) == 1 and not overlays and not stack and _plain(first):
        if sample:
            return preview.make_sample(first["path"], dest, cap, start=first["start"], end=first["end"], **options)
        return engine.encode(first["path"], dest, cap, start=first["start"], end=first["end"],
                             overwrite=overwrite, progress=progress, **options)

    total = sum(c["duration"] for c in edits)
    length = min(total, 5.) if sample else total
    if sample:
        cap = min(cap, max(8192, round(2048+(cap-2048)*length/total)))
    source_info=sources[first["path"]].info
    export_edge=min(ceiling,max(source_info.width,source_info.height)) if preserve_resolution else ceiling
    size = _dimensions(first,source_info,aspect,proxy_edge if proxy else export_edge,
                       canvas=proxy_canvas if proxy else None,max_edge=1920 if proxy else ceiling)
    if proxy and music_settings.get("original_volume", 1.) == 0:
        audio = False
    segment_share = .88 if proxy else .43
    report = progress or (lambda _: None)
    report(0.)
    try:
        with tempfile.TemporaryDirectory(prefix="clipfit-edit-", dir=dest.parent if proxy else None) as tmp:
            work = Path(tmp).resolve()
            files, elapsed, frames = [], 0., 0
            for i, c in enumerate(edits):
                engine._check_cancel(cancel)
                elapsed = min(length, elapsed + c["duration"])
                count = round(elapsed*fps)-frames
                if count > 0:
                    filename = f"video{i}.mkv"
                    key = None
                    if proxy and proxy_cache is not None:
                        try:
                            key = segment_key(c, frames/fps, count, fps, size, fit, audio, overlays, stack)
                        except (OSError, TypeError, ValueError):
                            pass  # Cache misses must never prevent normal rendering.
                    target = work / filename
                    if key is None or not proxy_cache.restore(key, target):
                        _segment(c, sources[c["path"]], frames/fps, count, size, fit, overlays,
                                 audio, filename, work,
                                 lambda f: report(segment_share*min(1., (frames+count*f)/(fps*length))),
                                 cancel, proxy=proxy, layers=stack, fps=fps)
                        engine._check_cancel(cancel)
                        if key is not None:
                            try:
                                # Never save a segment rendered as a source changed.
                                if key == segment_key(c, frames/fps, count, fps, size, fit, audio, overlays, stack):
                                    proxy_cache.remember(key, target)
                            except (OSError, TypeError, ValueError):
                                pass
                    report(segment_share*min(1., (frames+count)/(fps*length)))
                    files.append((filename, count))
                    frames += count
                if elapsed >= length:
                    break
            if not files:
                raise ClipFitError("Select a longer video segment.")
            # A silent Matroska clip can report its last frame's start as the
            # duration. Keep every frame by scheduling joins on our frame grid.
            (work / "clips.txt").write_text(
                "".join(f"file {name}\nduration {count/fps:.9f}\n" for name, count in files),
                encoding="ascii")
            if proxy:
                return _join_proxy(work, work / files[0][0], dest, length, size,
                                   report, cancel, overwrite, **music_settings)
            master = work / "composition.mp4"
            join = ["-protocol_whitelist", "file", "-f", "concat", "-safe", "1", "-i", "clips.txt",
                    "-map", "0:v", "-c:v", "copy"]
            if audio:
                join.extend(["-map", "0:a", "-c:a", "aac", "-b:a", "192k"])
            engine._run([*join, str(master)], work, length, lambda f: report(.43+.02*f), cancel)
            engine._check_cancel(cancel)
            if abs(engine.probe(master).duration-length) > max(.1, .002*length):
                raise ClipFitError("A clip could not be read completely. Check the timeline.")
            result = engine.encode(master, dest, cap, overwrite=overwrite,
                                   progress=lambda f: report(.45+.55*f), **options)
            # An edited master may be copied into the final container, but
            # this is not an untouched original passthrough.
            return engine.EncodeResult(result.path,result.size_bytes,result.duration,
                                       encoder="cpu" if result.encoder=="copy" else result.encoder)
    except OSError as exc:
        raise ClipFitError("Check free space and write access for your temporary files.") from exc
