"""Fixture-free D3 stdio, packaging and discovery regressions."""
import inspect
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT), str(ROOT / 'tests')]


class StdioContracts(unittest.TestCase):
    def setUp(self):
        from vwa.mcp import server
        from vwa.state.project_state import update_project
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.job = self.root / 'jobs/song'
        update_project(self.job, {'title': 'D3'})
        exchange = self.root / 'exchange'
        exchange.mkdir()
        self.scope = server.Scope(exchange, self.job.parent)
        self.scope.tier = 'desktop_full'

    def call(self, action, *, error=None, **args):
        from vwa.mcp import server
        request = dict(jsonrpc='2.0', id=1, method='tools/call', params=dict(
            name='song_ops', arguments=dict(project='song', action=action, args=args)))
        output = io.StringIO()
        server.serve(self.scope, io.BytesIO(json.dumps(request).encode()), output)
        result = json.loads(output.getvalue())['result']
        data = result['structuredContent']
        self.assertEqual(result['isError'], error is not None, data)
        self.assertEqual(data.get('code'), error, data)
        self.assertNotIn('Traceback', output.getvalue())
        return data

    def score(self):
        from tests.factories import pinyin_svp_dict as _pinyin_svp_dict
        path = self.job / '中文 空格.svp'
        path.write_text(json.dumps(_pinyin_svp_dict()), encoding='utf-8')
        return path

    def test_attachment_is_one_reversible_command(self):
        path = self.score()
        original = path.read_bytes()
        args = dict(source=path.name, attach_reference_lyrics='我恋爱的。\n所以我伸手。\n雨落整夜。',
                    command_id='attach', if_revision=0)
        first = self.call('inspect_phrases', **args)
        self.assertEqual(first['phrases'][0]['score_lyrics'], 'wo lian ai de')
        self.assertEqual(first['song_revision'], 1)
        self.assertTrue(self.call('inspect_phrases', **args)['idempotent_replay'])
        self.call('inspect_phrases', error='COMMAND_ID_REUSED', **dict(args, note='different'))
        self.call('inspect_phrases', error='revision_conflict', **dict(args, command_id='other'))
        self.assertEqual(path.read_bytes(), original)
        ref = self.job / 'lyrics/reference_lyrics.json'
        self.assertTrue(ref.is_file())
        self.call('undo_last', if_revision=1)
        self.assertFalse(ref.exists())

    def test_scoped_arguments_and_modes(self):
        for path in ('../escape', str(self.root / 'outside')):
            for key in ('source', 'reference_audio', 'rendered_audio', 'output_json', 'output_path',
                        'style_path', 'audio_path', 'output', 'source_audio', 'path', 'video_path'):
                with self.subTest(key=key), patch('vwa.state.song_whitebox_ops.inspect_phrases') as handler:
                    self.call('inspect_phrases', error='invalid_input', nested=[{'item': {key: path}}])
                    handler.assert_not_called()
            self.call('checkpoint', error='invalid_input', asset_paths=[path])
            self.call('restore_checkpoint', error='invalid_input', checkpoint_id=path)
            self.call('inject_reference_to_score', error='invalid_input', voice_sources={'lead': path})
            self.call('diff_mixdown', error='invalid_input', vocal_paths=[path])
            self.call('distill_style_card', error='invalid_input', name='x', _presets_root=path)
        existing = self.job / 'card.json'
        existing.write_bytes(b'keep')
        self.call('distill_style_card', error='file_error', name='x', output_json=existing.name)
        self.assertEqual(existing.read_bytes(), b'keep')
        assignments = [dict(phrase_index=i, source=m) for i, m in enumerate(('style', 'reference', 'blend'))]
        with patch('vwa.state.song_whitebox_ops.arrange_phrase_styles', return_value={}) as handler:
            self.call('arrange_phrase_styles', assignments=assignments)
            self.assertEqual(handler.call_args.kwargs['assignments'], assignments)

    def test_arrangement_mapping_and_rounding(self):
        from vwa.state.song_whitebox_ops import _overlay_non_overlapping
        base = dict(track_index=0, start=1.0001, end=5)
        rows = _overlay_non_overlapping([base], [dict(base, start=1.0004, end=2)])
        self.assertEqual(len(rows), 2)
        args = dict(source=self.score().name, default_style='gentle', command_id='arrange')
        receipt = self.call('arrange_phrase_styles', **args)
        self.assertTrue(receipt['capability_negotiation']['features']['loudness']['requested'])
        self.assertTrue(self.call('arrange_phrase_styles', **args)['idempotent_replay'])
        self.assertEqual(len(list((self.job / 'exports').glob('*.svp'))), 1)

    def test_low_confidence_never_publishes(self):
        def inject(source, *, output_path, receipt_path, **kwargs):
            output_path.write_bytes(b'staged')
            receipt_path.write_bytes(b'{}')
            return {'tracks': [{'confidence': .933}, {'confidence': .602}]}

        path = self.score()
        with patch('vwa.preparation.score_vocal_injection.inject_reference_vocal_to_score', inject):
            result = self.call('inject_reference_to_score', error='invalid_input', source=path.name,
                               audio_path='reference.wav', output='out.svp')
        self.assertIn('Low confidence', result['message'])
        self.assertFalse((self.job / 'out.svp').exists())
        self.assertFalse((self.job / 'out.injection_receipt.json').exists())
        self.assertFalse(list(self.job.glob('.vwa-*')))
        self.assertEqual(self.call('get_journal')['song_revision'], 0)

    def test_diff_suggestions_omit_continuation_markers(self):
        from types import SimpleNamespace

        import numpy as np

        from vwa.analysis import vocal_render_diff as critic
        pitches = iter([np.full(100, 60.), np.full(100, 60.45)])
        with patch.object(critic, '_load_mono_audio', return_value=(np.full(16000, .1), 16000)):
            report = critic.analyze_vocal_render_diff(
                'reference', 'rendered', phrases=[dict(start=0., end=1.)],
                notes=[dict(start=0., end=.5, lyric='wo'), dict(start=.5, end=1., lyric='-')],
                host_capabilities=SimpleNamespace(format='vsqx'), transpose_semitones=0,
                pitch_extractor=lambda _: (.01, next(pitches), np.ones(100, bool)))
        phrase = report['phrases'][0]
        self.assertAlmostEqual(phrase['pitch_bias_cents'], 45)
        advice = next(s['action_zh'] for s in phrase['suggestions'] if s['category'] == 'pitch')
        self.assertIn('PIT', advice)
        self.assertIn('wo(', advice)
        self.assertNotIn('-(', advice)

    def test_discovery_and_wheel(self):
        from tools import build_vwa_mcp_wheel
        from vwa.mcp import server
        from vwa.state import song_whitebox_ops
        self.assertIn(ROOT / 'src/vwa/app/runtime_deps.py', set(build_vwa_mcp_wheel.sources()))
        self.scope.tier = 'lightweight_score'
        actions = self.call('describe_capabilities')
        self.assertEqual(len(actions['actions']), 25)
        for action in actions['desktop_required_song_actions']:
            result = self.call(action, error='RUNTIME_REQUIRED')
            self.assertIn('Setup-AgentMCP.ps1 -Check', result['install_guidance'])
            self.assertTrue(result['never_auto_download'])
        hint = next(fields['args']['description'] for fn, _, fields, _ in server.TOOLS if fn is server.song_ops)
        for filename in ('llms.txt', 'skills/vwa-tuning/SKILL.md', 'packaging/vwa-mcp/README.md',
                         'docs/AgentMCP.zh-CN.md'):
            text = (ROOT / filename).read_text(encoding='utf-8')
            for action in server.SONG_ACTIONS:
                self.assertIn(action, text, filename)
            for action in server.WHITEBOX_ACTIONS:
                self.assertIn(action, hint)
                self.assertIn(action, text)
                for key in inspect.signature(getattr(song_whitebox_ops, action)).parameters:
                    if key != 'job' and not key.startswith('_'):
                        self.assertIn(key, text, filename)


if __name__ == '__main__':
    unittest.main()
