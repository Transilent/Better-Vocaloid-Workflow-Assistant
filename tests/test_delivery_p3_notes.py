"""PCM score ingestion, editor triggers and bold subtitle delivery."""
import csv
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

import mido
import numpy as np

from tests.factories import structural_note_fixture
from tests.test_delivery_alpha import _FFMPEG
from tests.test_delivery_handoff import song
from vwa.delivery.choreography import NoteSpan, SongChoreographyIR, VocalActivitySpan
from vwa.delivery.choreography_sources import build_song_choreography, score_candidates
from vwa.delivery.handoff import build_handoff_pack
from vwa.delivery.handoff_alpha import render_alpha_overlay
from vwa.delivery.handoff_subtitles import render_karaoke_ass
from vwa.delivery.pv_sections import slice_choreography_range
from vwa.delivery.pv_templates import resolve_template_config
from vwa.formats.lyrics_io import Cue, TimedWord


class NoteTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.mix, self.ir = song(self.root)
        self.ir.notes = [
            NoteSpan(0, 1600, 'held', 0, 50, 'score_to_mix'),
            NoteSpan(800, 2400, 'low', 0, 60, 'score_to_mix', 2, 45, 'a'),
            NoteSpan(820, 4800, 'high', 0, 72, 'score_to_mix', 2, 90, '哈'),
            NoteSpan(1600, 2400, 'other', 1, 65, 'score_to_mix'),
            NoteSpan(2400, 8000, 'last', 0, 67, 'score_to_mix'),
        ]
        self.ir.vocal_activity = [VocalActivitySpan(0, 900, -12.), VocalActivitySpan(1600, 4800)]

    def test_schema(self):
        doc = self.ir.to_dict()
        self.assertEqual(SongChoreographyIR.from_dict(doc), self.ir)
        del doc['notes'], doc['vocal_activity']
        self.assertEqual(SongChoreographyIR.from_dict(doc), replace(self.ir, notes=[], vocal_activity=[]))
        for key, bad in [('pitch', 128), ('channel', -1), ('velocity', 128), ('note_id', 'low'),
                         ('track_index', -1), ('map_id', 'bad'), ('carried_over', 1)]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                doc = self.ir.to_dict()
                doc['notes'][0][key] = bad
                SongChoreographyIR.from_dict(doc)
        # Wave U4 (DP-5): out-of-bounds note start and vocal_activity end are clamped with warnings.
        doc = self.ir.to_dict()
        doc['notes'][0]['start'] = -1
        clamped_note = SongChoreographyIR.from_dict(doc)
        self.assertEqual(clamped_note.notes[0].start, 0)
        self.assertTrue(clamped_note.warnings)
        for bad in [dict(peak_db=float('inf')), dict(source=' ')]:
            with self.assertRaises(ValueError):
                span = replace(self.ir.vocal_activity[0], **bad)
                replace(self.ir, vocal_activity=[span]).validate()
        clamped_act = replace(self.ir, vocal_activity=[replace(self.ir.vocal_activity[0], end=999999)], warnings=[])
        clamped_act.validate()
        self.assertEqual(clamped_act.vocal_activity[0].end, self.ir.clock.duration_frames)
        self.assertTrue(clamped_act.warnings)

    def test_tempo_and_selection(self):
        path = self.root / 'exports' / 'song.midi'
        path.parent.mkdir()
        midi = mido.MidiFile(ticks_per_beat=480)
        tempo = midi.add_track()
        tempo.append(mido.MetaMessage('set_tempo', tempo=500000))
        tempo.append(mido.MetaMessage('set_tempo', tempo=1000000, time=480))
        track = midi.add_track()
        for pitch in (61, 63):
            track.append(mido.Message('note_on', note=pitch, channel=3, velocity=87))
            track.append(mido.Message('note_off', note=pitch, channel=3, time=480))
        midi.save(path)
        receipt = dict(output_sha256=self.ir.assets['mix']['sha256'], timeline=dict(render_start_frame=800))
        ir = build_song_choreography(self.root, mix_audio_path=self.mix, mix_receipt=receipt)
        self.assertEqual([(n.start, n.end, n.carried_over) for n in ir.notes], [(0, 3200, True), (3200, 11200, False)])
        self.assertEqual((ir.notes[0].channel, ir.notes[0].velocity, ir.notes[0].track_index), (3, 87, 1))
        self.assertEqual(ir.assets['score']['path'], 'exports/song.midi')
        ir = build_song_choreography(self.root, mix_audio_path=self.mix, lyrics_source=path)
        self.assertEqual(len(ir.notes), 2)
        self.assertFalse(ir.lyrics)

    def test_discovery(self):
        self.assertFalse(list(score_candidates(None)))
        for name in ('exports/old.vwa.svp', 'delivery/handoff/out.mid', 'tuning/chosen.ustx',
                     'exports/alternative.midi', 'midi/lead/lead.mid', 'midi/vocals.mid'):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        self.assertEqual([p.name for p in score_candidates(self.root)],
                         ['chosen.ustx', 'alternative.midi', 'lead.mid', 'vocals.mid'])
        explicit = self.root / 'standalone.mid'
        explicit.touch()
        self.assertEqual(list(score_candidates(None, explicit)), [explicit])

    def test_native_scores(self):
        for ext in ('svp', 'ustx'):
            path = self.root / ('native.' + ext)
            structural_note_fixture(path, ext)
            ir = build_song_choreography(self.root, mix_audio_path=self.mix, score_path=path)
            self.assertEqual([(n.pitch, n.channel, n.velocity) for n in ir.notes],
                             [(72, None, None), (60, None, None), (64, None, None)])
            self.assertEqual(ir.notes[0].lyric, 'a')
            self.assertEqual(ir.notes[0].end, 4000)

    def test_voiced_runs(self):
        path = self.root / 'midi/lead/lead.pitch.npz'
        path.parent.mkdir(parents=True)
        for peak in (-10., float('nan')):
            np.savez(path, schema=2, time_step=.01, midi_pitch=[60] * 5, voiced_mask=[1, 1, 0, 0, 1],
                     rms_db=[-30, peak, -80, -80, -16])
            receipt = dict(output_sha256=self.ir.assets['mix']['sha256'], timeline=dict(render_start_frame=40))
            ir = build_song_choreography(self.root, mix_audio_path=self.mix, mix_receipt=receipt)
            expected = [VocalActivitySpan(0, 120, -10.), VocalActivitySpan(280, 360, -16.)]
            self.assertEqual(ir.vocal_activity, expected if np.isfinite(peak) else [])

    def test_clip(self):
        clip = slice_choreography_range(self.ir, 800, 2400)
        self.assertEqual([(n.start, n.end, n.carried_over) for n in clip.notes],
                         [(0, 800, True), (0, 1600, False), (20, 1600, False), (800, 1600, False)])
        self.assertEqual(clip.vocal_activity, [VocalActivitySpan(0, 100, -12.), VocalActivitySpan(800, 1600)])
        self.assertTrue(slice_choreography_range(clip, 0, 800).notes[0].carried_over)
        self.assertEqual([n.note_id for n in slice_choreography_range(self.ir, 2400, 3000).notes], ['high', 'last'])

    def test_pack(self):
        self.ir.assets['score'] = dict(path='tuning/private.mid', sha256='a' * 64)
        pack = build_handoff_pack(self.root, mix_audio_path=self.mix, ir=self.ir, start_frame=400, alpha_fps=60)
        manifest = json.loads((pack / 'manifest.json').read_bytes())
        files = {f['path']: f['sha256'] for f in manifest['files']}
        self.assertEqual(set(files), {p.relative_to(pack).as_posix() for p in pack.rglob('*') if p.is_file()}
                         - {'manifest.json'})
        for name, digest in files.items():
            raw = (pack / name).read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), digest)
            self.assertNotIn(self.root.name.encode(), raw)
            self.assertNotIn(b'private.mid', raw)
        for suffix, count in [('', 5), ('-Track-01', 4), ('-Track-02', 1)]:
            with (pack / f'markers/Notes{suffix}.csv').open(encoding='utf8', newline='') as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), count)
            if not suffix:
                self.assertEqual(rows[0]['carried_over'], 'True')
                self.assertEqual((rows[1]['start_pcm'], rows[1]['start_frame']), ('400', '3'))
                self.assertEqual(rows[3]['velocity'], '')
        data = json.loads((pack / 'after-effects/Composition.json').read_bytes())
        first, second = data['note_tracks']
        self.assertEqual([(e['frame'], e['flip']) for e in first['events']], [(3, True), (15, False)])
        chord = first['events'][0]
        self.assertEqual((chord['pitch'], chord['velocity'], chord['chord_size']), (72, 90, 2))
        self.assertIn('N60 a', chord['label'])
        self.assertIn('N72 哈', chord['label'])
        self.assertFalse(second['events'][0]['velocity_known'])
        self.assertEqual(second['events'][0]['velocity'], -1)
        jsx = (pack / 'after-effects/BuildComposition.jsx').read_text('utf-8-sig')
        self.assertNotRegex(jsx, r'\b(?:const|let)\b|=>|\beval\s*\(')
        for token in ('addNoteController', 'guideLayer = true', 'ADBE Effect Parade', 'ADBE Slider Control',
                      'KeyframeInterpolationType.HOLD', 'ADBE Marker', '"Pitch", "Velocity", "Flip", "Duration"'):
            self.assertIn(token, jsx)
        timeline = json.loads((pack / 'timeline/Song.otio').read_bytes())
        self.assertEqual(timeline['OTIO_SCHEMA'], 'Timeline.1')
        markers = timeline['tracks']['markers']
        self.assertEqual({m['color'] for m in markers}, {'GREEN', 'BLUE', 'RED', 'PURPLE'})
        notes = [m for m in markers if m['color'] == 'PURPLE']
        self.assertEqual(len(notes), 3)
        self.assertEqual(notes[0]['OTIO_SCHEMA'], 'Marker.2')
        self.assertIn('T1 N72', notes[0]['name'])
        self.assertIn('velocity=90', notes[0]['comment'])

    def test_bold(self):
        self.assertEqual(resolve_template_config('kichiku_bold')['lyric_style'], 'kichiku_bold')
        cue = Cue(.003, 2.007, 'a{b}', (TimedWord(.003, .333, 'a'), TimedWord(.501, 2.007, '{b}')))
        for w, h in [(1920, 1080), (1080, 1920)]:
            ass = render_karaoke_ass([cue], width=w, height=h, style_mode='kichiku_bold',
                                      translation_cues=[Cue(0, 2, 'English')])
            for token in (r'\fscx124\fscy124\t(0,110,\fscx100\fscy100)', r'\{b\}', ',Translation,',
                          '&H0000EAFF', ',6.0,3.0,2,', 'English'):
                self.assertIn(token, ass)
            self.assertEqual(sum(map(int, re.findall(r'\\kf(\d+)', ass))), 201)

    @unittest.skipUnless(_FFMPEG, 'FFmpeg unavailable')
    def test_bold_alpha(self):
        ass = render_karaoke_ass([Cue(0, .2, 'POP')], style_mode='kichiku_bold', font_name='Arial')
        (self.root / 'lyrics.ass').write_text(ass, encoding='utf8')

        def decode(*args):
            raw = subprocess.check_output([_FFMPEG, '-v', 'error', *args, '-frames:v', '1',
                                           '-pix_fmt', 'rgba', '-f', 'rawvideo', '-'], cwd=self.root, timeout=60)
            return np.frombuffer(raw, dtype='uint8').reshape(-1, 4)

        # Re-composite straight RGB over black and compare to libass coverage-weighted output.
        ref = decode('-f', 'lavfi', '-i', 'color=c=black@0.0:s=1920x1080:r=30:d=0.2,format=rgba',
                     '-vf', 'ass=lyrics.ass:alpha=1')
        edge = (ref[:, 3] > 40) & (ref[:, 3] < 190) & (ref[:, 0] > 5)
        self.assertGreater(edge.sum(), 50)
        for preset in ('png_sequence', 'prores_4444'):
            receipt = render_alpha_overlay(self.root, ass, duration_seconds=.2, preset=preset, ffmpeg_path=_FFMPEG)
            self.assertEqual(receipt['alpha_mode'], 'straight')
            rgba = decode('-i', receipt['path'])
            np.testing.assert_allclose(rgba[edge, 0] * (rgba[edge, 3] / 255.), ref[edge, 0], atol=5)
            self.assertEqual(rgba[0, 3], 0)
            self.assertTrue(np.any((rgba[:, 0] > 230) & (rgba[:, 1] > 205) & (rgba[:, 3] == 255)))
            self.assertTrue(np.any((rgba[:, 3] > 20) & (rgba[:, 3] < 230)))


if __name__ == '__main__':
    unittest.main()
