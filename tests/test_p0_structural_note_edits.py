"""Native structural edits and cached reference export regression tests."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from xml.dom import minidom
from zipfile import ZipFile
import json
import sys
import tempfile
import unittest
import wave

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from vwa.analysis.pitch_accuracy import save_pitch
from vwa.app.common import atomic_json, file_hash
from vwa.formats.vpr_adapter import SEQUENCE
from vwa.tuning import tuning_workflow as workflow, vocal_timbre
from vwa.tuning.tuning_clock import SV_QUARTER
from vwa.tuning.tuning_score_edits import normalize_edits, plan_merge_notes
from vwa.tuning.tuning_timeline import ProjectNotes, draft_projection, normalize_timeline_draft


FORMATS = ('svp', 'ustx', 'acep', 'vpr', 'vsqx3', 'vsqx4')
NOTES = ((0, 480, 72), (480, 480, 60), (1440, 480, 64))
BLICK = SV_QUARTER // 480
INSERT_ID = 'ins_0123456789ab'


def fixture(path, format, notes=NOTES, *, protected=False, linked=False):
    if format == 'svp':
        native = [dict(onset=a * BLICK, duration=b * BLICK, pitch=c, lyrics='a', phonemes='', attributes={})
                  for a, b, c in notes]
        if protected:
            native[0]['phonemes'] = 'a'
        data = {'version': '1.0.0', 'time': {'tempo': [{'position': 0, 'bpm': 120}]},
                'tracks': [{'name': 'Fixtures', 'mainRef': {'isInstrumental': False},
                            'mainGroup': {'notes': native, 'parameters': {}}, 'groups': []}]}
    elif format == 'ustx':
        native = [dict(position=a, duration=b, tone=c, lyric='a') for a, b, c in notes]
        if protected:
            native[0]['pitch'] = {'data': [{'x': 0, 'y': 30, 'shape': 'io'}]}
        data = {'ustx_version': '0.6', 'tempos': [{'position': 0, 'bpm': 120}],
                'tracks': [{'track_name': 'Fixtures'}], 'wave_parts': [], 'expressions': {},
                'voice_parts': [dict(track_no=0, position=0, duration=2400, notes=native, curves=[])]}
        path.write_text(yaml.safe_dump(data), encoding='utf-8')
        return path
    elif format == 'acep':
        native = [dict(pos=a, dur=b, pitch=c, lyric='a') for a, b, c in notes]
        if protected:
            native[0]['pronunciation'] = 'a'
        data = {'version': 9, 'beatsPerBar': 4, 'tempos': [{'position': 0, 'bpm': 120}],
                'tracks': [{'type': 'sing', 'name': 'Fixtures', 'patterns': [
                    dict(uuid='clip', pos=0, dur=2400, clipPos=0, clipDur=2400, notes=native, parameters={})]}]}
    elif format == 'vpr':
        native = [dict(pos=a, duration=b, number=c, lyric='a', phoneme='a', velocity=64,
                       isProtected=protected and a == 0) for a, b, c in notes]
        if linked:
            native[0].update(lyric='man', phoneme='m { n')
            native[1].update(lyric='-', phoneme='- n')
        model = {'version': {'major': 6, 'minor': 0, 'revision': 0},
                 'masterTrack': {'tempo': {'events': [{'pos': 0, 'value': 12000}]}},
                 'tracks': [{'type': 0, 'name': 'Fixtures', 'parts': [
                     dict(pos=0, duration=2400, voice={'langID': int(linked)}, notes=native, controllers=[])]}]}
        with ZipFile(path, 'w') as archive:
            archive.writestr(SEQUENCE, json.dumps(model))
            archive.writestr('Project/Additional/opaque.bin', b'preserve archive member')
        return path
    else:
        version = int(format[-1])
        part, tick, duration, tone, volume, lyric, phone, style, bank, bpm, name, controller, value = (
            ('musicalPart', 'posTick', 'durTick', 'noteNum', 'velocity', 'lyric', 'phnms',
             'noteStyle', 'vBS', 'bpm', 'trackName', 'mCtrl', 'attr') if version == 3
            else ('vsPart', 't', 'dur', 'n', 'v', 'y', 'p', 'nStyle', 'bs', 'v', 'name', 'cc', 'v'))
        nodes = []
        for index, (at, length, pitch) in enumerate(notes):
            lock = int(protected and index == 0)
            nodes.append(f'<note f:id="original-{index}"><{tick}>{at}</{tick}><{duration}>{length}</{duration}>'
                         f'<{tone}>{pitch}</{tone}><{volume}>64</{volume}><{lyric}>a</{lyric}>'
                         f'<{phone} lock="{lock}">a</{phone}><{style}/><f:note keep="{index}"/></note>')
        static = (f'<{controller}><{tick}>0</{tick}><{value} id="{"PBS" if version == 3 else "S"}">'
                  f'2</{value}></{controller}>')
        content = '<f:sibling/><!--ordered metadata-->'.join(nodes)
        path.write_text(f'<vsq{version} xmlns="http://www.yamaha.co.jp/vocaloid/schema/vsq{version}/" '
                        f'xmlns:f="urn:fixture"><masterTrack><resolution>480</resolution><preMeasure>0</preMeasure>'
                        f'<tempo><{tick}>0</{tick}><{bpm}>12000</{bpm}></tempo></masterTrack>'
                        f'<vsTrack><{name}>Fixtures</{name}><{part}><{tick}>0</{tick}><playTime>2400</playTime>'
                        f'<singer><{tick}>0</{tick}><{bank}>0</{bank}></singer>{static}{content}'
                        f'<f:tail/></{part}></vsTrack></vsq{version}>', encoding='utf-8')
        return path
    path.write_text(json.dumps(data), encoding='utf-8')
    return path


def insert(at=960, pitch=60, *, scale=1):
    return {'op': 'insert', 'insert_id': INSERT_ID, 'track_index': 0,
            'onset': at * scale, 'duration': 480 * scale, 'pitch': pitch, 'lyric': 'a'}


def view(project):
    return [(row['project_onset_tick'] // BLICK, row['duration_tick'] // BLICK, row['pitch'], row['lyric'])
            for row in project.score_editor.context['notes']]


class StructuralTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def source(self, format, label='source', **kwargs):
        extension = 'vsqx' if format.startswith('vsqx') else format
        return fixture(self.root / f'{label}-{format}.{extension}', format, **kwargs)

    def test_native_round_trips(self):
        for format in FORMATS:
            source = self.source(format)
            project = ProjectNotes.load(source)
            first, second, third = project.notes
            scale = BLICK if format == 'svp' else 1
            original = [(a, b, c, 'a') for a, b, c in NOTES]
            cases = {
                'delete': ([{'note_id': second, 'deleted': True}], [original[0], original[2]]),
                'merge': (plan_merge_notes(project.score_editor, first, second),
                          [(0, 960, 72, 'a'), original[2]]),
                'split': ([{'note_id': first, 'split': {'onset': 240 * scale, 'pitch': 60}}],
                          [(0, 240, 72, 'a'), (240, 240, 60, '-'), *original[1:]]),
                'insert': ([insert(scale=scale)], [*original[:2], (960, 480, 60, 'a'), original[2]]),
                'replace': ([{'note_id': second, 'deleted': True}, insert(at=480, scale=scale)], original),
            }
            source_sha = file_hash(source)
            for name, (edits, expected) in cases.items():
                with self.subTest(format=format, operation=name):
                    target = source.with_stem(f'{format}-{name}')
                    workflow.export_current_project(source, project.sha256, {'note_edits': edits}, target, {})
                    self.assertEqual(view(ProjectNotes.load(target)), expected)
                    self.assertEqual(file_hash(source), source_sha)
                    if format.startswith('vsqx'):
                        original_xml = minidom.parse(str(source))
                        xml = minidom.parse(str(target))
                        old_peers = original_xml.getElementsByTagName('note')
                        new_peers = xml.getElementsByTagName('note')
                        self.assertEqual(old_peers[-1].toxml(), new_peers[-1].toxml())
                        self.assertEqual(new_peers[-1].getAttribute('f:id'), 'original-2')
                        self.assertEqual(len(xml.getElementsByTagName('f:sibling')), 2)
                        for tag in ('singer', 'f:tail', 'mCtrl' if format.endswith('3') else 'cc'):
                            self.assertEqual(original_xml.getElementsByTagName(tag)[0].toxml(),
                                             xml.getElementsByTagName(tag)[0].toxml())
                        if name in ('merge', 'delete', 'replace'):
                            self.assertNotIn('original-1', [node.getAttribute('f:id') for node in new_peers])
                        if name in ('merge', 'split'):
                            self.assertEqual(new_peers[0].getAttribute('f:id'), 'original-0')
                    if format == 'vpr':
                        with ZipFile(target) as archive:
                            self.assertEqual(archive.read('Project/Additional/opaque.bin'), b'preserve archive member')

    def test_transaction_native_bindings(self):
        from vwa.formats.edit_bindings import extract_editable_score
        from vwa.tuning.edit_plan import EditOperation, EditPlan
        from vwa.tuning.score_edit_engine import ScoreEditEngine
        for host in FORMATS:
            with self.subTest(host=host):
                data = workflow.read_project(self.source(host))
                fmt = 'vsqx' if host.startswith('vsqx') else host
                key = next(iter(extract_editable_score(data, fmt).notes))
                plan = EditPlan((EditOperation('update', dict(note_id=key, patch=dict(pitch=66))),))
                receipt = ScoreEditEngine.apply(data, fmt, plan)
                self.assertTrue(receipt.ok, receipt.preview.conflicts)
                updated = extract_editable_score(receipt.output_data, fmt)
                self.assertEqual(updated.notes[key].pitch_cents, 6600)

    def test_open_short_split(self):
        from vwa.tuning.edit_policy import EditPolicy
        project = ProjectNotes.load(self.source('svp'), policy=EditPolicy())
        first = next(iter(project.notes))
        result = project.with_note_edits([dict(note_id=first, split=dict(onset=4 * BLICK))])
        self.assertEqual(len(result.notes), 4)

    def test_protection_guards(self):
        for format in FORMATS:
            with self.subTest(format=format):
                protected = ProjectNotes.load(self.source(format, 'protected', protected=True))
                a, b, _ = protected.notes
                scale = BLICK if format == 'svp' else 1
                for edit in ({'note_id': a, 'deleted': True}, {'note_id': a, 'split': {'onset': 240 * scale}}):
                    with self.assertRaisesRegex(ValueError, '[\u4e00-\u9fff]'):
                        protected.with_note_edits([edit])
                with self.assertRaisesRegex(ValueError, '[\u4e00-\u9fff]'):
                    plan_merge_notes(protected.score_editor, a, b)
                project = ProjectNotes.load(self.source(format))
                with self.assertRaisesRegex(ValueError, '重叠'):
                    project.with_note_edits([insert(at=260, scale=scale)])
                with self.assertRaisesRegex(ValueError, '25 毫秒'):
                    project.with_note_edits([{'note_id': next(iter(project.notes)), 'split': {'onset': 4 * scale}}])
                only = ProjectNotes.load(self.source(format, 'one', notes=NOTES[:1]))
                with self.assertRaisesRegex(ValueError, '至少一个'):
                    only.with_note_edits([{'note_id': next(iter(only.notes)), 'deleted': True}])
        linked = ProjectNotes.load(self.source('vpr', 'linked', linked=True))
        with self.assertRaisesRegex(ValueError, '保护|续唱'):
            linked.with_note_edits([{'note_id': next(iter(linked.notes)), 'deleted': True}])

    def test_draft_projection_and_undo(self):
        project = ProjectNotes.load(self.source('ustx'))
        a, b, c = project.notes
        edits = [{'note_id': a, 'split': {'onset': 240, 'lyric': 'new', 'pitch': 61}},
                 {'note_id': b, 'deleted': True}, insert(at=480)]
        payload = {'schema_version': 2, 'input_sha256': project.sha256, 'regions': [],
                   'options': {'note_edits': edits}}
        saved = normalize_timeline_draft(project.sha256, json.loads(json.dumps(payload)))
        self.assertEqual(saved['options']['note_edits'], normalize_edits(edits))
        projected = draft_projection(project, saved)
        self.assertEqual(projected.edit_track_indices(), {0})
        self.assertNotIn(b, projected.notes)
        self.assertEqual(projected.notes[a]['end'], .25)
        self.assertEqual(projected.notes[INSERT_ID]['start'], .5)
        self.assertIn(c, projected.notes)
        self.assertEqual(next(iter(projected.tracks.values()))['noteCount'], 4)
        self.assertEqual(projected.with_note_edits([]).notes, project.notes)
        self.assertEqual(projected.with_note_edits([]).with_note_edits(edits).notes, projected.notes)
        with self.assertRaisesRegex(ValueError, '删除不能'):
            normalize_edits([{'note_id': b, 'deleted': True, 'pitch': 62}])

    def test_reference_export_rebinds_pitch_and_cached_world_to_edited_score(self):
        job = self.root / 'job'
        base = job / 'exports/base/voices.svp'
        base.parent.mkdir(parents=True)
        fixture(base, 'svp')
        base_sha = file_hash(base)
        source = job / 'exports/voices.svp'
        authored = workflow.read_project(base)
        authored['tracks'][0]['mainGroup']['parameters']['pitchDelta'] = {
            'mode': 'linear', 'points': [0, -1200, 480 * BLICK, -1200, 600 * BLICK, 0]}
        source.write_text(json.dumps(authored), encoding='utf-8')
        source_sha = file_hash(source)
        audio = job / 'audio/vocals.wav'
        audio.parent.mkdir()
        frames = np.arange(40000) / 16000
        audio_samples = ((.17 + .12 * np.sin(2 * np.pi * frames)) * np.sin(2 * np.pi * 261.626 * frames))
        with wave.open(str(audio), 'wb') as writer:
            writer.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
            writer.writeframes((32767 * audio_samples).astype('<i2').tobytes())
        midi = np.full(250, 60., dtype=np.float32)
        midi[100:150] = 60.25
        midi[150:] = 64.
        measure = SimpleNamespace(midi_pitch=midi, voiced_mask=np.ones(250, dtype=bool), time_step_seconds=.01)
        pitch_cache = job / 'midi/vocals.pitch.npz'
        save_pitch(pitch_cache, measure)
        audio_row = {'track_index': 0, 'voice': 'vocals', 'audio_path': 'audio/vocals.wav'}
        atomic_json(job / 'request.json', {'language': 'zh'})
        atomic_json(job / 'exports/report.json', {
            'reference_handoff': {'expression_tier': 'pitch_only', 'base_outputs': {'svp': 'exports/base/voices.svp'},
                                  'tracks': [audio_row]},
            'projects': {'tracks': [{'pitch_source': {'source_sha256': file_hash(pitch_cache)}}]},
        })
        atomic_json(job / 'exports/receipts.json', {
            'exports/base/voices.svp': {'kind': 'clean_base', 'sha256': base_sha},
            'exports/voices.svp': {'base_output': 'exports/base/voices.svp', 'sha256': source_sha},
        })
        cache = job / 'temp/reference-features/track-0.timbre.npz'
        times = np.arange(250) * .01
        world = np.column_stack([times, -15. + 4 * np.sin(times * 8), -30. + 14 * np.sin(times * 9),
                                 np.full(250, .85), np.full(250, -18.), midi, np.ones(250)])
        with patch.object(vocal_timbre, 'feature_frames', return_value=(world, {'hop_seconds': .01})):
            vocal_timbre.cached_features(audio, [(0., .5, 72.), (.5, 1., 60.), (1.5, 2., 64.)], cache)
        cache_sha = file_hash(cache)
        project = ProjectNotes.load(source)
        first, ghost, _ = project.notes
        edits = [{'note_id': first, 'pitch': 60, 'split': {'onset': 240 * BLICK}},
                 {'note_id': ghost, 'deleted': True}, insert(scale=BLICK)]
        options = {'note_edits': edits, 'expression_mode': 'reference', 'track_indices': [0],
                   'reference_sources': [{'track_index': 0, 'voice': 'vocals', 'path': str(audio)}],
                   'reference_dynamics': True, 'reference_breathiness': True, 'stabilize_pitch_intonation': False}
        session = workflow.create_session(source, self.root / 'session', job=job)
        with patch.object(vocal_timbre, 'feature_frames', side_effect=AssertionError('WORLD cache should be reused')):
            candidate = workflow.run_session(session, options)
        result = workflow.read_project(candidate['output'])
        group = result['tracks'][0]['mainGroup']
        self.assertEqual([(note['onset'] // BLICK, note['pitch']) for note in group['notes']],
                         [(0, 60), (240, 60), (960, 60), (1440, 64)])
        points = np.asarray(group['parameters']['pitchDelta']['points']).reshape(-1, 2)
        for start, end, cents in ((0, 240, 0), (240, 480, 0), (1000, 1380, 25)):
            window = points[(points[:, 0] > start * BLICK) & (points[:, 0] < end * BLICK), 1]
            self.assertGreater(window.size, 5)
            self.assertLess(np.max(abs(window - cents)), 1)
        self.assertFalse(np.any((points[:, 0] > 481 * BLICK) & (points[:, 0] < 959 * BLICK)))
        self.assertIn('loudness', group['parameters'])
        self.assertIn('breathiness', group['parameters'])
        self.assertEqual(file_hash(cache), cache_sha)
        self.assertEqual(file_hash(source), source_sha)
        self.assertEqual(file_hash(base), base_sha)

        for format in FORMATS[1:]:
            with self.subTest(reference_format=format):
                extension = 'vsqx' if format.startswith('vsqx') else format
                native = fixture(job / f'exports/voices.{extension}', format)
                native_base = job / f'exports/base/voices.{extension}'
                native_base.write_bytes(native.read_bytes())
                native_base_sha = file_hash(native_base)
                original = ProjectNotes.load(native)
                report_path = job / 'exports/report.json'
                report = json.loads(report_path.read_text(encoding='utf-8'))
                base_name = native_base.relative_to(job).as_posix()
                report['reference_handoff']['base_outputs'][extension] = base_name
                atomic_json(report_path, report)
                receipts_path = job / 'exports/receipts.json'
                receipts = json.loads(receipts_path.read_text(encoding='utf-8'))
                receipts[base_name] = {'kind': 'clean_base', 'sha256': native_base_sha}
                receipts[native.relative_to(job).as_posix()] = {'base_output': base_name, 'sha256': original.sha256}
                atomic_json(receipts_path, receipts)
                a, b, _ = original.notes
                native_edits = [{'note_id': a, 'pitch': 60, 'split': {'onset': 240}},
                                {'note_id': b, 'deleted': True}, insert()]
                destination = native.with_stem(f'edited-{format}')
                workflow.export_current_project(
                    native, original.sha256, {**options, 'note_edits': native_edits, 'reference_breathiness': False},
                    destination, {}, job=job)
                snapshot = workflow.read_source(destination)
                self.assertEqual(file_hash(native_base), native_base_sha)
                self.assertEqual(file_hash(native), original.sha256)
                self.assertEqual(view(ProjectNotes.load(destination)),
                                 [(0, 240, 60, 'a'), (240, 240, 60, '-'), (960, 480, 60, 'a'), (1440, 480, 64, 'a')])
                if format == 'ustx':
                    curves = snapshot.data['voice_parts'][0]['curves']
                    pitd = next(curve for curve in curves if curve['abbr'] == 'pitd')
                    self.assertIn(25, pitd['ys'])
                    self.assertNotIn(-1200, pitd['ys'])
                elif format == 'acep':
                    curves = snapshot.data['project']['tracks'][0]['patterns'][0]['parameters']['pitchDelta']
                    self.assertTrue(any(.25 in curve['values'] for curve in curves))
                    self.assertFalse(any(curve['offset'] < 960 and curve['offset'] + len(curve['values']) > 480
                                         for curve in curves))
                else:
                    sequence = (workflow.score_layout(snapshot.data, snapshot.format)[1].sequence
                                if format.startswith('vsqx') else snapshot.data)
                    controllers = sequence['tracks'][0]['parts'][0]['controllers']
                    pit = next(curve for curve in controllers if curve['name'] == 'pitchBend')
                    self.assertIn(1024, [event['value'] for event in pit['events']])


if __name__ == '__main__':
    unittest.main(verbosity=2)
