"""Local project data. Projects refer to original media without modifying it."""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import tempfile
import re
from pathlib import Path
from PIL import Image, ImageOps
from . import engine, motion

LAYOUTS = {"Original size": "original", "YouTube video   16:9": "16:9", "YouTube Shorts   9:16": "9:16",
           "Instagram Reels   9:16": "9:16", "Instagram Story   9:16": "9:16",
           "Instagram feed   4:5": "4:5", "Square post   1:1": "1:1", "Portrait   2:3":"2:3"}
DEFAULT = dict(speed=1.,effect='None',intensity=1.,rotate=0,flip=False,zoom=1.,fade=0.,
               brightness=0.,contrast=1.,volume=1.,transition='Cut')


def length(c):
    return (c['end']-c['start']) / c['speed']


def duration(clips):
    return sum(map(length, clips))


def locate(clips, t):
    for i, c in enumerate(clips):
        if t < length(c) or i == len(clips)-1:
            return i, max(c['start'], min(c['end']-.001, c['start']+t*c['speed']))
        t -= length(c)
    raise ValueError('Add a video or photo first.')


def edit_points(clips, layers=(), overlays=(), songs=(), music=None, markers=()):
    """Return bounded cut/track edges in project seconds."""
    total=duration(clips)
    points={0.,total}
    t=0.
    for clip in clips:
        t+=length(clip)
        points.add(t)
    for row in layers:
        start=row.get("offset",0.)
        points.update((start,start+length(row)))
    for row in overlays:
        points.update((row["start"],row["end"]))
    for row in [*songs, music or {}]:
        if row.get("music") and row.get("music_end") is not None:
            start=row.get("music_offset",0.)
            points.update((start,start+(row["music_end"]-row["music_start"])/row.get("speed",1.)))
    points.update(row["time"] for row in markers if 0<=row["time"]<=total)
    return sorted({max(0.,min(total,float(x))) for x in points if math.isfinite(x)})


def new_clip(path):
    info=engine.probe(path)
    return dict(**DEFAULT, path=Path(path), start=0.,end=info.duration,duration=info.duration,
                width=info.width,height=info.height,has_audio=info.has_audio)


def photo_clip(source, target, *, duration=5.0):
    """Turn an imported still into an editable clip."""
    seconds = number(duration, 1.0, 30.0)
    with Image.open(source) as image:
        image=ImageOps.exif_transpose(image)
        image.thumbnail((1920,1920))
        image=image.convert('RGB')
        with tempfile.TemporaryDirectory() as tmp:
            photo=Path(tmp)/'photo.png'
            image.save(photo)
            subprocess.run([engine.tool_path('ffmpeg'),'-v','error','-nostdin','-loop','1',
                            '-framerate','24','-i',str(photo),'-t',str(seconds),'-vf',
                            'pad=ceil(iw/2)*2:ceil(ih/2)*2','-pix_fmt','yuv420p','-c:v','libx264',
                            '-preset','veryfast','-crf','15',str(target)], check=True, timeout=60,
                           creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))


def save(path, clips, overlays, music, layout, fit, limit, layers=None, songs=None, markers=None):
    """Persist project edits, copying media that would disappear on exit."""
    path = Path(path).absolute()
    if path.suffix.lower() != '.clipfit':
        raise ValueError('Choose a .clipfit project file.')
    if not clips:
        raise ValueError('Add a video or photo before saving.')
    number(limit, .000001, 100000)
    assets = path.with_suffix('.media')
    copied = {}
    resolved = {}

    def reference(value, generated=False):
        if value not in resolved:
            resolved[value] = Path(value).resolve()
        source = resolved[value]
        if source in copied:
            return copied[source]
        if source.parent == assets:
            return str(source.relative_to(path.parent))
        # Stock clips, imported stills and voice recordings can all be in the
        # application's temporary session folder. Keep them with this project.
        temporary = any(p.name.startswith('clipfit-studio-') for p in source.parents)
        if not (generated or temporary or source.parent.suffix == '.media'):
            return str(source)
        if assets.is_symlink():
            raise ValueError("Save this project beside a regular media folder.")
        assets.mkdir(exist_ok=True)
        digest = hashlib.sha256()
        with source.open('rb') as f:
            while chunk := f.read(1024 * 1024):
                digest.update(chunk)
        # Keep descriptive filenames in the media list after reopening.
        stem = re.sub(r'-[a-f0-9]{16}$', '', source.stem)[:48]
        dest = assets / (stem + '-' + digest.hexdigest()[:16] + source.suffix.lower())
        if dest.is_symlink():
            raise ValueError("Choose a different location for the project media.")
        if not dest.exists():
            with tempfile.TemporaryDirectory(prefix=".clipfit-media-", dir=assets) as work:
                staged = Path(work) / 'media'
                shutil.copyfile(source, staged)
                engine._publish(staged, dest, False)
        copied[source] = str(dest.relative_to(path.parent))
        return copied[source]

    def video_reference(clip):
        c = clip.copy()
        c['path'] = reference(c['path'], c.pop('generated', False))
        return c

    def audio_reference(track):
        audio = dict(track or {})
        if audio.get('music'):
            audio['music'] = reference(audio['music'])
        return audio

    titles = []
    for overlay in overlays:
        row = overlay.copy()
        if row.get('image'):
            row['image'] = reference(row['image'])
        titles.append(row)
    data = dict(version=1, clips=[video_reference(c) for c in clips],
                overlays=titles, music=audio_reference(music),
                layers=[video_reference(c) for c in layers or ()],
                songs=[audio_reference(m) for m in songs or ()],
                layout=layout, fit=fit, limit=limit)
    if markers is not None:
        data["markers"]=normalize_markers(markers)
    # An older editor must not silently discard a new project's motion/markers.
    if data.get("markers") or any(c.get("motion") for c in data["layers"]):
        data["version"]=2
    temp = None
    try:
        with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False, encoding='utf-8') as f:
            temp = Path(f.name)
            json.dump(data, f, default=str, ensure_ascii=False, allow_nan=False)
        os.replace(temp, path)
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def number(value, lo, hi):
    if isinstance(value, bool):
        raise ValueError('A project setting is out of range.')
    try:
        n = float(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError("A project setting must be a number.") from exc
    if not math.isfinite(n) or not lo <= n <= hi:
        raise ValueError('A project setting is out of range.')
    return n


def _file(folder, value):
    """Allow local absolute references and self-contained relative references."""
    if not isinstance(value, str) or not value or any(ord(ch) < 32 for ch in value):
        raise ValueError("Invalid media path.")
    src = Path(value)
    if (value.replace('\\', '/').startswith('//') or
            ':' in value[len(src.drive):] or
            (src.anchor and not src.is_absolute()) or
            '..' in value.replace('\\', '/').split('/')):
        raise ValueError('Please use a local media folder.')
    try:
        source = (folder / src).resolve()
        if str(source).replace('\\', '/').startswith('//'):
            raise ValueError('Please use a local media folder.')
        if not src.is_absolute() and not source.is_relative_to(folder):
            raise ValueError("A project media path is outside its folder.")
        if not source.is_file():
            raise ValueError("Missing media file: " + source.name)
    except (OSError, RuntimeError) as exc:
        raise ValueError("Could not open a project media file.") from exc
    return source


def _overlay(folder, row):
    from .sequence import logo_image

    mark = row.get('watermark', False)
    text = row.get('text', '')
    color = row.get('color', '#ffffff')
    position = row.get('position', 'Center' if mark else 'Bottom')
    size = number(row.get('size', 20 if mark else 32), 12, 96)
    if (not isinstance(mark, bool) or not isinstance(text, str) or len(text) > 2000
            or '\x00' in text or position not in ('Top', 'Center', 'Bottom')
            or not isinstance(color, str) or not re.fullmatch(r'#[a-fA-F0-9]{6}', color)
            or not size.is_integer()):
        raise ValueError('Unsupported text formatting.')
    start = number(row['start'], 0, 1e8)
    end = number(row['end'], start, 1e8)
    if end <= start:
        raise ValueError('End each text overlay after it starts.')
    item = dict(text=text, color=color, position=position, size=int(size), start=start, end=end)
    if 'sticker' in row:
        if not isinstance(row['sticker'], bool):
            raise ValueError('Invalid sticker setting.')
        item['sticker'] = row['sticker']
    if mark:
        item.update(watermark=True, x=number(row.get('x', .94), 0, 1),
                    y=number(row.get('y', .92), 0, 1),
                    opacity=number(row.get('opacity', .7), 0, 1))
        if row.get('image') not in (None, ''):
            image = _file(folder, row['image'])
            logo_image(image, 128, 128)
            item['image'] = image
        elif not text.strip():
            raise ValueError('Choose a logo or enter your watermark text.')
    elif row.get('image') not in (None, ''):
        raise ValueError('A logo image needs a watermark layer.')
    return item


def _read(path, with_tracks, with_markers=False):
    from .sequence import EFFECTS, TRANSITIONS

    if not path.is_file() or path.suffix.lower() != '.clipfit':
        raise ValueError('Open a .clipfit project file.')
    with path.open(encoding='utf-8-sig') as f:
        data = json.load(f)
    if (type(data['version']) is not int or data['version'] not in (1,2) or
            not isinstance(data['clips'], list) or not data['clips'] or
            not isinstance(data['overlays'], list) or
            not isinstance(data.get('layers', []), list) or
            not isinstance(data.get('songs', []), list) or
            not isinstance(data['music'], dict)):
        raise ValueError('This project cannot be opened.')
    if data['layout'] not in LAYOUTS or data['fit'] not in ('fit', 'fill'):
        raise ValueError('Unknown framing setting.')
    number(data['limit'], .000001, 100000)
    # Many cuts can share one source. Open and inspect each source just once.
    files, sources, durations = {}, {}, {}

    def resolve(value):
        if value not in files:
            files[value] = _file(path.parent, value)
        return files[value]

    def video(x, layer=False):
        source = resolve(x['path'])
        if source not in sources:
            sources[source] = new_clip(source)
        c = sources[source].copy()
        for key, low, high in [('speed', .5, 2.), ('intensity', 0, 1), ('zoom', 1, 2),
                               ('fade', 0, 1), ('brightness', -.5, .5), ('contrast', .5, 2),
                               ('volume', 0, 2), ('start', 0, c['duration']),
                               ('end', 0, c['duration'] + .001)]:
            c[key] = number(x.get(key, c[key]), low, high)
        c['end'] = min(c['end'], c['duration'])
        if c['end'] <= c['start']:
            raise ValueError('A clip has invalid trim times.')
        for key, options in [('effect', EFFECTS), ('transition', TRANSITIONS),
                             ('rotate', (0, 90, 180, 270))]:
            value = x.get(key, c[key])
            if isinstance(value, bool) or value not in options:
                raise ValueError('Unsupported clip setting.')
            c[key] = value
        for key in ('flip', 'photo', 'is_photo'):
            if key in x:
                if not isinstance(x[key], bool):
                    raise ValueError('Invalid clip setting.')
                c[key] = x[key]
        if layer:
            c.update(offset=number(x.get('offset', 0), 0, 1e9),
                     x=number(x.get('x', .5), 0, 1),
                     y=number(x.get('y', .5), 0, 1),
                     scale=number(x.get('scale', 1), .1, 1),
                     opacity=number(x.get('opacity', 1), 0, 1))
            if 'motion' in x:
                c['motion']=motion.normalize(x['motion'],c['duration'])
        return c

    def audio(m, primary=False):
        item = dict(music_volume=number(m.get('music_volume', .5 if primary else 1),
                                        0, 1 if primary else 2),
                    music_offset=number(m.get('music_offset', 0), 0, 1e8))
        if primary:
            item['original_volume'] = number(m.get('original_volume', 1), 0, 1)
            if m.get('music') is None:
                return item
        else:
            if 'speed' in m:
                item['speed'] = number(m['speed'], .5, 2)
            if 'fade' in m:
                item['fade'] = number(m['fade'], 0, math.inf)
        src = resolve(m['music'])
        if src not in durations:
            durations[src] = engine.probe_music(src)
        limit = durations[src]
        a = number(m.get('music_start', 0), 0, limit)
        b = limit if m.get('music_end') is None else number(m['music_end'], a, limit+.001)
        if min(b, limit) <= a:
            raise ValueError('The music selection is empty.')
        item.update(music=src, music_start=a, music_end=min(b, limit))
        return item

    clips = [video(x) for x in data['clips']]
    overlays = [_overlay(path.parent, row) for row in data['overlays']]
    base = clips, overlays, audio(data['music'], primary=True), data['layout'], data['fit'], str(data['limit'])
    if not with_tracks and not with_markers:
        return base
    layers = [video(x, layer=True) for x in data.get('layers', [])]
    songs = [audio(m) for m in data.get('songs', [])]
    result=(*base, layers, songs)
    return (*result,normalize_markers(data.get("markers",[]))) if with_markers else result


def normalize_markers(rows):
    if not isinstance(rows,list) or len(rows)>2000:
        raise ValueError("Use at most 2,000 timeline markers.")
    result=[]
    for row in rows:
        if not isinstance(row,dict) or set(row)!={"time","label"}:
            raise ValueError("Invalid timeline marker.")
        label=row["label"]
        if not isinstance(label,str) or not 0<len(label.strip())<=48 or any(ord(c)<32 for c in label):
            raise ValueError("Use a marker label of 1 to 48 visible characters.")
        result.append(dict(time=number(row["time"],0,1e9),label=label.strip()))
    result.sort(key=lambda row:row["time"])
    if any(b["time"]-a["time"]<.001 for a,b in zip(result,result[1:])):
        raise ValueError("Timeline markers must have different times.")
    return result


def read(path, *, with_tracks=False, with_markers=False):
    """Load a project. Request tracks for additional video and music layers."""
    try:
        return _read(Path(path).resolve(), with_tracks, with_markers)
    except (KeyError, TypeError, AttributeError, OverflowError, RecursionError) as exc:
        raise ValueError('The project file contains incomplete or invalid data.') from exc
