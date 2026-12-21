"""Editable automation, legacy replay and reversible native file publication."""
import tempfile
import unittest
from pathlib import Path

from vwa.state import song_commands as commands
from vwa.state.project_state import read_project, update_project


class TransactionTests(unittest.TestCase):
    def test_assets_and_replay(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as root:
            job = Path(root)
            update_project(job, {'title': 'before'})
            score, output = job / 'a.svp', job / 'b.svp'
            score.write_bytes(b'old')
            args = dict(asset_paths=[score, output])
            checkpoint = commands.create_checkpoint(job, **args)

            def publish(doc):
                score.write_bytes(b'new')
                output.write_bytes(b'copy')
                doc['title'] = 'after'

            commit = dict(action='publish', command_id='unique', mutate_fn=publish, **args)
            row = commands.commit_song_mutation(job, request_payload={'track': 0}, **commit)
            self.assertEqual(row['created_assets'], ['b.svp'])
            with self.assertRaises(commands.CommandIdReuseError):
                commands.commit_song_mutation(job, request_payload={'track': 1}, **commit)
            commands.restore_checkpoint(job, checkpoint['checkpoint_id'])
            self.assertEqual(score.read_bytes(), b'old')
            self.assertFalse(output.exists())
            commands.undo_last_command(job)
            self.assertEqual(score.read_bytes(), b'new')
            self.assertEqual(output.read_bytes(), b'copy')
            self.assertEqual(read_project(job)['title'], 'after')
            commands.undo_last_command(job)
            self.assertEqual(score.read_bytes(), b'old')
            self.assertFalse(output.exists())
            self.assertEqual(read_project(job)['title'], 'before')
            self.assertEqual(len(list((job / 'state/assets').iterdir())), 3)
            commands.undo_last_command(job, undo_previous_undo=True)
            self.assertEqual(score.read_bytes(), b'new')
            self.assertEqual(output.read_bytes(), b'copy')
            commands.undo_last_command(job)
            self.assertEqual(read_project(job)['title'], 'before')

            def fail(doc):
                publish(doc)
                raise RuntimeError('aborted')

            with self.assertRaises(RuntimeError):
                commands.commit_song_mutation(job, action='fail', mutate_fn=fail, **args)
            self.assertEqual(score.read_bytes(), b'old')
            self.assertFalse(output.exists())
            with self.assertRaises(ValueError):
                commands.create_checkpoint(job, asset_paths=['../outside'])


class EditableTests(unittest.TestCase):
    def project(self):
        from vwa.tuning.tuning_clock import SV_QUARTER as q
        return dict(time=dict(tempo=[dict(position=0, bpm=120)]), tracks=[
            dict(name='Lead', mainRef=dict(blickOffset=0), mainGroup=dict(
                notes=[dict(onset=0, duration=q, pitch=60, lyrics='a')],
                parameters=dict(loudness=dict(mode='linear', points=[0, 0, q, 1]))))])

    def test_modes(self):
        from vwa.tuning.tuning_engine import process_project, settings
        from vwa.tuning.tuning_expression_helpers import finalize_expression
        from vwa.tuning.vocal_expression import apply_project
        from unittest.mock import patch
        from copy import deepcopy

        self.assertEqual(settings({'schema_version': 1})['expression_density'], 'dense')
        self.assertEqual(settings({'schema': 1, 'options': {}})['expression_density'], 'dense')
        self.assertEqual(settings({})['expression_density'], 'editable')
        for mode in ('original', 'dense', 'editable'):
            data = self.project()
            out, report = process_project(data, dict(expression_density=mode))
            self.assertEqual(report['expression_density']['mode'], mode)
            if mode == 'original':
                self.assertEqual(out, data)
            with patch('vwa.tuning.vocal_expression.analyze', return_value=dict(
                    status='applied', points=[[0., 0.], [.25, 2.], [.5, 0.]], gain_min_db=0., gain_max_db=2.)):
                out, report = apply_project(data, [dict(voice='lead', path='synthetic')], strength=.6,
                                            density_mode=mode)
            curve = out['tracks'][0]['mainGroup']['parameters']['loudness']
            self.assertEqual(curve['mode'], 'cubic' if mode == 'editable' else 'linear')
            self.assertEqual(len(curve['points']) > 100, mode == 'dense')
            before = deepcopy(out)
            finalize_expression(out, mode=mode)
            self.assertEqual(out, before)

    def test_paint(self):
        from vwa.tuning.tuning_workflow import paint_studio_expression
        receipts = []
        paint_studio_expression(self.project(), 'svp', [
            dict(track=i, channel='loudness', tool='paint', points=[[.1, .1], [.2, .3]])
            for i in (0, 1)], receipts=receipts)
        self.assertEqual([r['status'] for r in receipts], ['applied', 'skipped'])


if __name__ == '__main__':
    unittest.main()
