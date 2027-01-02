"""Real SVP note identities, independent tracks, legacy migration and candidate safety."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / 'src'))

from vwa.formats.project_io import context_for_snapshot, read_source
from vwa.app.common import native_path
from vwa.tuning.style_presets import region_settings
from vwa.tuning.tuning_engine import digest, settings
from vwa.tuning.tuning_timeline import ProjectNotes, TuningState, freeze_plan, normalize_timeline_draft
from vwa.tuning import tuning_workflow

Q = 705600000
STYLE = {'preset': 'gentle', 'strength': .7, 'pitch': False}


def score():
    def track(name, offset, pitches):
        notes = [
            {'onset': i * Q, 'duration': Q, 'pitch': pitch, 'lyrics': lyric}
            for i, (pitch, lyric) in enumerate(zip(pitches, ('你', '好', '你', '好')))
        ]
        return {'name': name, 'mainRef': {'isInstrumental': False, 'blickOffset': offset},
                'mainGroup': {'notes': notes, 'parameters': {'loudness': {'mode': 'linear', 'points': [0, 0., 4 * Q, 0.]},
                              'pitchDelta': {'mode': 'linear', 'points': [0, 1., 4 * Q, 1.]}}}}

    return {'time': {'tempo': [{'position': 0, 'bpm': 120}, {'position': 2 * Q, 'bpm': 90}]},
            'tracks': [track('主唱', 0, [60, 62, 64, 65]), track('和声', Q // 4, [67, 69, 70, 72]),
                       track('保留轨', Q // 2, [48, 49, 50, 51])]}


class TimelineTest(unittest.TestCase):
    def setUp(self):
        (APP / 'work').mkdir(exist_ok=True)
        work = tempfile.TemporaryDirectory(dir=native_path(APP / 'work'), prefix='tuning-timeline-', ignore_cleanup_errors=True)
        self.addCleanup(work.cleanup)
        self.root = APP / 'work' / Path(work.name).name
        self.raw = score()
        self.source = self.root / '歌词与三轨.svp'
        self.source.write_text(json.dumps(self.raw, ensure_ascii=False), encoding='utf-8')
        self.project = ProjectNotes.load(self.source)
        self.lead, self.backing, self.third = self.project.editable

    def test_policy_mapping(self):
        from vwa.tuning.edit_policy import EditPolicy
        # Wave T2 (A9): allow_curve_edits defaults to True (legacy_protection=False),
        # while explicit allow_curve_edits=False remains supported.
        self.assertFalse(self.project.score_editor.policy.legacy_protection)
        self.assertTrue(ProjectNotes.load(self.source, allow_curve_edits=False).score_editor.policy.legacy_protection)
        policy = EditPolicy(curve_follow='fixed')
        self.assertEqual(ProjectNotes.load(self.source, policy=policy).score_editor.policy, policy)

    def test_phrase_identity_tempo_offset_and_overlap(self):
        match = self.project.matches('你 好')
        self.assertEqual(len(match), 6)
        self.assertEqual({row['trackId'] for row in match}, set(self.project.editable))
        context = context_for_snapshot(read_source(self.source))
        self.assertEqual(set(self.project.notes), {row['note_id'] for row in context['notes']})
        self.assertEqual(match[0]['start'], 0)
        self.assertEqual(next(row for row in match if row['trackId'] == self.backing)['start'], .125)
        self.assertAlmostEqual(next(row for row in match if row['trackId'] == self.lead and row['start'] > 0)['end'], 7 / 3)

        a = self.project.region(self.lead, .20, .45, STYLE)
        b = self.project.region(self.backing, .20, .45, {'preset': 'sad', 'strength': .8, 'pitch': False})
        c = self.project.region(self.lead, .5, .7, STYLE)
        self.assertEqual(a['recipe']['end'], c['recipe']['start'])
        self.assertEqual(b['recipe']['start'], .125)
        regions = [a, b, c]
        options = settings({'track_indices': [0, 1], 'style_regions': self.project.verify_regions(regions),
                            'expression_density': 'original'})
        fingerprint, frozen = freeze_plan(self.project, regions, options, None)
        self.assertEqual(digest(json.loads(frozen)), fingerprint)
        with self.assertRaisesRegex(ValueError, '同一演唱轨'):
            self.project.verify_regions([a, self.project.region(self.lead, .4, .6, STYLE)])
        forged = copy.deepcopy(regions)
        forged[0]['start_note_id'] = b['start_note_id']
        with self.assertRaisesRegex(ValueError, '轨道身份'):
            freeze_plan(self.project, forged, options, None)

        session = tuning_workflow.create_session(self.source, self.root / 'session')
        original = self.source.read_bytes()
        result = tuning_workflow.run_session(session, options)
        self.assertTrue(result['receipt_verified'])
        reread = tuning_workflow.verified_result(session)
        self.assertEqual(reread['output_sha256'], result['output_sha256'])
        output = json.loads(Path(result['output']).read_bytes())
        self.assertEqual(output['tracks'][2], self.raw['tracks'][2])
        for actual, expected in zip(output['tracks'], self.raw['tracks']):
            self.assertEqual(actual['mainGroup']['notes'], expected['mainGroup']['notes'])
            self.assertEqual(actual['mainGroup']['parameters']['pitchDelta'], expected['mainGroup']['parameters']['pitchDelta'])
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual([row['track_indices'] for row in result['report']['style']['regions']], [[0], [0], [1]])
        self.assertTrue(tuning_workflow.run_session(session, options)['cached'])
        self.source.write_bytes(original + b' ')
        with self.assertRaisesRegex(ValueError, '原始工程'):
            tuning_workflow.verified_result(session)
        with self.assertRaisesRegex(ValueError, '交接'):
            ProjectNotes.load(self.source, expected_sha256=self.project.sha256)

    def test_existing_note_edit_and_style_share_a_revision_without_rebuilding_tracks(self):
        first_group = self.raw['tracks'][0]['mainGroup']
        first_group['parameters'] = {}
        first_group['notes'][0]['attributes'] = {'tF0VbrStart': .4, 'future_field': {'retain': [1, 2]}}
        self.source.write_text(json.dumps(self.raw, ensure_ascii=False), encoding='utf-8')
        original = self.source.read_bytes()
        project = ProjectNotes.load(self.source)
        first, second, *_ = project.visible([project.editable[0]], 0., 99.)
        anchor = project.region(first['trackId'], .05, .30, STYLE)
        change = {'note_id': first['id'], 'lyric': '春', 'pitch': 61, 'onset': Q // 4, 'duration': Q // 2}
        projected = project.with_note_edits([change])
        shifted, = projected.rebase_regions(project, [anchor])
        self.assertEqual((shifted['id'], shifted['start_note_id'], shifted['recipe']['start'], shifted['recipe']['end']),
                         (anchor['id'], first['id'], .125, .375))
        self.assertEqual(projected.matches('春好')[0]['endId'], second['id'])
        self.assertEqual(projected.next_note(first['id'])['id'], second['id'])
        # Wave T2 (A9 + A12): default allow_curve_edits=True auto-trims overlaps and rebases regions smoothly,
        # while explicit allow_curve_edits=False retains legacy overlap rejection.
        legacy_project = ProjectNotes.load(self.source, allow_curve_edits=False)
        with self.assertRaisesRegex(ValueError, '重叠'):
            legacy_project.with_note_edits([dict(change, onset=3 * Q // 4)])
        trimmed_proj = project.with_note_edits([dict(change, onset=3 * Q // 4)])
        self.assertGreaterEqual(trimmed_proj.notes[second['id']]['start'], trimmed_proj.notes[first['id']]['end'])
        rebased = project.with_note_edits([dict(change, onset=4 * Q)]).rebase_regions(
            project, [project.region(first['trackId'], 0., 1., STYLE)])
        self.assertEqual(len(rebased), 1)
        self.assertGreaterEqual(rebased[0]['recipe']['end'], 2.0)
        with self.assertRaisesRegex(ValueError, '音符修改与'):
            freeze_plan(project, [], {'note_edits': [change]}, None)

        session = tuning_workflow.create_session(self.source, self.root / 'session')
        opts = {'track_indices': [0, 1], 'note_edits': [change], 'performance_style': 'bold'}
        bare = tuning_workflow.run_session(session, opts)
        self.assertEqual(bare['report']['curve_changes'], [])
        self.assertEqual(bare['report']['track_indices'], [0])
        self.assertFalse(bare['report']['notes_and_timing_unchanged'])
        self.assertEqual(set(bare['report']['note_changes'][0]['fields']), {'lyric', 'pitch', 'onset', 'duration'})
        expected = copy.deepcopy(self.raw)
        expected['tracks'][0]['mainGroup']['notes'][0].update(lyrics='春', pitch=61, onset=Q // 4, duration=Q // 2)
        self.assertEqual(tuning_workflow.read_project(bare['output']), expected)

        stored = normalize_timeline_draft(project.sha256, {'schema_version': 2, 'input_sha256': project.sha256,
                                           'regions': [shifted], 'options': opts})
        self.assertEqual(project.with_note_edits(stored['options']['note_edits']).verify_regions(stored['regions']),
                         [shifted['recipe']])
        opts['style_regions'] = [shifted['recipe']]
        _, plan = freeze_plan(projected, [shifted], opts, None)
        styled = tuning_workflow.run_session(session, json.loads(plan)['options'])
        self.assertEqual(styled['report']['style']['regions'][0]['track_indices'], [0])
        edited = tuning_workflow.read_project(styled['output'])
        self.assertEqual(edited['tracks'][0]['mainGroup']['notes'], expected['tracks'][0]['mainGroup']['notes'])
        self.assertEqual(edited['tracks'][1:], self.raw['tracks'][1:])
        self.assertNotEqual(bare['signature'], styled['signature'])
        self.assertEqual(self.source.read_bytes(), original)

    def test_later_region_paints_after_snapping_and_keeps_track_fragments(self):
        old = self.project.region(self.lead, 0., self.project.maximum, STYLE)
        other = self.project.region(self.backing, .2, .9,
                                    {'preset': 'sad', 'strength': .8, 'pitch': False})
        incoming = self.project.region(self.lead, 1., 1.5,
                                       {'preset': 'bold', 'strength': .31, 'pitch': False})
        before = copy.deepcopy([old, other])

        rows = self.project.overlay_regions([old, other], [incoming])

        self.assertEqual([old, other], before)
        self.assertEqual(self.project.overlay_regions([old, other], [incoming]), rows)
        lead = [row for row in rows if row['track_id'] == self.lead]
        self.assertEqual(len(lead), 3)
        self.assertAlmostEqual(lead[0]['recipe']['start'], 0.)
        self.assertAlmostEqual(lead[0]['recipe']['end'], 1.)
        self.assertAlmostEqual(lead[1]['recipe']['start'], 1.)
        self.assertAlmostEqual(lead[1]['recipe']['end'], 5 / 3)
        self.assertAlmostEqual(lead[2]['recipe']['start'], 5 / 3)
        self.assertAlmostEqual(lead[2]['recipe']['end'], 7 / 3)
        self.assertEqual([row['recipe']['preset'] for row in lead], ['gentle', 'bold', 'gentle'])
        self.assertEqual([row['recipe']['strength'] for row in lead], [.7, .31, .7])
        self.assertEqual(lead[1]['id'], incoming['id'])
        self.assertEqual(len({row['id'] for row in rows}), len(rows))
        self.assertTrue(all(len(row['id']) == 32 for row in rows))
        self.assertEqual(self.project.verify_regions(rows),
                         region_settings([row['recipe'] for row in rows]))
        self.assertIn(other, rows)
        self.assertEqual([row for row in rows if row['track_id'] == self.backing], [other])

        with self.assertRaisesRegex(ValueError, '同一演唱轨'):
            region_settings([old['recipe'], incoming['recipe']])

    def test_replacement_identity_wins_and_draft_matches_frozen_plan(self):
        first = self.project.region(self.lead, 0., .9, STYLE)
        second = self.project.region(self.lead, 1.01, 2.2,
                                     {'preset': 'sad', 'strength': .8, 'pitch': False})
        moved = self.project.region(self.lead, 1., 1.5, STYLE, identity=first['id'])
        rows = self.project.overlay_regions([second], [moved])
        self.assertEqual(rows[0]['id'], first['id'])
        self.assertEqual(rows[0]['recipe']['preset'], 'gentle')
        self.assertEqual(rows[1]['recipe']['preset'], 'sad')
        self.assertAlmostEqual(rows[1]['recipe']['start'], 5 / 3)

        updated = self.project.region(
            self.lead, 1., 1.5,
            {'preset': 'sad', 'strength': .35, 'pitch': False,
             'technique': 'chinese_opera', 'technique_strength': .4, 'technique_pitch': False},
            identity=first['id'])
        rows = self.project.overlay_regions([rows[1]], [updated])
        self.assertEqual(rows[0]['id'], first['id'])
        self.assertEqual(rows[0]['recipe']['preset'], 'sad')
        self.assertEqual(rows[0]['recipe']['strength'], .35)
        self.assertEqual(rows[0]['recipe']['technique'], 'chinese_opera')
        self.assertEqual(rows[1]['recipe']['preset'], 'sad')
        self.assertEqual(rows[1]['recipe']['strength'], .8)

        draft = normalize_timeline_draft(self.project.sha256, {
            'schema_version': 2, 'input_sha256': self.project.sha256, 'regions': rows,
            'options': settings({}), 'confirmed': False,
        })
        self.assertEqual(draft['regions'], rows)
        options = settings({'track_indices': [0], 'expression_density': 'original',
                            'style_regions': self.project.verify_regions(rows)})
        fingerprint, frozen = freeze_plan(self.project, rows, options, None)
        payload = json.loads(frozen)
        self.assertEqual(payload['regions'], rows)
        self.assertEqual(payload['options']['style_regions'], options['style_regions'])
        self.assertEqual(digest(payload), fingerprint)

    def test_gap_fragments_keep_only_styled_notes_outside_new_range(self):
        raw = {'time': {'tempo': [{'position': 0, 'bpm': 120}]}, 'tracks': [{
            'name': 'Lead', 'mainRef': {'isInstrumental': False, 'blickOffset': 0},
            'mainGroup': {'notes': [
                {'onset': 0, 'duration': Q // 2, 'pitch': 60, 'lyrics': '你'},
                {'onset': 2 * Q, 'duration': Q // 2, 'pitch': 62, 'lyrics': '好'},
                {'onset': 4 * Q, 'duration': Q // 2, 'pitch': 64, 'lyrics': '呀'},
            ], 'parameters': {}},
        }]}
        source = self.root / 'gapped-fragments.svp'
        source.write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')
        project = ProjectNotes.load(source)
        track = project.editable[0]
        old = project.region(track, 0., 2.5, STYLE)
        incoming = project.region(track, 1., 1.2,
                                  {'preset': 'sad', 'strength': .8, 'pitch': False})
        rows = project.overlay_regions([old], [incoming])
        self.assertEqual([(row['recipe']['preset'], row['recipe']['start'], row['recipe']['end'])
                          for row in rows],
                         [('gentle', 0., .25), ('sad', 1., 1.25), ('gentle', 2., 2.25)])
        self.assertEqual(len({row['id'] for row in rows}), 3)
        project.verify_regions(rows)

    def test_unrepresentable_old_fragment_rejects_without_mutating_rows(self):
        raw = {'time': {'tempo': [{'position': 0, 'bpm': 120}]}, 'tracks': [{
            'name': 'Lead', 'mainRef': {'isInstrumental': False, 'blickOffset': 0},
            'mainGroup': {'notes': [
                {'onset': 0, 'duration': 28_224_000, 'pitch': 60, 'lyrics': '短'},
                {'onset': Q, 'duration': Q // 2, 'pitch': 62, 'lyrics': '你'},
                {'onset': 2 * Q, 'duration': Q // 2, 'pitch': 64, 'lyrics': '好'},
            ], 'parameters': {}},
        }]}
        source = self.root / 'short-fragment.svp'
        source.write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')
        project = ProjectNotes.load(source)
        track = project.editable[0]
        old = project.region(track, 0., .9, STYLE)
        incoming = project.region(track, .5, .9,
                                  {'preset': 'sad', 'strength': .8, 'pitch': False})
        before = copy.deepcopy([old])
        with self.assertRaises(ValueError):
            project.overlay_regions([old], [incoming])
        self.assertEqual([old], before)

    def test_independent_legacy_edits_upgrade_to_recovery_without_changing_original(self):
        root = self.root / 'state'
        store = TuningState(root)
        identity = self.project.sha256
        legacy = {'input_sha256': identity, 'mode': 'regions', 'track_indices': [0, 1],
                  'style_regions': [{**STYLE, 'start': 0., 'end': .49}]}
        old = root / 'cache/style-region-drafts' / (identity + '.json')
        old.parent.mkdir(parents=True)
        old.write_text(json.dumps(legacy), encoding='utf-8')
        rows = self.project.expand_legacy(store.legacy(identity)['data'], [self.third])
        self.assertEqual({row['track_id'] for row in rows}, {self.lead, self.backing})
        doc = {'schema_version': 2, 'input_sha256': identity, 'regions': rows, 'options': settings({})}
        store.write(self.project, doc)
        self.assertEqual(store.read(self.project)['data']['regions'], rows)
        self.assertFalse((root / 'jobs').exists())
        self.assertTrue(Path(store.read(self.project)['path']).is_relative_to(root / 'cache/recovery/tuning'))
        self.assertEqual(json.loads(old.read_bytes()), legacy)
        with self.assertRaisesRegex(ValueError, '旧的全轨'):
            region_settings([legacy['style_regions'][0], rows[0]['recipe']])

    def test_dense_visible_window_limits_note_projection(self):
        large = self.raw
        base = large['tracks'][0]['mainGroup']['notes'][0]
        large['tracks'][0]['mainGroup']['notes'] = [
            {**base, 'onset': index * Q // 8, 'duration': Q // 8} for index in range(20000)
        ]
        self.source.write_text(json.dumps(large, ensure_ascii=False), encoding='utf-8')
        loaded = ProjectNotes.load(self.source)
        visible = loaded.visible([loaded.editable[0]], 300., 301.)
        self.assertLess(len(visible), 20)
        self.assertTrue(all(row['start'] < 301 and row['end'] > 300 for row in visible))
        self.assertEqual(len(loaded.visible(loaded.editable, 0., 1800.)), 4000)


if __name__ == '__main__':
    unittest.main(verbosity=2)
