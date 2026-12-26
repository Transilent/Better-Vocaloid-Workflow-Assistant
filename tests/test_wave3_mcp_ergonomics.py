"""Pure Python regressions for score inspection, transactions and desktop boundaries."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT), str(ROOT / 'tests')]


class WaveThree(unittest.TestCase):
    def setUp(self):
        from tests.factories import pinyin_svp_dict as _pinyin_svp_dict
        from vwa.mcp import server
        from vwa.state.project_state import update_project

        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.job = self.root / 'jobs/song'
        update_project(self.job, {'title': 'Wave 3'})
        exchange = self.root / 'exchange'
        exchange.mkdir()
        self.scope = server.Scope(exchange, self.job.parent)
        self.data = _pinyin_svp_dict()
        self.group = self.data['tracks'][0]['mainGroup']
        self.path = self.job / 'test.svp'

    def call(self, action, **args):
        from vwa.mcp.server import song_ops
        if not self.path.exists():
            self.path.write_text(json.dumps(self.data), encoding='utf-8')
        return song_ops(self.scope, action=action, project='song', args=dict(source=self.path.name, **args))

    def test_compact_and_density(self):
        lanes = self.group['parameters']
        lanes['mouthOpening'] = {}
        for lane in lanes.values():
            lane.update(mode='linear', points=[0, 0, 70560000, 1])
        full = self.call('inspect_tuning')
        slim = self.call('inspect_tuning', compact=True, curve_summary_only=True)
        self.assertIn('editable_fields', full['notes'][0])
        self.assertNotIn('editable_fields', slim['notes'][0])
        self.assertNotIn('host_capabilities', slim)
        self.assertEqual((slim['bpm'], slim['ticks_per_second'], slim['track_name']), (120, 1411200000, 'Lead'))
        self.assertEqual(slim['anchors'], [])
        self.assertEqual(slim['total_anchors'], 16)
        self.assertEqual({c['parameter'] for c in slim['curves']}, set(lanes))
        for row in slim['curves']:
            self.assertEqual((row['point_count'], row['median_dt_ms'], row['mean']), (2, 50, .5))
            self.assertNotIn('preview', row)

    def test_seconds_and_errors(self):
        self.data['tracks'][0]['mainRef']['blickOffset'] = 705600000
        self.data['time']['tempo'].append(dict(position=705600000 * 2, bpm=60))
        note = self.call('inspect_tuning')['notes'][0]
        change = dict(op='update', note_id=note['note_id'])
        for bad in (dict(duration_ms=50), dict(foo=1), dict(onset=0, onset_s=0), dict(duration=1, duration_s=1)):
            preview = self.call('preview_edits', operations=[dict(change, patch=bad)])
            self.assertFalse(preview['ok'], preview)
        add = dict(op='add', placement_id=note['placement_id'], note=dict(onset_s=15, duration_s=.25, pitch=60))
        ops = [dict(change, patch=dict(onset=.9, duration=.2)), add]
        self.assertTrue(self.call('preview_edits', operations=ops, timebase='seconds')['ok'])
        self.call('edit_notes', operations=ops, timebase='seconds', command_id='seconds')
        notes = self.call('inspect_tuning')['notes']
        self.assertAlmostEqual(notes[0]['onset_s'], .9)
        self.assertAlmostEqual(notes[0]['duration_s'], .2)
        self.assertAlmostEqual(notes[-1]['onset_s'], 15)
        self.assertAlmostEqual(notes[-1]['duration_s'], .25)

    def test_audit_and_preview(self):
        notes = self.group['notes']
        notes[0]['duration'] = notes[1]['onset'] - notes[0]['onset']
        notes[1].update(lyrics='-', pitch=notes[0]['pitch'])
        notes[2].update(lyrics='', duration=10000000)
        notes[3].update(pitch=84)
        report = self.call('audit_score')
        self.assertTrue(report['anomalies']['large_leaps'])
        self.assertTrue(report['anomalies']['hold_dash_notes'][0]['same_pitch_as_prev'])
        ops = report['ready_operations']
        self.assertEqual({op['op'] for op in ops}, {'merge', 'delete'})
        preview = self.call('preview_edits', operations=ops)
        self.assertTrue(preview['ok'], preview)

    def test_reference_and_style_library(self):
        report = self.call('audit_score', reference_text='wo lan ai de suo yi shen shou yu luo zheng ye')
        ops = report['ready_operations']
        self.assertEqual(ops[0]['patch'], {'lyric': 'lan'})
        self.assertTrue(self.call('preview_edits', operations=ops)['ok'])
        measured = dict(connection=dict(cents_per_semitone=3.0))
        with (patch.dict(os.environ, VWA_JOBS_DIR=str(self.job.parent)),
              patch('vwa.tuning.style_authoring.analyze_reference', return_value=measured)):
            saved = self.call('distill_style_card', name='Wave Three', save_to_library=True)
            self.assertTrue(saved['saved_to_library'])
            self.assertTrue(any((self.job.parent / '_style_library').rglob('*.json')))

    def test_large_audit(self):
        self.group['notes'] = [dict(self.group['notes'][0], onset=i * 70560000, duration=60000000,
                                    pitch=60 + i % 12) for i in range(360)]
        for lane in self.group['parameters'].values():
            lane['points'] = [x for i in range(500) for x in (i * 30000000, i % 2)]
        full = self.call('inspect_tuning', anchor_limit=500)
        slim = self.call('inspect_tuning', anchor_limit=500, compact=True, curve_summary_only=True)
        self.assertLess(len(json.dumps(slim)) * 10, len(json.dumps(full)))
        report = self.call('audit_score')
        self.assertLess(len(json.dumps(report).encode()), 8000)
        self.assertTrue(report['anomalies']['out_of_key'][0]['note_id'])
        self.assertEqual(report['tracks'][0]['note_count'], 360)

    def test_runtime(self):
        from vwa.state import mcp_runtime_tier as tier
        from vwa.mcp import server

        exe = self.root / tier.PYTHONS[1]
        for marker in (exe, self.root / 'src/vwa/mcp/server.py'):
            marker.parent.mkdir(parents=True)
            marker.touch()
        with patch.dict(os.environ, VWA_DESKTOP_ROOT=str(self.root)):
            self.assertEqual(tier.detect_runtime_tier(), tier.LIGHT)
            with patch.object(sys, 'executable', str(exe)):
                self.assertEqual(tier.detect_runtime_tier(), tier.FULL)
            info = server.get_diagnostics(self.scope)
            self.assertEqual(info['desktop_root'], str(self.root.resolve()))
            self.assertEqual(info['effective_jobs_dir'], str(self.scope.jobs_dir))
            self.assertTrue(info['writable_check']['jobs_dir'])
            for kind, key in [('edit_notes', 'edit_note_ops'), ('edit_curves', 'edit_curve_ops')]:
                self.assertEqual(set(info['op_schemas'][kind]), set(info[key]))

    def test_import_and_resume(self):
        from vwa.mcp.server import run_preparation

        with self.assertRaises(ValueError):
            run_preparation(self.scope, imported_stems={'lead': '../outside.wav'})
        with self.assertRaises(ValueError):
            run_preparation(self.scope, imported_stems={'lead': 'voice.wav'}, project='song')
        with (patch('vwa.preparation.pipeline.create_job', return_value=self.job) as create,
              patch('vwa.preparation.pipeline.run', side_effect=[{'separation': True}, {'separation': False}]),
              patch('vwa.state.project_state.read_preparation_status',
                    return_value=dict(state='done', steps={'separation': dict(state='done')}))):
            first = run_preparation(self.scope, imported_stems={'vocals': 'voice.wav'})
            self.assertEqual(create.call_args.kwargs['voice_mode'], 'import')
            self.assertEqual(create.call_args.kwargs['imported_stems'], dict(lead=str(self.root / 'exchange/voice.wav')))
            self.assertTrue(first['artifact_changed'])
            second = run_preparation(self.scope, project='song')
            self.assertFalse(second['artifact_changed'])
            self.assertEqual(second['stages']['separation'], dict(state='done', status='skipped'))


if __name__ == '__main__':
    unittest.main()
