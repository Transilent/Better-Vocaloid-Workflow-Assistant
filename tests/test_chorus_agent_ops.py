"""Unit tests for multi-lane bindings, score anomaly scan, region transpose, and chorus_agent_ops."""
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np
import soundfile as sf

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / 'src'))

from vwa.chorus.chorus_agent_ops import dispatch_op
from vwa.chorus.chorus_analysis import harmony_region_to_score, proposals, transpose_region_to_score
from vwa.chorus.chorus_project import ChorusProject, LaneBinding, Recording, Score, ScoreLane, ScoreNote
from vwa.chorus.chorus_score_match import inspect_score_anomalies


class ChorusAgentOpsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.sr = 44100
        # 4 seconds sine wave vocal proxy
        t = np.arange(self.sr * 4, dtype=np.float32) / self.sr
        pcm = (0.2 * np.sin(2.0 * np.pi * 220.0 * t)).astype(np.float32)
        self.wav = self.root / 'vocal.wav'
        sf.write(str(self.wav), pcm, self.sr, subtype='FLOAT')

    def _make_score(self):
        lane0 = ScoreLane('0', 'Lead', (
            ScoreNote(0.2, 0.9, 64, 'qing'),
            ScoreNote(1.0, 1.8, 67, '因'),
            ScoreNote(2.2, 3.0, 64, 'zou'),
        ))
        lane1 = ScoreLane('1', 'High', (
            ScoreNote(0.5, 1.5, 69, 'na'),
            ScoreNote(1.55, 1.95, 69, 'me'),
            ScoreNote(2.0, 2.8, 88, 'tian'),  # high outlier + huge jump
        ))
        return Score('score.svp', 'abc123', (lane0, lane1), offset=0.0)

    def test_lane_binding_roundtrip_and_split_override(self):
        rec = Recording.read(self.wav, 'vocal', identity='v1')
        project = ChorusProject.fresh('test').add((rec,))
        project = project.update_track('v1', score_lane='0', score_octave=-12)
        project = project.set_lane_binding('v1', 1.0, 2.0, '1', 0)
        self.assertEqual(project.score_binding_for('v1', 0.5), ('0', -12))
        self.assertEqual(project.score_binding_for('v1', 1.5), ('1', 0))
        self.assertEqual(project.score_binding_for('v1', 2.5), ('0', -12))
        # Overwrite sub-interval [1.2, 1.6]
        project = project.set_lane_binding('v1', 1.2, 1.6, '', None)
        self.assertEqual(len(project.lane_bindings_for('v1')), 2)
        self.assertEqual(project.score_binding_for('v1', 1.4), ('0', -12))
        # Document roundtrip
        doc = project.to_document()
        self.assertEqual(len(doc['lane_bindings']), 2)
        self.assertIsInstance(LaneBinding('v1', 0.0, 1.0, '0', -12), LaneBinding)

    def test_inspect_score_anomalies_detects_outlier_jump_mixed_script_and_overlap(self):
        report = inspect_score_anomalies(self._make_score())
        kinds = {row['kind'] for row in report['anomalies']}
        self.assertIn('range', kinds)
        self.assertIn('jump', kinds)
        self.assertEqual(len(report['mixed_script_lanes']), 1)
        self.assertEqual(report['mixed_script_lanes'][0]['laneId'], '0')
        self.assertTrue(len(report['overlap_spans']) >= 1)

    def test_transpose_region_only_touches_target_span(self):
        rec = Recording.read(self.wav, 'vocal', identity='v1')
        score = self._make_score()
        project = ChorusProject.fresh('tx').add((rec,))
        project = ChorusProject(**{**project.__dict__, 'score': score})
        project = project.update_track('v1', score_lane='0', score_octave=-12)
        # Simulated F0: 0.2-1.8s is -6 st flat (46, 49 vs 52, 55); 2.2-3.0s is exact (52).
        step = 0.01
        midi = np.full(400, np.nan, dtype=np.float32)
        midi[20:90] = 46.0
        midi[100:180] = 49.0
        midi[220:300] = 52.0
        updated, info = transpose_region_to_score(
            project, project.track('v1'), (midi, step), 0.1, 1.9,
            shift_hint=None, auto_detect_shift=True, pitch_strength=1.0, drift_strength=0.0,
        )
        self.assertEqual(info['shift_semitones'], 6.0)
        self.assertGreaterEqual(info['applied'], 2)
        # Outside region [2.2, 3.0] must stay completely unedited.
        for e in updated.edits_for('v1', 'pitch'):
            self.assertLessEqual(e.end, 1.9 + 1e-6)

    def test_all_lanes_proposals_with_taper_and_vibrato_params(self):
        rec = Recording.read(self.wav, 'vocal', identity='v1')
        score = Score('s.svp', 'xyz', (
            ScoreLane('0', 'L1', (ScoreNote(0.2, 0.9, 64, 'a'),)),
            ScoreLane('1', 'L2', (ScoreNote(1.2, 1.9, 69, 'b'),)),
        ))
        project = ChorusProject(**{**ChorusProject.fresh('ml').add((rec,)).__dict__, 'score': score})
        project = project.update_track('v1', score_octave=-12)
        step = 0.01
        midi = np.full(400, np.nan, dtype=np.float32)
        midi[20:90] = 51.6
        t_v = np.arange(70) * step
        midi[120:190] = 57.3 + 0.35 * np.sin(2.0 * np.pi * 5.5 * t_v)
        _, sugs = proposals(
            project, (project.track('v1'),), (0.0, 3.5), 'pitch', 0.8, 0.3,
            {}, {'v1': (midi, step)}, lambda: None, lambda *_: None,
            pitch_strength=0.9, drift_strength=0.5, taper_ms=25.0, vibrato_preserve=0.4,
            lane_mode='all_lanes',
        )
        self.assertEqual(len(sugs), 2)
        self.assertTrue(any('L0' in s.detail for s in sugs))
        self.assertTrue(any('L1' in s.detail for s in sugs))

    def test_dispatch_op_cli_lifecycle_and_undo(self):
        proj = self.root / 'song.vwachorus'
        init = dispatch_op(proj, 'init', {'title': '单元测试'})
        self.assertEqual(init['status']['title'], '单元测试')
        added = dispatch_op(proj, 'add_track', {'path': str(self.wav), 'role': 'vocal', 'name': 'ylh', 'score_octave': -12})
        self.assertEqual(added['track']['name'], 'ylh')
        batched = dispatch_op(proj, 'batch', {'ops': [
            {'action': 'set_pitch_curve', 'track': 'ylh', 'start': 0.2, 'end': 1.0,
             'points': [[0.2, 0.0], [0.6, 50.0], [1.0, 0.0]]},
            {'action': 'set_gain_curve', 'track': 'ylh', 'start': 0.2, 'end': 1.0, 'value': -2.0},
        ]})
        self.assertEqual(batched['count'], 2)
        st = dispatch_op(proj, 'status')
        self.assertEqual(st['tracks'][0]['edits']['pitch'], 1)
        self.assertEqual(st['tracks'][0]['edits']['gain'], 1)
        # Render A/B clip
        clip_path = self.root / 'ab.wav'
        rendered = dispatch_op(proj, 'render_clip', {'start': 0.0, 'end': 1.2, 'variant': 'processed', 'output': str(clip_path)})
        self.assertTrue(clip_path.is_file())
        self.assertIn('rms_db', rendered)
        # Undo restores pre-batch state
        dispatch_op(proj, 'undo')
        st2 = dispatch_op(proj, 'status')
        self.assertEqual(st2['tracks'][0]['edits']['pitch'], 0)

    def test_harmony_region_dp_checkpoints_diff_and_ab_matrix(self):
        rec = Recording.read(self.wav, 'vocal', identity='v1')
        # E minor scale: E(4), F#(6), G(7), A(9), B(11), C(0), D(2)
        lane = ScoreLane('0', 'Lead', (
            ScoreNote(0.2, 0.8, 64, 'a'),
            ScoreNote(0.9, 1.5, 67, 'b'),
            ScoreNote(1.6, 2.2, 71, 'c'),
        ))
        score = Score('s.svp', 'em1', (lane,))
        proj_obj = ChorusProject(**{**ChorusProject.fresh('hm').add((rec,)).__dict__, 'score': score})
        proj_obj = proj_obj.update_track('v1', score_lane='0', score_octave=-12)
        step = 0.01
        midi = np.full(400, np.nan, dtype=np.float32)
        midi[20:80] = 46.0   # -6 st vs E3(52)
        midi[90:150] = 49.0  # -6 st vs G3(55)
        midi[160:220] = 53.0 # -6 st vs B3(59)
        updated, info = harmony_region_to_score(
            proj_obj, proj_obj.track('v1'), (midi, step), 0.1, 2.4,
            mode='closest_harmony', voice_leading_weight=35.0,
        )
        self.assertEqual(info['applied'], 3)
        self.assertEqual(info['in_key_pct'], 100.0)
        self.assertEqual(info['consonant_pct'], 100.0)
        self.assertLessEqual(info['median_abs_cents'], 150.0)
        self.assertGreaterEqual(len(updated.edits_for('v1', 'pitch')), 3)

        # Checkpoint / list / restore lifecycle
        proj = self.root / 'cp.vwachorus'
        dispatch_op(proj, 'init', {'title': 'cp'})
        dispatch_op(proj, 'add_track', {'path': str(self.wav), 'role': 'vocal', 'name': 'ylh', 'score_octave': -12})
        dispatch_op(proj, 'checkpoint', {'label': 'base'})
        dispatch_op(proj, 'set_pitch_curve', {'track': 'ylh', 'start': 0.2, 'end': 1.0, 'value': 100.0})
        cps = dispatch_op(proj, 'list_checkpoints')
        self.assertEqual([c['label'] for c in cps['checkpoints']], ['base'])
        # render_clip with explicit track_gains_db
        wav_out = self.root / 'gain_test.wav'
        res = dispatch_op(proj, 'render_clip', {
            'start': 0.0, 'end': 1.0, 'tracks': ['ylh'], 'track_gains_db': {'ylh': -6.0},
            'output': str(wav_out),
        })
        self.assertTrue(wav_out.is_file())
        self.assertIn('peak_db', res)
        # restore returns to clean base
        dispatch_op(proj, 'restore', {'label': 'base'})
        self.assertEqual(dispatch_op(proj, 'status')['tracks'][0]['edits']['pitch'], 0)
        # render_ab_matrix creates wavs cleanly
        ab_dir = self.root / 'ab_matrix'
        ab = dispatch_op(proj, 'render_ab_matrix', {
            'start': 0.0, 'end': 0.8, 'output_dir': str(ab_dir), 'include_backing': False,
            'candidates': [{'label': 'orig', 'variant': 'original'}, {'label': 'proc', 'variant': 'processed'}],
        })
        self.assertEqual(ab['count'], 2)
        for row in ab['candidates']:
            self.assertTrue(Path(row['file']).is_file())

    def test_harmony_only_replaces_selected_fragment(self):
        rec = Recording.read(self.wav, identity='v')
        base = ChorusProject.fresh().add((rec,))
        score = Score('s.svp', 's', (ScoreLane('0', 'lead', (ScoreNote(.2, 1., 61, 'a'),)),))
        project = ChorusProject(**{**base.__dict__, 'score': score})
        midi = np.full(400, np.nan, dtype=np.float32)
        midi[20:100] = 60.
        updated, report = harmony_region_to_score(project, rec, (midi, .01), .4, .65, mode='unison')
        self.assertEqual(report['applied'], 1)
        self.assertEqual([(e.start, e.end) for e in updated.edits_for('v', 'pitch')], [(.4, .65)])

    def test_invalid_batch_and_output_leave_sources_intact(self):
        path = self.root / 'guard.vwachorus'
        dispatch_op(path, 'init')
        add = dict(path=str(self.wav), id='v')
        dispatch_op(path, 'add_track', add)
        original = path.read_bytes()
        with self.assertRaises(ValueError):
            dispatch_op(path, 'batch', {'ops': [dict(action='set_pitch_engine', engine='cycle'),
                                                 dict(action='add_track', **add)]})
        self.assertEqual(path.read_bytes(), original)
        for output in (path, self.wav):
            data = output.read_bytes()
            with self.assertRaises(ValueError):
                dispatch_op(path, 'render_clip', dict(output=str(output), start=.1, end=.5))
            self.assertEqual(output.read_bytes(), data)
        with self.assertRaises(ValueError):
            dispatch_op(path, 'clear_region', dict(track='v', start=.8, end=.2))
        self.assertEqual(path.read_bytes(), original)

    def test_invalid_restore_does_not_replace_working_project(self):
        path = self.root / 'keep.vwachorus'
        dispatch_op(path, 'init')
        original = path.read_bytes()
        cp = dispatch_op(path, 'checkpoint', {'label': 'ref'})
        Path(cp['path']).write_text('{}', encoding='utf-8')
        with self.assertRaises(ValueError):
            dispatch_op(path, 'restore', {'label': 'ref'})
        self.assertEqual(path.read_bytes(), original)

    def test_p0_p1_validation_and_regression_guards(self):
        # 1. Partial lane_binding must NOT flip lane_mode='track' into all_lanes globally
        rec = Recording.read(self.wav, 'vocal', identity='v1')
        score = Score('s.svp', 's1', (
            ScoreLane('0', 'L0', (ScoreNote(0.2, 0.9, 64, 'a'), ScoreNote(1.2, 1.9, 64, 'b'))),
            ScoreLane('1', 'L1', (ScoreNote(1.2, 1.9, 71, 'c'),)),
        ))
        proj_obj = ChorusProject(**{**ChorusProject.fresh('lm').add((rec,)).__dict__, 'score': score})
        proj_obj = proj_obj.update_track('v1', score_lane='0', score_octave=-12)
        proj_obj = proj_obj.set_lane_binding('v1', 0.1, 0.95, '0', -12)
        step = 0.01
        midi = np.full(400, np.nan, dtype=np.float32)
        midi[120:190] = 59.0  # matches L1(71-12=59), NOT L0(64-12=52)
        _, sugs_track = proposals(
            proj_obj, (proj_obj.track('v1'),), (1.0, 2.2), 'pitch', 0.8, 0.3,
            {}, {'v1': (midi, step)}, lambda: None, lambda *_: None, lane_mode='track',
        )
        _, sugs_all = proposals(
            proj_obj, (proj_obj.track('v1'),), (1.0, 2.2), 'pitch', 0.8, 0.3,
            {}, {'v1': (midi, step)}, lambda: None, lambda *_: None, lane_mode='all_lanes',
        )
        self.assertTrue(any('L0' in s.detail or '匹配' in s.detail for s in sugs_track))
        self.assertFalse(any('多轨匹配 L1' in s.detail for s in sugs_track))
        self.assertEqual(len(sugs_all), 0)  # exact match to L1 -> no pitch error

        # 2. Validation guards for set_pitch_curve, set_gain_curve, set_timing_edit, track_gains_db
        proj = self.root / 'guards.vwachorus'
        dispatch_op(proj, 'init', {'title': 'guards'})
        dispatch_op(proj, 'add_track', {'path': str(self.wav), 'role': 'vocal', 'name': 'v'})
        dispatch_op(proj, 'add_track', {'path': str(self.wav), 'role': 'backing', 'name': 'bk'})
        with self.assertRaises(ValueError):
            dispatch_op(proj, 'set_pitch_curve', {'track': 'v', 'start': -0.2, 'end': 1.0, 'value': 100.0})
        with self.assertRaises(ValueError):
            dispatch_op(proj, 'set_pitch_curve', {'track': 'v', 'start': 0.2, 'end': 1.0, 'value': 2400.0})
        with self.assertRaises(ValueError):
            dispatch_op(proj, 'set_pitch_curve', {
                'track': 'v', 'start': 0.2, 'end': 1.0, 'value': 50.0,
                'points': [[0.2, 0.0], [1.0, 50.0]],
            })
        with self.assertRaises(ValueError):
            dispatch_op(proj, 'set_gain_curve', {'track': 'v', 'start': 0.2, 'end': 1.0, 'value': 25.0})
        with self.assertRaises(ValueError):
            dispatch_op(proj, 'set_timing_edit', {'track': 'bk', 'start': 0.2, 'end': 1.0, 'value': 0.02})
        with self.assertRaises(ValueError):
            dispatch_op(proj, 'render_clip', {
                'start': 0.0, 'end': 1.0, 'tracks': ['v'],
                'track_gains_db': {'TYPO': -5.0}, 'output': str(self.root / 'x.wav'),
            })
        # 3. harmony_region returns coverage_pct & unmatched_notes
        p_hm = ChorusProject(**{**ChorusProject.fresh('hm2').add((rec,)).__dict__, 'score': score})
        p_hm = p_hm.update_track('v1', score_lane='0', score_octave=-12)
        midi2 = np.full(400, np.nan, dtype=np.float32)
        midi2[20:80] = 52.0
        midi2[250:310] = 55.0  # unmatched
        _, info = harmony_region_to_score(p_hm, p_hm.track('v1'), (midi2, step), 0.1, 3.3, mode='lower_3rd')
        self.assertEqual(info['unmatched_notes'], 1)
        self.assertEqual(info['coverage_pct'], 50.0)

        # 4. set_note_target / snap_notes must be idempotent (never double-stack offsets)
        from unittest.mock import patch
        from vwa.chorus.chorus_notes import VocalNote, effective_note_offset
        idem = self.root / 'idem.vwachorus'
        dispatch_op(idem, 'init', {'title': 'idem'})
        dispatch_op(idem, 'add_track', {'path': str(self.wav), 'role': 'vocal', 'name': 'v'})
        fake_curve = (np.full(300, 60.4, dtype=np.float32), 0.01)
        with patch('vwa.chorus.chorus_agent_ops._extract_curve', return_value=fake_curve):
            dispatch_op(idem, 'set_note_target', {'track': 'v', 'spans': [[0.2, 0.8]], 'target_midi': 62.0})
            dispatch_op(idem, 'set_note_target', {'track': 'v', 'spans': [[0.2, 0.8]], 'target_midi': 62.0})
            p_idem = ChorusProject.open(idem)
            off, _, _, _ = effective_note_offset(VocalNote(0.2, 0.8, 60.4, 60.4, 60.4), p_idem.edits_for(p_idem.tracks[0].id, 'pitch'))
            self.assertAlmostEqual(off, 160.0, delta=2.0)
            dispatch_op(idem, 'snap_notes', {'track': 'v', 'spans': [[0.2, 0.8]], 'mode': 'semitone'})
            dispatch_op(idem, 'snap_notes', {'track': 'v', 'spans': [[0.2, 0.8]], 'mode': 'semitone'})
            p_idem2 = ChorusProject.open(idem)
            off2, _, _, _ = effective_note_offset(VocalNote(0.2, 0.8, 60.4, 60.4, 60.4), p_idem2.edits_for(p_idem2.tracks[0].id, 'pitch'))
            self.assertAlmostEqual(off2, -40.0, delta=2.0)
            with self.assertRaises(ValueError):
                dispatch_op(idem, 'snap_notes', {'track': 'v', 'spans': [[0.2, 0.8]], 'mode': 'invalid_mode'})

        # 4b. snap_notes in score mode with lane binding imports & uses shift_score_notes cleanly
        from vwa.chorus.chorus_agent_ops import _apply_mutation
        p_sc = ChorusProject(**{**ChorusProject.fresh('sc').add((rec,)).__dict__, 'score': score})
        p_sc = p_sc.update_track('v1', score_lane='0', score_octave=0).set_lane_binding('v1', 1.0, 2.2, '1', 0)
        fake_sc_curve = (np.full(300, 64.35, dtype=np.float32), 0.01)
        with patch('vwa.chorus.chorus_agent_ops._extract_curve', return_value=fake_sc_curve):
            p_sc_after, _ = _apply_mutation(p_sc, 'snap_notes', {'track': 'v1', 'spans': [[1.1, 1.9]], 'mode': 'score'}, {})
            off_sc, _, _, _ = effective_note_offset(
                VocalNote(1.1, 1.9, 64.35, 64.35, 64.35), p_sc_after.edits_for('v1', 'pitch'))
            self.assertAlmostEqual(off_sc, -35.0, delta=2.0)

        # 5. Explicit lane_binding must override default-lane harmony detection in proposals()
        p_lb = ChorusProject(**{**ChorusProject.fresh('lb').add((rec,)).__dict__, 'score': score})
        p_lb = p_lb.update_track('v1', score_lane='0', score_octave=0)
        p_lb = p_lb.set_lane_binding('v1', 1.0, 2.2, '1', 0)
        # Vocal sings 64.4 (40c sharp of L1=64, and a consonant 3rd above L0=60)
        midi_lb = np.full(300, np.nan, dtype=np.float32)
        midi_lb[105:210] = 64.4
        _, sugs_lb = proposals(
            p_lb, (p_lb.track('v1'),), (1.0, 2.2), 'pitch', 0.8, 0.3,
            {}, {'v1': (midi_lb, step)}, lambda: None, lambda *_: None, lane_mode='track',
        )
        self.assertTrue(sugs_lb)
        self.assertTrue(any('L1' in s.detail for s in sugs_lb), [s.detail for s in sugs_lb])

        # 6. get_changes tolerates corrupted JSONL lines
        log_path = idem.parent / f'.{idem.stem}.history' / 'edits.jsonl'
        with log_path.open('a', encoding='utf-8') as stream:
            stream.write('{broken json line\n')
        res = dispatch_op(idem, 'get_changes', {'limit': 5})
        self.assertTrue(res['changes'])


if __name__ == '__main__':
    unittest.main()
