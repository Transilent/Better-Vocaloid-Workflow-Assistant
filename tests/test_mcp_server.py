"""Validate the local MCP contract and its domain service boundaries."""
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / 'src'))

from vwa.mcp import server
from vwa.state.project_state import read_project, update_project


def rpc(method, params=None, identifier=1):
    return {'jsonrpc': '2.0', 'id': identifier, 'method': method, 'params': params or {}}


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.job = self.root / 'jobs' / 'moon'
        self.exchange = self.root / 'exchange'
        self.exchange.mkdir()
        update_project(self.job, {'title': '月光'})
        self.scope = server.Scope(self.exchange)
        self.scope.tier = 'desktop_full'
        jobs = patch('vwa.mcp.server.common.job_directories', return_value=[self.job])
        jobs.start()
        self.addCleanup(jobs.stop)

    def call(self, name, **args):
        message = rpc('tools/call', {'name': name, 'arguments': args}, identifier=17)
        writer = io.StringIO()
        server.serve(self.scope, io.BytesIO(json.dumps(message).encode('utf-8') + b'\n'), writer)
        response, = (json.loads(line) for line in writer.getvalue().splitlines())
        self.assertEqual((response['jsonrpc'], response['id']), ('2.0', 17))
        result = response['result']
        self.assertIs(type(result['isError']), bool)
        self.assertEqual(result['content'][0]['type'], 'text')
        self.assertEqual(json.loads(result['content'][0]['text']), result['structuredContent'])
        return result

    def test_fine_edit_actions(self):
        self.assertEqual(len(server.TOOLS), 10)
        result = self.call('song_ops', project='moon', action='describe_capabilities')
        self.assertTrue({'edit_notes', 'edit_curves', 'preview_edits', 'batch'}
                        <= set(result['structuredContent']['actions']))

    def test_stdio_protocol_and_registration(self):
        messages = [rpc('initialize', {'protocolVersion': '2025-06-18'}), rpc('tools/list', identifier=2)]
        messages.insert(1, {'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        input_bytes = b'\n'.join(json.dumps(line).encode() for line in messages) + b'\n'
        result = subprocess.run(
            [sys.executable, '-B', str(APP / 'src/vwa/mcp/server.py'), '--exchange-root', str(self.exchange)],
            input=input_bytes, capture_output=True, check=True, timeout=15,
        )
        init, tools = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(init['result']['protocolVersion'], '2025-06-18')
        names = {tool['name'] for tool in tools['result']['tools']}
        # Added chorus_ops as a compact single-tool bridge into Qt-free chorus_agent_ops.py
        # so agents get full note/curve/region control while staying well under the 500-line cap.
        self.assertEqual(names, {'list_projects', 'run_preparation', 'convert_score_project',
                                'apply_tuning_style_and_export', 'analyze_and_correct_chorus',
                                'chorus_ops', 'export_mixdown', 'package_delivery', 'get_diagnostics', 'song_ops'})
        source_paths = list((APP / 'src/vwa/mcp').glob('*.py'))
        self.assertLessEqual(sum(len(p.read_text(encoding='utf-8').splitlines()) for p in source_paths), 500)
        self.assertLessEqual(len((APP / 'src/vwa/state/mcp_runtime_tier.py').read_text(encoding='utf-8').splitlines()), 300)

    def test_summary_alias_and_structured_errors(self):
        rows = self.call('list_projects')['structuredContent']['projects']
        self.assertEqual(rows[0]['title'], '月光')
        self.assertEqual(self.call('list_projects', project='moon'), self.call('get_project_summary', project='moon'))
        self.assertEqual(self.call('get_project_summary', project='missing')['structuredContent']['code'], 'invalid_input')
        error = self.call('convert_score_project', source='../outside.svp', target_format='ustx')
        self.assertTrue(error['isError'])
        self.assertEqual(error['structuredContent']['code'], 'invalid_input')
        malformed = self.call('analyze_and_correct_chorus', source='score.vwachorus', output='new.vwachorus',
                              pitch_strength=True)
        self.assertTrue(malformed['isError'])
        self.assertEqual(malformed['structuredContent']['code'], 'invalid_input')
        missing = self.call('apply_tuning_style_and_export', source='a.svp', style='missing.vwastyle', output='result.svp')
        self.assertTrue(missing['isError'])
        self.assertEqual(missing['structuredContent']['code'], 'file_error')
        self.assertFalse((self.exchange / 'result.svp').exists())

    def test_chorus_ops_roundtrip_and_scope(self):
        outside = self.call('chorus_ops', source='../outside.vwachorus', action='status')
        self.assertTrue(outside['isError'])
        self.assertEqual(outside['structuredContent']['code'], 'invalid_input')
        created = self.call('chorus_ops', source='demo.vwachorus', action='init', args={'title': '试修工程'})
        self.assertFalse(created['isError'])
        self.assertEqual(created['structuredContent']['status']['title'], '试修工程')
        status = self.call('chorus_ops', source='demo.vwachorus', action='status')
        self.assertFalse(status['isError'])
        self.assertEqual(status['structuredContent']['tracks'], [])
        info = self.call('chorus_ops', source='demo.vwachorus', action='describe_capabilities')
        self.assertIn('cycle', info['structuredContent']['engines'])
        self.assertIn('find_takes', info['structuredContent']['actions'])
        nested = self.call('chorus_ops', source='demo.vwachorus', action='batch',
                           args={'ops': [dict(action='add_track', path='../outside.wav')]})
        self.assertTrue(nested['isError'])
        self.assertEqual(nested['structuredContent']['code'], 'invalid_input')
        bad = self.call('chorus_ops', source='demo.vwachorus', action='nonexistent_action')
        self.assertTrue(bad['isError'])
        self.assertEqual(bad['structuredContent']['code'], 'invalid_input')
        # Sandbox hardening: reject directory/root escape, init overwrite, existing render_clip output, malformed ops
        for bad_call, expected_code in (
            (dict(source='.', action='get_changes'), 'invalid_input'),
            (dict(source='.', action='checkpoint', args={'label': 'escape'}), 'invalid_input'),
            (dict(source='demo.vwachorus', action='init', args={'overwrite': True}), 'invalid_input'),
            (dict(source='demo.vwachorus', action='batch', args={'ops': ['bad']}), 'invalid_input'),
            (dict(source='demo.vwachorus', action='render_clip', args={'start': 0, 'end': 1, 'output': 'demo.vwachorus'}), 'file_error'),
        ):
            denied = self.call('chorus_ops', **bad_call)
            self.assertTrue(denied['isError'], bad_call)
            self.assertEqual(denied['structuredContent']['code'], expected_code, bad_call)
        self.assertEqual(self.call('unknown')['structuredContent']['code'], 'unknown_tool')
        writer = io.StringIO()
        server.serve(self.scope, io.BytesIO(b'x\n'), writer)
        self.assertEqual(json.loads(writer.getvalue())['error']['code'], -32700)

    def test_preparation_and_conversion_delegate(self):
        with (patch('vwa.preparation.pipeline.run') as run,
              patch('vwa.state.project_state.read_preparation_status', return_value={'state': 'done'})):
            answer = self.call('run_preparation', project='moon', separation_only=True)
        self.assertFalse(answer['isError'], answer)
        run.assert_called_once_with(self.job, until='separation')
        with patch('vwa.state.mcp_runtime_tier.export_runtime', return_value=self.root), \
                patch('vwa.formats.project_convert_service.convert_project_file', return_value={'outputs': ['a']}) as convert:
            answer = self.call('convert_score_project', source='a.svp', target_format='ustx')
        self.assertFalse(answer['isError'], answer)
        convert.assert_called_once_with(self.exchange / 'a.svp', 'ustx', self.exchange)

    def test_tuning_and_chorus_delegate_with_new_outputs(self):
        from types import SimpleNamespace
        (self.job / 'style.vwastyle').write_bytes(b'fixture')
        recipe = {'document': {'payload': {'pitch': {'enabled': True}}}, 'sha256': 'r'}
        with (patch('vwa.formats.project_io.read_source', return_value=SimpleNamespace(sha256='score')),
              patch('vwa.tuning.preset_documents.freeze_recipe', return_value=recipe),
              patch('vwa.tuning.tuning_workflow.export_current_project', return_value=str(self.job / 'result.svp')) as export):
            answer = self.call('apply_tuning_style_and_export', source='a.svp', style='style.vwastyle',
                               output='result.svp', project='moon')
        self.assertFalse(answer['isError'], answer)
        self.assertEqual(export.call_args.args[2]['style_recipe'], recipe)
        self.assertEqual(read_project(self.job)['tuning']['active_project_path'], 'result.svp')

        current = SimpleNamespace(tracks=[SimpleNamespace(role='vocal')], score=SimpleNamespace(lanes=[1]),
                                  start=0, end=1)
        def save(path):
            path.write_bytes(b'chorus')
            return path
        with (patch('vwa.chorus.chorus_project.ChorusProject.open', return_value=current),
              patch('vwa.chorus.chorus_review_service.run_auto_tune_work', return_value=(current, [], {}, {}, {})) as run,
              patch('vwa.chorus.chorus_review_service.apply_auto_tune_result',
                    return_value=(SimpleNamespace(save=save), set(), 1, '已修正'))):
            answer = self.call('analyze_and_correct_chorus', source='origin.vwachorus', output='result.vwachorus',
                               project='moon', layer='pitch')
        self.assertFalse(answer['isError'], answer)
        self.assertEqual(run.call_args.kwargs['kind'], 'pitch')
        self.assertEqual((self.job / 'result.vwachorus').read_bytes(), b'chorus')

    def test_mixdown_guard_and_delivery_delegate(self):
        request = dict(instrumental_path='b.wav', vocals=[{'path': 'v.wav', 'solo': True}],
                       output_path='mix.wav')
        self.assertTrue(self.call('export_mixdown', request=request)['isError'])
        with patch('vwa.mixdown.mixdown_export.render_wav', return_value={'frames': 320}) as render:
            result = self.call('export_mixdown', request=request, project='moon', keep_audition=True)
        self.assertFalse(result['isError'], result)
        self.assertEqual(render.call_args.args[0]['vocals'][0]['path'], str(self.job / 'v.wav'))
        self.assertEqual(read_project(self.job)['mixdown']['last_export_path'], 'mix.wav')
        with patch('vwa.delivery.publication.build_pack', return_value=self.job / '交付发布包') as pack:
            result = self.call('package_delivery', project='moon')
        self.assertFalse(result['isError'], result)
        self.assertEqual(pack.call_args.args[0], self.job)
        self.assertEqual(read_project(self.job)['delivery']['last_pack_dir'], '交付发布包')
        with patch('vwa.app.operation_diagnostics.journal_for') as logs:
            logs.return_value.history.return_value = []
            result = self.call('get_diagnostics')
        self.assertFalse(result['isError'], result)


if __name__ == '__main__':
    unittest.main()
