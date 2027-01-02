"""Native USTX timing, curve preservation and candidate contracts."""

from bisect import bisect_left
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(APP), str(APP / 'src')]

from vwa.tuning.tuning_timeline import ProjectNotes, freeze_plan
from vwa.tuning.tuning_workflow import create_session, export_verified_copy, read_session, run_session, verified_result
from vwa.formats.ustx_tuning import Layout, encode, process_project, read


from tests.factories import ustx_project as project
from tests.factories import write_ustx_source as write_source


def sample(curve, x):
    xs, ys = curve['xs'], curve['ys']
    index = bisect_left(xs, x)
    if index < len(xs) and xs[index] == x:
        return ys[index]
    if not 0 < index < len(xs):
        return 0
    left, right = index - 1, index
    return round(ys[left] + (ys[right] - ys[left]) * (x - xs[left]) / (xs[right] - xs[left]))


class UstxTuningTest(unittest.TestCase):
    def test_reference_curves_preserve_native_score_and_register_descriptors(self):
        from vwa.tuning.tuning_workflow import apply_project

        score = project()
        descriptor = {'abbr': 'tenc', 'name': 'Existing tension', 'type': 'Curve',
                      'min': -100, 'max': 100, 'default_value': 0, 'isFlag': False}
        score['expressions'] = {'tenc': descriptor}
        before = deepcopy(score)
        with tempfile.TemporaryDirectory(dir=APP, ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            audio = root / 'voice.wav'
            audio.write_bytes(b'Analysis is mocked in this fixture')
            folder = root / 'midi/lead'
            folder.mkdir(parents=True)
            report_path = folder / 'report.json'
            report_path.write_text(json.dumps({'aligned_phonemes': [
                {'start': .625, 'end': .745, 'phone': 's', 'kind': 'unvoiced_consonant'},
                {'start': .745, 'end': 1.1, 'phone': 'a', 'kind': 'vowel'},
            ]}), encoding='utf-8')
            options = {'track_indices': [0], 'expression_mode': 'reference',
                       'reference_dynamics': True, 'reference_tension': True,
                       'reference_breathiness': True, 'reference_voicing': True,
                       'reference_sources': [{'track_index': 0, 'path': str(audio), 'voice': 'lead',
                                              'phoneme_report': str(report_path)}]}
            curves = {name: {'status': 'applied', 'points': [[.625, 1. if name == 'voicing' else 0.],
                                                          [.835, value], [1.125, 1. if name == 'voicing' else 0.]]}
                      for name, value in (('tension', .23), ('breathiness', -.21), ('voicing', .82))}
            dynamics = {'status': 'applied', 'points': [[.625, 0.], [.835, 4.], [1.125, 0.]]}
            with patch('vwa.tuning.vocal_timbre.analyze', return_value={'parameters': curves}), patch(
                'vwa.tuning.vocal_expression.analyze', return_value=dynamics
            ) as analyzed:
                off, receipt = apply_project(score, options, 'ustx', cancel=lambda: None, progress=lambda _: None)
                enabled = dict(options, reference_phoneme_timing=True)
                out, _ = apply_project(score, enabled, 'ustx', cancel=lambda: None, progress=lambda _: None)
                self.assertEqual(len(analyzed.call_args.kwargs['phonemes']), 2)
            self.assertEqual({row['parameter'] for row in receipt['curve_changes']}, {'dyn', 'tenc', 'brec', 'voic', 'ene'})
            self.assertNotIn('velc', off['expressions'])
            self.assertEqual(off['voice_parts'][0]['curves'][2], before['voice_parts'][0]['curves'][2])
            self.assertEqual(score, before)
            self.assertEqual(out['tracks'], score['tracks'])
            self.assertEqual(out['voice_parts'][0]['notes'], score['voice_parts'][0]['notes'])
            self.assertEqual(out['voice_parts'][0]['curves'][0], score['voice_parts'][0]['curves'][0])
            self.assertEqual(out['expressions']['tenc'], descriptor)
            self.assertEqual(out['expressions']['velc']['default_value'], 100)
            self.assertEqual(out['expressions']['voic']['default_value'], 100)
            curves_by_name = {row['abbr']: row for row in out['voice_parts'][0]['curves']}
            self.assertEqual(min(curves_by_name['voic']['ys']), 82)
            self.assertLess(min(curves_by_name['velc']['ys']), 100)
            self.assertEqual(read(encode(out, b'')), out)

    def test_batch_preview_keeps_slurs_and_reports_overlaps_and_phone_overrides(self):
        score = project()
        lead = score['voice_parts'][0]
        lead['notes'] = [
            {'position': 0, 'duration': 240, 'tone': 60, 'lyric': '风'},
            {'position': 240, 'duration': 180, 'tone': 62, 'lyric': '来'},
            {'position': 420, 'duration': 180, 'tone': 64, 'lyric': '+'},
            {'position': 660, 'duration': 240, 'tone': 65, 'lyric': '了',
             'phoneme_overrides': [{'index': 0, 'phoneme': 'le', 'offset': 0}]},
        ]
        with tempfile.TemporaryDirectory(prefix='ustx-phrase-', dir=APP, ignore_cleanup_errors=True) as root:
            source = write_source(root, score)
            baseline = ProjectNotes.load(source)
            track = baseline.editable[0]
            a, _, slur, locked, *_ = baseline.visible([track], 0., 100.)
            # Wave T2 (A12): partial time span automatically includes all overlapping notes.
            sliced_rows, _ = baseline.lyric_batch(track, a['start'] + .01, locked['end'], '重、きゃー山', mode='zh')
            self.assertEqual(len(sliced_rows), 4)
            # Legacy allow_curve_edits=False preserves phoneme_overrides read-only check.
            legacy_base = ProjectNotes.load(source, allow_curve_edits=False)
            rows, extra = legacy_base.lyric_batch(track, a['start'], locked['end'], '重、きゃー山', mode='zh')
            self.assertFalse(extra)
            self.assertEqual([row['after'] for row in rows], ['重', 'きゃー', '+', '山'])
            self.assertFalse(any(row['overlap'] for row in rows))
            self.assertTrue({'chong', 'zhong'}.issubset(rows[0]['readings']))
            self.assertTrue(rows[2]['preserved'])
            self.assertTrue(rows[3]['blocked'])
            self.assertIn('手工发音', rows[3]['reason'])
            rows, _ = legacy_base.lyric_batch(track, a['start'], locked['end'], '重、きゃー了', mode='zh')
            self.assertFalse(rows[3]['blocked'])
            self.assertIn('手工发音', rows[3]['reason'])
            issues, truncated = legacy_base.editing_issues(track)
            self.assertFalse(truncated)
            self.assertIn(locked['id'], [row['id'] for row in issues])
            self.assertEqual(baseline.score_editor.rows[slur['id']]['lyric_raw'], '+')
            # Wave T2 (A10): USTX no longer locks whole tracks read-only on a single overlap; issues still locate it.
            lead['notes'][1]['position'] = 180
            twin = ProjectNotes.load(write_source(root, score), allow_curve_edits=False)
            track = next(key for key, row in twin.tracks.items() if row['index'] == 0)
            rows, truncated = twin.editing_issues(track)
            self.assertFalse(truncated)
            overlap = next(r for r in rows if r.get('otherLyric'))
            self.assertEqual((overlap['lyric'], overlap['otherLyric']), ('来', '风'))
            self.assertIn(track, twin.editable)

    def test_native_lyric_and_geometry_keep_parts_and_hand_authored_fields(self):
        score = project()
        note = score['voice_parts'][1]['notes'][0]
        note.pop('phoneme_overrides')
        note.pop('phoneme_expressions')
        with tempfile.TemporaryDirectory(prefix='ustx-edit-', dir=APP, ignore_cleanup_errors=True) as root:
            source = write_source(root, score)
            raw = source.read_bytes()
            # Wave T2 (A9): legacy allow_curve_edits=False preserves phoneme_overrides guards;
            # default allow_curve_edits=True allows editing.
            legacy = ProjectNotes.load(source, allow_curve_edits=False)
            lead = legacy.editable[0]
            protected, _, _ = legacy.visible([lead], 0., 100.)
            self.assertTrue(protected['lyricReason'] and protected['timingReason'])
            with self.assertRaisesRegex(ValueError, '手工发音'):
                legacy.with_note_edits([{'note_id': protected['id'], 'lyric': 'new'}])
            with self.assertRaisesRegex(ValueError, '手工时序'):
                legacy.with_note_edits([{'note_id': protected['id'], 'onset': 145}])
            baseline = ProjectNotes.load(source)
            _, _, target = baseline.visible([lead], 0., 100.)
            self.assertFalse(target['lyricReason'] or target['timingReason'] or target['pitchReason'])
            model = baseline.score_editor
            self.assertEqual(model.gesture(target['id'], {}, 'move', target['start'] + .25, 66, True),
                             {'onset': 120, 'pitch': 66})
            edit = {'note_id': target['id'], 'lyric': 'そら', 'pitch': 66, 'onset': 120, 'duration': 660}
            with self.assertRaisesRegex(ValueError, '超出'):
                baseline.with_note_edits([dict(edit, duration=900)])
            self.assertAlmostEqual(baseline.with_note_edits([edit]).notes[target['id']]['start'], target['start'] + .25)
            session = create_session(source, Path(root) / 'session')
            run_session(session, {'note_edits': [edit]})
            out = Path(root) / 'edited.ustx'
            export_verified_copy(verified_result(session), out)
            self.assertEqual(source.read_bytes(), raw)
            actual = read(out.read_bytes())
            expected = deepcopy(score)
            expected['voice_parts'][1]['notes'][0].update(lyric='そら', tone=66, position=120, duration=660)
            self.assertEqual(actual['voice_parts'], expected['voice_parts'])
            self.assertEqual(actual['tracks'], expected['tracks'])
            self.assertEqual(actual['tempos'], expected['tempos'])
            relocated = actual['wave_parts'][0]
            self.assertEqual((relocated['position'], relocated['skip_ms']), (36, 35.0))
            self.assertEqual(ProjectNotes.load(out).matches('そら')[0]['pitch'], 66)

    def test_native_session_only_changes_selected_curve_samples_and_wave_reference(self):
        original = project()
        with tempfile.TemporaryDirectory(prefix='ustx-session-', dir=APP, ignore_cleanup_errors=True) as root:
            source = write_source(root, original)
            self.assertEqual(read(source.read_bytes()), original)
            from vwa.formats.project_io import read_source

            source_bytes = source.read_bytes()
            score = read_source(source).score
            self.assertEqual(score.format_id, 'ustx')
            self.assertEqual((score.tracks[0].notes[0].start_sec, score.tracks[0].notes[0].lyric), (.625, 'no'))
            self.assertTrue(score.tracks[0].dynamics_points)
            self.assertEqual(encode(original, source_bytes), source_bytes)
            before = sha256(source_bytes).hexdigest()
            notes = ProjectNotes.load(source)
            lead, harmony = notes.editable
            self.assertEqual([row['noteCount'] for row in notes.tracks.values()], [3, 1])
            first, second, third = notes.visible([lead], 0, 100)
            self.assertEqual((first['start'], first['end'], first['pitch'], first['lyric']), (.625, 1.125, 60, 'no'))
            self.assertEqual(second['start'], 1.75)
            self.assertEqual(second['lyric'], '012')
            self.assertEqual(notes.matches('春')[0]['id'], third['id'])
            self.assertEqual({r['trackId'] for r in notes.matches('no')}, {lead, harmony})
            region = notes.region(lead, .7, 1.0, {'preset': 'bold', 'pitch': True})
            opts = {'track_indices': [0], 'style_regions': [region['recipe']]}
            _, plan = freeze_plan(notes, [region], opts, None)
            session = create_session(source, Path(root) / 'session')
            self.assertEqual(read_session(session)['input_file'], 'inputs/source.ustx')
            result = run_session(session, json.loads(plan)['options'])
            self.assertTrue(result['receipt_verified'])
            self.assertEqual(result['status'], 'partial')  # SVP-only style channels are reported, not invented.
            self.assertTrue(result['report']['pitch_changed'])
            self.assertEqual([(r['track_index'], r['group_placement'], r['parameter'])
                              for r in result['report']['curve_changes']], [(0, 'part:0', 'dyn'), (0, 'part:0', 'pitd')])
            self.assertEqual(verified_result(session)['output_sha256'], result['output_sha256'])
            with self.assertRaisesRegex(ValueError, '格式相同'):
                export_verified_copy(result, Path(root) / 'wrong.svp')
            saved = Path(export_verified_copy(result, Path(root) / 'candidate.ustx'))
            self.assertTrue(ProjectNotes.load(saved).project['candidate_origin']['verified'])
            self.assertEqual(sha256(saved.read_bytes()).hexdigest(), result['output_sha256'])
            self.assertEqual(sha256(source.read_bytes()).hexdigest(), before)
            actual = read(saved.read_bytes())
            self.assertTrue(saved.read_bytes().startswith(b'\xef\xbb\xbf'))
            self.assertEqual(actual['wave_parts'][0]['relative_path'], str(Path(root) / 'media/backing.wav'))
            actual['wave_parts'][0]['relative_path'] = 'media/backing.wav'
            for i in (0, 1):
                old = original['voice_parts'][0]['curves'][i]
                new = actual['voice_parts'][0]['curves'][i]
                self.assertTrue(any(sample(old, x) != sample(new, x) for x in range(120, 601)))
                self.assertEqual([sample(old, x) for x in (*range(-30, 120), *range(601, 1420))],
                                 [sample(new, x) for x in (*range(-30, 120), *range(601, 1420))])
                new.update(xs=old['xs'], ys=old['ys'])
            self.assertEqual(actual, original)
            self.assertEqual(len(ProjectNotes.load(saved).notes), len(notes.notes))
            self.assertTrue(run_session(session, opts)['cached'])

    def test_legacy_constant_tempo_can_preview_without_claiming_write_support(self):
        data = project()
        data.update(ustx_version='0.5', bpm=164, beat_per_bar=4, beat_unit=4)
        data.pop('tempos')
        with tempfile.TemporaryDirectory(prefix='ustx-legacy-', dir=APP, ignore_cleanup_errors=True) as root:
            path = write_source(root, data)
            notes = ProjectNotes.load(path)
            self.assertEqual(notes.project['format_version'], '0.5')
            self.assertFalse(notes.editable)
            lead = next(iter(notes.tracks))
            self.assertIn('OpenUtau 另存', notes.tracks[lead]['reason'])
            self.assertGreater(notes.tracks[lead]['noteCount'], 0)
        self.assertEqual(Layout(data).score['time']['tempo'], [{'position': 0, 'bpm': 164}])
        with self.assertRaisesRegex(ValueError, 'OpenUtau 另存'):
            process_project(data, {'track_indices': [0], 'performance_style': 'bold'})

    def test_unsupported_versions_graph_overlap_and_custom_expression_are_preserved(self):
        # Wave T2 (A10): USTX 0.11+, expression_graphs, and single overlaps no longer cascade whole-track read-only.
        base = project()
        opts = {'track_indices': [0], 'performance_style': 'bold', 'style_pitch': False}
        for edit in (
            lambda d: d.update(ustx_version='0.11'),
            lambda d: d.update(expression_graphs=[{'id': 'test', 'nodes': []}]),
            lambda d: d['voice_parts'][1].update(position=540),
        ):
            data = deepcopy(base)
            edit(data)
            self.assertTrue(Layout(data).tracks[0].writable)
            after_ok, _ = process_project(data, opts)
            if 'expression_graphs' in data:
                self.assertEqual(after_ok['expression_graphs'], data['expression_graphs'])
        # Legacy 0.5 remains read-only.
        v05 = deepcopy(base)
        v05['ustx_version'] = '0.5'
        self.assertFalse(Layout(v05).tracks[0].writable)
        base['expressions'] = {'dyn': {'abbr': 'dyn', 'type': 'Numerical'}}
        after, receipt = process_project(base, opts)
        self.assertEqual(after, base)
        self.assertEqual(receipt['curve_changes'], [])
        self.assertIn('ustx_custom_expression_preserved', json.dumps(receipt))
        with self.assertRaisesRegex(ValueError, '保留原表现'):
            process_project(base, {'track_indices': [0], 'expression_mode': 'reference', 'reference_dynamics': True})
        for raw in (b'ustx_version: 0.10\ntracks: []\ntracks: []',
                    b'ustx_version: 0.10\ntracks: &x [*x]'):
            with self.assertRaises(ValueError):
                read(raw)


if __name__ == '__main__':
    unittest.main()
