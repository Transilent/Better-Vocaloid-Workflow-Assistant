"""Tuning note structure regression tests."""
from __future__ import annotations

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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from vwa.analysis.pitch_accuracy import save_pitch
from vwa.app.common import atomic_json, file_hash
from vwa.tuning import tuning_workflow as workflow, vocal_timbre
from vwa.tuning.tuning_score_edits import normalize_edits, plan_merge_notes
from vwa.tuning.tuning_timeline import ProjectNotes, draft_projection, normalize_timeline_draft


FORMATS = ('svp', 'ustx', 'acep', 'vpr', 'vsqx3', 'vsqx4')
INSERT_ID = 'ins_0123456789ab'


from tests.factories import NOTES
from tests.factories import BLICK
from tests.factories import structural_note_fixture as fixture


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
        # Wave T2 (A9): explicit allow_curve_edits=False preserves legacy guards, while default
        # allow_curve_edits=True unlocks curve-bearing notes and deleting the last singing note.
        for format in FORMATS:
            with self.subTest(format=format):
                protected = ProjectNotes.load(self.source(format, 'protected', protected=True), allow_curve_edits=False)
                a, b, _ = protected.notes
                scale = BLICK if format == 'svp' else 1
                for edit in ({'note_id': a, 'deleted': True}, {'note_id': a, 'split': {'onset': 240 * scale}}):
                    with self.assertRaisesRegex(ValueError, '[\u4e00-\u9fff]'):
                        protected.with_note_edits([edit])
                with self.assertRaisesRegex(ValueError, '[\u4e00-\u9fff]'):
                    plan_merge_notes(protected.score_editor, a, b)
                project = ProjectNotes.load(self.source(format), allow_curve_edits=False)
                with self.assertRaisesRegex(ValueError, '重叠'):
                    project.with_note_edits([insert(at=260, scale=scale)])
                with self.assertRaisesRegex(ValueError, '25 毫秒'):
                    project.with_note_edits([{'note_id': next(iter(project.notes)), 'split': {'onset': 4 * scale}}])
                only = ProjectNotes.load(self.source(format, 'one', notes=NOTES[:1]), allow_curve_edits=False)
                with self.assertRaisesRegex(ValueError, '至少一个'):
                    only.with_note_edits([{'note_id': next(iter(only.notes)), 'deleted': True}])
                # Wave T2 (A9): default allow_curve_edits=True permits deleting the last singing note.
                only_unlocked = ProjectNotes.load(self.source(format, 'one-unlocked', notes=NOTES[:1]))
                emptied = only_unlocked.with_note_edits([{'note_id': next(iter(only_unlocked.notes)), 'deleted': True}])
                self.assertEqual(len(emptied.notes), 0)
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


from tools.research.note_benchmark import notes,match,evaluate,read_midi
import mido

def n(a,b,p=60):return {'onset':a,'offset':b,'pitch':p}

# Greedy nearest matching can lose a valid match. Cardinality takes priority.


class NoteBenchmarkTests(unittest.TestCase):
    def test_matching_cardinality_tolerances_and_midi_tempo(self):
        reference=[n(0,.4),n(.06,.5)];predicted=[n(.03,.4),n(-.03,.3)]
        assert len(match(reference,predicted))==2
        r=evaluate([n(0,1)],[n(0,1),n(0,1)])
        assert r['onset_50ms']['recall']==1 and r['onset_50ms']['precision']==.5
        assert r['onset_50ms']['true_positive']==1
        r=evaluate([n(0,1)],[n(.075,1.1)])
        assert r['onset_50ms']['f1']==0 and r['onset_100ms']['f1']==1
        assert r['onset_offset_100ms']['f1']==1
        r=evaluate([n(0,1)],[n(0,.7)])
        assert r['onset_50ms']['f1']==1 and r['onset_offset_50ms']['f1']==0
        r=evaluate([n(0,1)],[n(0,1,61)])
        assert r['onset_50ms']['f1']==0 and len(r['onset_matched_wrong_pitch'])==1
        assert not evaluate([],[])['missing']
        for bad in (n(0,0),n(1,0),n(0,1,float('nan')),n(0,1,128)):
            try:notes([bad]);raise AssertionError('Invalid note accepted')
            except ValueError:pass

        with tempfile.TemporaryDirectory(dir=ROOT/'work',prefix='note-benchmark-', ignore_cleanup_errors=True) as directory:
            path=Path(directory)/'tempo.mid';m=mido.MidiFile(ticks_per_beat=480)
            m.tracks.append(mido.MidiTrack([
                mido.MetaMessage('set_tempo',tempo=500000,time=0),
                mido.MetaMessage('set_tempo',tempo=1000000,time=480)]))
            m.tracks.append(mido.MidiTrack([
                mido.Message('note_on',note=60,velocity=80,time=0),
                mido.Message('note_off',note=60,time=960)]));m.save(path)
            r=read_midi(path);assert len(r)==1 and abs(r[0]['offset']-1.5)<1e-9
            m.tracks[1].pop();m.save(path)
            try:read_midi(path);raise AssertionError('Unclosed note accepted')
            except ValueError:pass
        print('PASS: maximum-cardinality matches, duplicates, pitch/timing errors and tempo-aware MIDI')


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from vwa.formats.edit_bindings import extract_editable_score
from vwa.tuning.edit_plan import EditOperation, EditPlan
from vwa.tuning.score_edit_engine import ScoreEditEngine


def op(action, **payload):
    return EditOperation(action, payload)


class Follow(unittest.TestCase):
    def setUp(self):
        self.group = dict(
            notes=[dict(onset=i, duration=10, pitch=60, lyrics="la") for i in (12, 33)],
            pitchControls=[
                dict(type="curve", id=str(x), pitch=60, pos=x, points=[0, 0, 3, 0.1], opaque="keep") for x in (13, 34)
            ],
            parameters=dict(
                pitchDelta=dict(mode="linear", points=[0, 1, 13, 9, 34, 5, 80, 2]),
                loudness=dict(points=[15, 5]),
                systemPitchDelta=dict(points=[40, 8]),
            ),
        )
        self.data = dict(version=200, tracks=[dict(mainGroup=self.group)])
        self.ids = list(extract_editable_score(self.data, "svp").notes)

    def apply(self, *ops):
        r = ScoreEditEngine.apply(self.data, "svp", EditPlan(ops))
        self.assertTrue(r.ok, r.preview.conflicts)
        group = r.output_data["tracks"][0]["mainGroup"]
        for k in ("loudness", "systemPitchDelta"):
            self.assertEqual(group["parameters"][k], self.group["parameters"][k])
        self.assertEqual(group["parameters"]["pitchDelta"]["points"][-2:], [80, 2])
        return group

    def test_multiple_placements(self):
        from copy import deepcopy

        sibling = deepcopy(self.group)
        self.data["tracks"].append(dict(mainGroup=sibling))
        ids = list(extract_editable_score(self.data, "svp").notes)
        result = ScoreEditEngine.apply(self.data, "svp", EditPlan((op("transpose", note_ids=ids, semitones=3),)))
        self.assertTrue(result.ok, result.preview.conflicts)
        self.assertEqual(len(result.preview.affected_placements), 2)
        for t in result.output_data["tracks"]:
            self.assertEqual([n["pitch"] for n in t["mainGroup"]["notes"]], [63, 63])
            self.assertEqual(t["mainGroup"]["parameters"], self.group["parameters"])

    def test_follow(self):
        key = self.ids[0]
        group = self.apply(op("transpose", note_ids=self.ids, semitones=2))
        self.assertEqual(group["parameters"], self.group["parameters"])
        self.assertEqual(group["pitchControls"][0], dict(self.group["pitchControls"][0], pitch=62))
        for patch, expected in [(dict(onset=14), 15), (dict(duration=20), 14)]:
            self.assertEqual(self.apply(op("update", note_id=key, patch=patch))["pitchControls"][0]["pos"], expected)
        group = self.apply(op("quantize", note_ids=self.ids, grid=10, strength=1))
        self.assertEqual([c["pos"] for c in group["pitchControls"]], [11, 31])
        group = self.apply(op("duplicate", note_ids=[key], offset=40))
        self.assertEqual(group["pitchControls"][-1]["pos"], 53)
        self.assertNotEqual(group["pitchControls"][-1]["id"], "13")
        group = self.apply(op("delete", note_ids=[key]))
        self.assertEqual(group["pitchControls"], self.group["pitchControls"][1:])
        split = op("split", note_id=key, at=17, right_temp_id="right")
        for ops in [(split,), (split, op("merge", note_ids=[key, "$right"]))]:
            self.assertEqual(self.apply(*ops)["pitchControls"], self.group["pitchControls"])


from vwa.tuning.note_field_specs import read_canonical_note, apply_note_patch
from vwa.tuning.edit_policy import EditPolicy


class Fields(unittest.TestCase):
    def test_fields(self):
        note = {}
        apply_note_patch(
            note,
            "svp",
            "sv1",
            dict(fine_tune_cents=20, vibrato=dict(period_ms=200, start_ms=10), transition=dict(left_ms=20)),
        )
        self.assertEqual(note["attributes"], dict(fF0Vbr=5, tF0VbrStart=0.01, tF0Left=0.02))
        self.assertEqual(read_canonical_note({}, "svp", "sv1", note)["vibrato"]["frequency_hz"], 5)
        with self.assertRaises(ValueError):
            apply_note_patch(note, "svp", "sv1", dict(vibrato=dict(period_ms=100, frequency_hz=10)))
        self.assertEqual(
            apply_note_patch({}, "svp", "sv2", dict(transition=dict(left_ms=30)))[0]["status"], "unsupported"
        )
        u = {}
        apply_note_patch(u, "ustx", "ustx", dict(fine_tune_cents=3, vibrato=dict(frequency_hz=4)))
        self.assertEqual(u, dict(tuning=3, vibrato=dict(period=250)))
        for host in ("vpr", "vprx", "vsqx"):
            n = {"number": 60}
            rows = apply_note_patch(
                n,
                host,
                host,
                dict(expression=dict(velocity=73), fine_tune_cents=90),
                policy=EditPolicy(loss_policy="allow_approved_approximations"),
            )
            self.assertEqual(n, dict(velocity=73, number=61))
            self.assertIn("approximated", [r["status"] for r in rows])
        n = {}
        apply_note_patch(n, "acep", "acep", dict(pronunciation="la"))
        self.assertEqual(n, dict(pron="la"))

    def test_voicebank_and_phonemes(self):
        from vwa.formats.host_capabilities import inspect_project_capabilities

        data = dict(expressions={"clr": dict(options=["soft", "hard"])})
        caps = inspect_project_capabilities(data, "ustx")
        note = dict(lyric="la")
        apply_note_patch(
            note,
            "ustx",
            "ustx",
            dict(expression=dict(voice_color="soft", velocity=85), phonemes=[dict(symbol="l", start_ms=-10)]),
            capabilities=caps,
        )
        canonical = read_canonical_note(data, "ustx", "ustx", note)
        self.assertEqual(canonical["expression"]["voice_color"], "soft")
        self.assertEqual(canonical["phonemes"], [dict(symbol="l", start_ms=-10)])
        self.assertEqual(
            apply_note_patch(note, "ustx", "ustx", dict(expression=dict(voice_color="missing")), capabilities=caps)[0][
                "status"
            ],
            "unsupported",
        )
        phones = [dict(symbol="a", duration_ratio=1.3, strength=0.8)]
        for variant in ("sv1", "sv2"):
            note = {}
            apply_note_patch(note, "svp", variant, dict(phonemes=phones))
            self.assertEqual(read_canonical_note({}, "svp", variant, note)["phonemes"], phones)
            if variant == "sv1":
                self.assertEqual(note["attributes"]["dur"], [1.3])
            else:
                self.assertIsInstance(note["phonemes"], list)

    def test_takes(self):
        notes = [dict(onset=i * 20, duration=10, pitch=60, lyrics="a", takeId="a") for i in range(3)]
        data = dict(tracks=[dict(mainGroup=dict(notes=notes, takes=["a", "b"]))])
        ids = list(extract_editable_score(data, "svp").notes)
        for strategy, takes, expected in [("alternate", ["b", "a"], "bab"), ("explicit", ["a", "b", "b"], "abb")]:
            plan = EditPlan((op("assign_takes", note_ids=ids, take_ids=takes, strategy=strategy),))
            result = ScoreEditEngine.apply(data, "svp", plan)
            self.assertTrue(result.ok, result.preview.conflicts)
            self.assertEqual(
                "".join(n["takeId"] for n in result.output_data["tracks"][0]["mainGroup"]["notes"]), expected
            )
        del notes[0]["takeId"]
        self.assertEqual(ScoreEditEngine.preview(data, "svp", plan).capability_rows[0]["status"], "unsupported")


from vwa.tuning.note_field_specs import classify_lyric_token


class Syllables(unittest.TestCase):
    def setUp(self):
        self.data = dict(
            tracks=[
                dict(
                    mainGroup=dict(
                        notes=[
                            dict(onset=i * 10, duration=10, pitch=60, lyrics=s, phonemes="l a" if not i else "")
                            for i, s in enumerate(("la", "-", "+", "br"))
                        ]
                    )
                )
            ]
        )
        self.ids = list(extract_editable_score(self.data, "svp").notes)

    def apply(self, *ops):
        r = ScoreEditEngine.apply(self.data, "svp", EditPlan(ops))
        self.assertTrue(r.ok, r.preview.conflicts)
        return r.output_data["tracks"][0]["mainGroup"]["notes"]

    def test_lyrics(self):
        self.assertEqual([classify_lyric_token(x) for x in ("-", "+", "br")], ["melisma", "continuation", "breath"])
        self.assertEqual(classify_lyric_token("br", literal=True), "syllable")
        out = self.apply(op("fill_lyrics", note_ids=self.ids, tokens=["hi", "+", "-", "br"]))
        self.assertEqual([n["lyrics"] for n in out], ["hi", "+", "-", "br"])
        self.assertEqual(out[0]["phonemes"], "l a")
        for mode, expected in [
            ("reattach", ["la", "+", "br"]),
            ("preserve", ["-", "+", "br"]),
            ("delete_chain", ["br"]),
        ]:
            self.assertEqual(
                [n["lyrics"] for n in self.apply(op("delete", note_ids=self.ids[:1], syllable_policy=mode))], expected
            )
        self.assertEqual(self.apply(op("split", note_id=self.ids[0], at=1))[1]["lyrics"], "-")

    def test_manual(self):
        key = self.ids[0]
        move = op("update", note_id=key, patch=dict(onset=45, pitch=71))
        self.assertEqual(self.apply(move)[-1]["phonemes"], "l a")
        lock = op("set_lock", note_ids=[key], fields=["pitch"], locked=True)
        for ops, code in [
            ((lock, move), "EXPLICIT_LOCK"),
            ((op("update", note_id=key, patch=dict(lyric="a"), phoneme_policy="rebind"),), "PHONEME_REBIND_REQUIRED"),
        ]:
            self.assertEqual(ScoreEditEngine.preview(self.data, "svp", EditPlan(ops)).conflicts[0].code, code)


if __name__ == '__main__':
    unittest.main()
