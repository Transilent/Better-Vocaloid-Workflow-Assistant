"""Post-commit recovery without rerunning fitting or publishing user files."""
import copy
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
sys.path.insert(0, str(APP / 'src'))
os.environ.setdefault('BVWA_TESTING', '1')

from vwa.tuning import tuning_workflow
from vwa.app.common import file_hash, native_path
from vwa.tuning.tuning_workflow import create_session, register_result, run_session

Q = 705600000
TEST_TEMP = APP / 'work/acceptance/test-temp'
TEST_TEMP.mkdir(parents=True, exist_ok=True)


def tuning_project(media='media/accompaniment.wav'):
    return {
        'version': '1.0.0', 'uuid': 'commit-recovery',
        'time': {'meter': [{'index': 0, 'numerator': 4, 'denominator': 4}],
                 'tempo': [{'position': 0, 'bpm': 120}]},
        'tracks': [
            {'name': 'Lead', 'mainRef': {'blickOffset': 0, 'isInstrumental': False},
             'mainGroup': {'uuid': 'lead', 'notes': [{'onset': Q, 'duration': Q, 'pitch': 60, 'lyrics': 'a'}],
                           'parameters': {}}, 'groups': []},
            {'name': 'Inst', 'mainRef': {'isInstrumental': True, 'audio': {'filename': media}},
             'mainGroup': {'notes': [], 'parameters': {}}},
        ],
    }


def write_svp(path, data=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(data or tuning_project(), ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\0')
    return path


def tuning_session(root):
    media = Path(root) / 'media/accompaniment.wav'
    media.parent.mkdir(parents=True, exist_ok=True)
    media.write_bytes(b'fixed-media')
    source = write_svp(Path(root) / 'source.svp')
    return source, create_session(source, Path(root) / 'session')


def fake_tuning(data, options, *, cancel=lambda: None, progress=lambda text: None, cache=None):
    progress('stub engine')
    output = copy.deepcopy(data)
    output['commitRecoveryProbe'] = {'options': options.get('expression_density')}
    return output, {'status': 'applied', 'stub': True}


class TuningCommitRecoveryTests(unittest.TestCase):
    def test_missing_receipt_is_repaired_without_reprocessing(self):
        with tempfile.TemporaryDirectory(prefix='tune-receipt-', dir=TEST_TEMP, ignore_cleanup_errors=True) as temp:
            root = Path(temp)
            source, session = tuning_session(root)
            source_before = source.read_bytes()
            real_atomic = tuning_workflow.atomic_json
            def fail_receipt(path, data):
                if Path(path).name.endswith('.tuning.json'):
                    raise OSError('injected receipt failure')
                return real_atomic(path, data)
            options = {'track_indices': [0], 'expression_density': 'original'}
            with patch.object(tuning_workflow, 'process_project', side_effect=fake_tuning) as engine:
                with patch.object(tuning_workflow, 'atomic_json', side_effect=fail_receipt):
                    first = run_session(session, options)
            self.assertEqual(engine.call_count, 1)
            output = Path(first['output'])
            self.assertTrue(output.is_file())
            self.assertFalse(first['receipt_verified'])
            self.assertEqual(first['commit_state'], 'committed_unreceipted')
            self.assertEqual(json.loads((session.parent / 'status.json').read_text(encoding='utf-8'))['state'],
                             'committed_unreceipted')
            self.assertEqual(source.read_bytes(), source_before)
            with patch.object(tuning_workflow, 'process_project', side_effect=AssertionError('must not refit')) as retry_engine:
                repaired = run_session(session, options)
            self.assertEqual(retry_engine.call_count, 0)
            self.assertTrue(repaired['cached'])
            self.assertTrue(repaired['recovered_from_intent'])
            self.assertTrue(repaired['receipt_verified'])
            self.assertEqual(repaired['commit_state'], 'receipted')
            self.assertTrue(Path(repaired['receipt']).is_file())
            self.assertEqual(json.loads((session.parent / 'status.json').read_text(encoding='utf-8'))['state'], 'done')

    def test_deep_windows_path_still_repairs_the_bound_receipt(self):
        root = Path(tempfile.mkdtemp(prefix='tune-deep-', dir=TEST_TEMP))
        try:
            source, session = tuning_session(root / 'short')
            source_before = source.read_bytes()
            deep = root
            while len(str(deep / 'session' / 'commits' / ('tuning-' + '0' * 24 + '.json'))) < 265:
                deep = deep / ('nested-' + 'x' * 48)
                Path(native_path(deep)).mkdir(parents=True, exist_ok=True)
            deep_session = deep / 'session'
            shutil.move(native_path(session.parent), native_path(deep_session))
            session = deep_session / 'session.json'
            self.assertGreater(len(str(deep_session / 'commits' / ('tuning-' + '0' * 24 + '.json'))), 260)
            real_atomic = tuning_workflow.atomic_json
            def fail_receipt(path, data):
                if Path(path).name.endswith('.tuning.json'):
                    raise OSError('injected deep-path receipt failure')
                return real_atomic(path, data)
            options = {'track_indices': [0], 'expression_density': 'original'}
            with patch.object(tuning_workflow, 'process_project', side_effect=fake_tuning) as engine:
                with patch.object(tuning_workflow, 'atomic_json', side_effect=fail_receipt):
                    first = run_session(deep_session, options)
            intent = deep_session / first['commit_intent']
            self.assertGreater(len(str(intent)), 260)
            self.assertTrue(Path(native_path(intent)).is_file())
            with patch.object(tuning_workflow, 'process_project', side_effect=AssertionError('must not refit')) as retry_engine:
                repaired = run_session(deep_session, options)
            self.assertEqual(engine.call_count, 1)
            self.assertEqual(retry_engine.call_count, 0)
            self.assertTrue(repaired['receipt_verified'])
            self.assertEqual(source.read_bytes(), source_before)
            # Both directory and session-file entry points must work beyond
            # MAX_PATH, including direct creation and explicit registration.
            self.assertEqual(tuning_workflow.read_session(deep_session)['id'],
                             tuning_workflow.read_session(session)['id'])
            job = root / 'registration-job';job.mkdir()
            (job / 'request.json').write_text('{"language":"zh"}', encoding='utf-8')
            with patch('vwa.state.task_contract.bind') as binder:
                registered = register_result(deep_session, job=job)
            self.assertEqual(registered, Path(repaired['output']))
            binder.assert_called_once_with(job, 'project', registered, expected_sha256=file_hash(registered))
            created = create_session(source, deep / 'created-session' / ('x' * 48))
            self.assertGreater(len(str(created)), 260)
            with patch.object(tuning_workflow, 'process_project', side_effect=fake_tuning):
                created_result = run_session(created.parent, options)
            self.assertTrue(created_result['receipt_verified'])
            self.assertEqual(source.read_bytes(), source_before)
        finally:
            shutil.rmtree(native_path(root), ignore_errors=False)

    def test_register_requires_a_complete_verified_receipt(self):
        with tempfile.TemporaryDirectory(prefix='tune-register-', dir=TEST_TEMP, ignore_cleanup_errors=True) as temp:
            root = Path(temp)
            job = root / 'job'
            job.mkdir()
            (job / 'request.json').write_text(json.dumps({'language': 'zh'}), encoding='utf-8')
            media = root / 'media/accompaniment.wav'
            media.parent.mkdir(parents=True)
            media.write_bytes(b'fixed-media')
            source = write_svp(root / 'source.svp')
            session = create_session(source, root / 'session', job=job)
            options = {'track_indices': [0], 'expression_density': 'original'}
            with patch.object(tuning_workflow, 'process_project', side_effect=fake_tuning):
                result = run_session(session, options)
            self.assertEqual(Path(register_result(session)), Path(result['output']))
            receipt_path = Path(result['receipt'])
            receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
            receipt['dependencies'] = {'files': {'forged': '0' * 64}, 'code': {}}
            receipt_path.write_text(json.dumps(receipt), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '不匹配'):
                register_result(session)

    def test_progress_after_commit_is_an_observer_not_a_failure(self):
        with tempfile.TemporaryDirectory(prefix='tune-progress-', dir=TEST_TEMP, ignore_cleanup_errors=True) as temp:
            root = Path(temp)
            _, session = tuning_session(root)
            def progress(text):
                if text.startswith('独立调音工程已提交'):
                    raise RuntimeError('injected progress observer failure')
            with patch.object(tuning_workflow, 'process_project', side_effect=fake_tuning):
                result = run_session(session, {'track_indices': [0], 'expression_density': 'original'}, progress=progress)
            self.assertTrue(result['receipt_verified'])
            self.assertEqual(result['commit_state'], 'receipted')
            self.assertEqual(result['observer_errors'][0]['kind'], 'progress')
            self.assertEqual(json.loads((session.parent / 'status.json').read_text(encoding='utf-8'))['state'], 'done')
            self.assertTrue(Path(result['output']).is_file())

    def test_source_change_after_commit_is_rejected_before_receipt_repair(self):
        with tempfile.TemporaryDirectory(prefix='tune-source-', dir=TEST_TEMP, ignore_cleanup_errors=True) as temp:
            root = Path(temp)
            source, session = tuning_session(root)
            real_atomic = tuning_workflow.atomic_json
            def fail_receipt(path, data):
                if Path(path).name.endswith('.tuning.json'):
                    raise OSError('injected receipt failure')
                return real_atomic(path, data)
            options = {'track_indices': [0], 'expression_density': 'original'}
            with patch.object(tuning_workflow, 'process_project', side_effect=fake_tuning):
                with patch.object(tuning_workflow, 'atomic_json', side_effect=fail_receipt):
                    first = run_session(session, options)
            output_before = Path(first['output']).read_bytes()
            changed = tuning_project()
            changed['uuid'] = 'external-edit'
            write_svp(source, changed)
            with patch.object(tuning_workflow, 'process_project', side_effect=AssertionError('must not refit')):
                with self.assertRaisesRegex(ValueError, '外部改变'):
                    run_session(session, options)
            self.assertEqual(Path(first['output']).read_bytes(), output_before)
            self.assertFalse(Path(first['receipt']).exists())

    def test_user_target_edit_is_backed_up_not_adopted_as_intent_output(self):
        with tempfile.TemporaryDirectory(prefix='tune-target-', dir=TEST_TEMP, ignore_cleanup_errors=True) as temp:
            root = Path(temp)
            _, session = tuning_session(root)
            real_atomic = tuning_workflow.atomic_json
            def fail_receipt(path, data):
                if Path(path).name.endswith('.tuning.json'):
                    raise OSError('injected receipt failure')
                return real_atomic(path, data)
            options = {'track_indices': [0], 'expression_density': 'original'}
            with patch.object(tuning_workflow, 'process_project', side_effect=fake_tuning):
                with patch.object(tuning_workflow, 'atomic_json', side_effect=fail_receipt):
                    first = run_session(session, options)
                edited = json.loads(Path(first['output']).read_text(encoding='utf-8').rstrip('\0'))
                edited['manualEdit'] = {'preserve': True}
                edited_bytes = json.dumps(edited, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
                Path(first['output']).write_bytes(edited_bytes)
                rebuilt = run_session(session, options)
            self.assertFalse(rebuilt['cached'])
            self.assertTrue(rebuilt['preserved_copy'])
            self.assertEqual((session.parent / rebuilt['preserved_copy']).read_bytes(), edited_bytes)
            self.assertNotIn('manualEdit', json.loads(Path(rebuilt['output']).read_text(encoding='utf-8').rstrip('\0')))

    def test_cancel_before_commit_aborts_and_post_commit_observer_interruption_keeps_result(self):
        with tempfile.TemporaryDirectory(prefix='tune-cancel-', dir=TEST_TEMP, ignore_cleanup_errors=True) as temp:
            root = Path(temp)
            _, session = tuning_session(root)
            options = {'track_indices': [0], 'expression_density': 'original'}
            calls = []
            def stop():
                calls.append(1)
                if len(calls) == 3:
                    raise InterruptedError('stop after durable intent before publish')
            with patch.object(tuning_workflow, 'process_project', side_effect=fake_tuning):
                with self.assertRaises(InterruptedError):
                    run_session(session, options, cancel=stop)
            self.assertEqual(len(calls), 3)
            self.assertFalse(list((session.parent / 'outputs').glob('tuned-*.svp')))
            self.assertEqual(json.loads((session.parent / 'status.json').read_text(encoding='utf-8'))['state'], 'cancelled')

            def interrupt_observer(text):
                if text.startswith('独立调音工程已提交'):
                    raise InterruptedError('late observer interruption')
            with patch.object(tuning_workflow, 'process_project', side_effect=fake_tuning):
                result = run_session(session, options, progress=interrupt_observer)
            self.assertTrue(Path(result['output']).is_file())
            self.assertTrue(result['receipt_verified'])
            self.assertEqual(result['observer_errors'][0]['error_type'], 'InterruptedError')


if __name__ == '__main__':
    unittest.main(verbosity=2)
