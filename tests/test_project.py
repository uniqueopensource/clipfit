"""ClipFit project persistence, including local recordings and watermark layers."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import wave
from PIL import Image

from clipfit import engine, project


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'Media tools required')
class ProjectTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        cls.root = Path(work.name)
        cls.video = cls.root / 'Test video.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'lavfi',
                        '-i', 'testsrc2=size=128x96:rate=24', '-t', '2',
                        '-c:v', 'libx264', str(cls.video)], check=True)
        cls.clip = project.new_clip(cls.video)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(tmp.cleanup)
        self.workspace = Path(tmp.name)
        self.path = self.workspace / 'My project.clipfit'
        self.home = self.workspace / 'clipfit-studio-test'
        self.home.mkdir()
        self.voice = self.home / 'Voice recording.wav'
        with wave.open(str(self.voice), 'wb') as audio:
            audio.setparams((1, 2, 8000, 0, 'NONE', ''))
            audio.writeframes(bytes(16000))
        self.logo = self.home / 'logo.png'
        Image.new('RGBA', (36, 16), (150, 160, 170, 200)).save(self.logo)
        mark = dict(watermark=True, start=.1, end=1.7, size=24, text='Logo',
                    color='#1253ef', position='Center', opacity=.54, x=.05, y=.73)
        self.layers = [mark, dict(mark, image=self.logo, text='')]
        self.music = dict(music=self.voice, music_start=.1, music_end=.9,
                          original_volume=.7, music_volume=.4, music_offset=.5)

    def test_keeps_narration_and_logo_after_session_ends(self):
        clip = dict(self.clip, speed=1.5, rotate=90, flip=True, effect='Grain', transition='Wipe')
        project.save(self.path, [clip], self.layers, self.music, 'Original size', 'fit', '10')
        self.assertEqual(self.layers[1]['image'], self.logo)
        self.assertEqual(self.music['music'], self.voice)
        stored = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertFalse(Path(stored['music']['music']).is_absolute())
        self.assertFalse(Path(stored['overlays'][1]['image']).is_absolute())
        shutil.rmtree(self.home)
        clips, rows, audio, *rest = project.read(self.path)
        self.assertTrue(clips[0]['path'].samefile(self.video))
        self.assertEqual((clips[0]['speed'], clips[0]['effect'], clips[0]['transition']),
                         (1.5, 'Grain', 'Wipe'))
        self.assertEqual(rows[0], self.layers[0])
        self.assertTrue(rows[1]['image'].is_file())
        self.assertEqual(audio['music_offset'], .5)
        self.assertEqual(audio['music_start'], .1)
        self.assertEqual(audio['music_end'], .9)
        self.assertEqual(engine.probe_music(audio['music']), 1)
        self.assertEqual(rest, ['Original size', 'fit', '10'])
        copy = self.workspace / 'copy.clipfit'
        project.save(copy, clips, rows, audio, *rest)
        shutil.rmtree(self.path.with_suffix('.media'))
        clips, rows, audio, *_ = project.read(copy)
        self.assertTrue(audio['music'].is_file() and rows[1]['image'].is_file())

    def test_generated_video_survives_moving_the_project(self):
        sample = self.home / 'Test.mp4'
        shutil.copyfile(self.video, sample)
        clip = dict(self.clip, path=sample, generated=True, is_photo=True)
        project.save(self.path, [clip, clip], [], {}, 'Original size', 'fit', '10')
        self.assertEqual(len(list(self.path.with_suffix('.media').iterdir())), 1)
        shutil.rmtree(self.home)
        dest = self.workspace / 'Moved'
        dest.mkdir()
        shutil.move(str(self.path.with_suffix('.media')), str(dest))
        moved = Path(shutil.move(str(self.path), str(dest)))
        clips, rows, music, *_ = project.read(moved)
        self.assertTrue(clips[0]['path'].is_file())
        self.assertTrue(clips[0]['is_photo'])
        self.assertEqual(music['music_offset'], 0.)
        self.assertEqual(len(clips), 2)

    def test_extra_tracks_and_stickers_survive_old_session_and_save_as(self):
        sample = self.home / 'Overlay.mp4'
        shutil.copyfile(self.video, sample)
        first = dict(self.clip, path=sample, generated=True, photo=True,
                     offset=.3, x=.12, y=.81, scale=.3, opacity=.65)
        layers = [first, dict(first, offset=.7, x=.35, y=.99, start=.5, speed=1.25)]
        songs = [dict(music=self.voice, music_start=.1, music_end=.8,
                      music_offset=i/10, music_volume=1.3, speed=1.2, fade=.2)
                 for i in (2, 6)]
        sticker = dict(text='★', sticker=True, start=.2, end=.8, color='#ffde6b',
                       position='Center', size=70)
        project.save(self.path, [self.clip], [sticker], self.music, 'Original size',
                     'fit', '10', layers=layers, songs=songs)
        self.assertEqual(songs[0]['music'], self.voice)
        self.assertIn('generated', first)
        self.assertEqual(len(list(self.path.with_suffix('.media').iterdir())), 2)
        shutil.rmtree(self.home)
        with patch.object(engine, 'probe_music', wraps=engine.probe_music) as probe:
            saved = project.read(self.path, with_tracks=True)
            self.assertEqual(probe.call_count, 1)
        self.assertEqual(saved[1], [sticker])
        copy = self.workspace / 'Another.clipfit'
        project.save(copy, *saved)
        shutil.rmtree(self.path.with_suffix('.media'))
        *base, extra, audio = project.read(copy, with_tracks=True)
        self.assertEqual(len(project.read(copy)), 6)
        self.assertEqual(len(extra), len(layers))
        self.assertEqual(len(audio), len(songs))
        for expected, item in zip(layers, extra):
            self.assertTrue(item['path'].is_file())
            self.assertEqual(item, dict({k: v for k, v in expected.items()
                                         if k != 'generated'}, path=item['path']))
        for expected, item in zip(songs, audio):
            self.assertTrue(item['music'].is_file())
            self.assertEqual(item, dict(expected, music=base[2]['music']))

    def test_no_artificial_track_or_file_size_limit(self):
        # Exercise the old file-size and item-count boundaries in one round trip.
        title = dict(text='a' * 1999, start=.1, end=.7)
        project.save(self.path, [self.clip] * 501, [title] * 2001, {},
                     'Original size', 'fit', '10', layers=[self.clip] * 501,
                     songs=[self.music] * 501)
        self.assertGreater(self.path.stat().st_size, 4_000_000)
        with patch.object(engine, 'probe', wraps=engine.probe) as probe:
            saved = project.read(self.path, with_tracks=True)
            self.assertEqual(probe.call_count, 1)
        self.assertEqual([len(saved[i]) for i in (0, 1, 6, 7)], [501, 2001, 501, 501])
        self.assertIsNot(saved[6][0], saved[6][-1])

    def test_old_project_track_defaults_and_invalid_track_entries(self):
        project.save(self.path, [self.clip], [], {}, 'Original size', 'fit', '10')
        old = json.loads(self.path.read_text(encoding='utf-8'))
        old.pop('layers')
        old.pop('songs')
        self.path.write_text(json.dumps(old), encoding='utf-8')
        self.assertEqual(project.read(self.path, with_tracks=True)[6:], ([], []))
        for section, entry in [('layers', dict(path=str(self.video), offset=-.1)),
                               ('layers', dict(path=str(self.video), scale=0)),
                               ('layers', dict(path=str(self.video), opacity=1.01)),
                               ('songs', dict(music=str(self.voice), music_start=1.2)),
                               ('songs', dict(music=str(self.voice), music_volume=-1)),
                               ('songs', dict(music=str(self.voice), music_offset=-1))]:
            with self.subTest(section=section, entry=entry):
                data = {**old, section: [entry]}
                self.path.write_text(json.dumps(data), encoding='utf-8')
                with self.assertRaises(ValueError):
                    project.read(self.path, with_tracks=True)

    def test_invalid_paths_and_media_data_are_refused(self):
        project.save(self.path, [self.clip], self.layers, self.music, 'Original size', 'fit', '10')
        source = self.path.read_text(encoding='utf-8')
        for key, value in [('path', '//fileserver/share/clip.mp4'), ('path', 'https://example.com/a'),
                           ('path', '../Test video.mp4'), ('path', 'a\x00b'), ('path', 42),
                           ('speed', .001), ('effect', 'unsupported'), ('rotate', 14),
                           ('transition', 'unsupported'), ('end', 0), ('start', float('nan'))]:
            with self.subTest(key=key, value=value):
                data = json.loads(source)
                data['clips'][0][key] = value
                self.path.write_text(json.dumps(data), encoding='utf-8')
                with self.assertRaises(ValueError):
                    project.read(self.path)

        for section, key, value in [('music', 'music_offset', -1), ('music', 'music_end', 0),
                                    ('music', 'music', '//server/a.wav'), ('overlays', 'x', 1.5),
                                    ('overlays', 'opacity', -.01), ('overlays', 'end', .1),
                                    ('overlays', 'image', '../logo.png')]:
            with self.subTest(section=section, key=key):
                data = json.loads(source)
                target = data[section][1] if section == 'overlays' else data[section]
                target[key] = value
                self.path.write_text(json.dumps(data), encoding='utf-8')
                with self.assertRaises(ValueError):
                    project.read(self.path)
