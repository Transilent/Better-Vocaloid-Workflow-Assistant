"""Mcp contracts regression tests."""
from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(APP / 'src'), str(APP)]

import numpy as np
import soundfile as sf

from tests.factories import make_svp_project as project
from tests.factories import write_svp
from tests.factories import Q
from vwa.delivery.contact_sheet import build_contact_sheet
from vwa.formats.ustx_adapter import encode
from vwa.mcp import server
from vwa.mixdown.mixdown_ffmpeg import _ffmpeg_executable, MixdownError
from vwa.mixdown.mixdown_metrics_diff import analyze_audio_metrics, diff_audio_metrics
from vwa.state import song_commands as commands, song_ops_service as songs
from vwa.state.project_state import read_project, update_project


class SongTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.job = Path(temp.name) / 'song'
        update_project(self.job, {'title': 'Moon'})
        self.exports = self.job / 'exports'
        self.exports.mkdir()
        self.scope = server.Scope()
        self.scope.tier = 'desktop_full'
        jobs = patch.object(server.common, 'job_directories', return_value=[self.job])
        jobs.start()
        self.addCleanup(jobs.stop)

    def call(self, action, **args):
        writer = io.StringIO()
        message = dict(jsonrpc='2.0', id=1, method='tools/call', params=dict(
            name='song_ops', arguments=dict(project='song', action=action, args=args)))
        server.serve(self.scope, io.BytesIO(json.dumps(message).encode()), writer)
        return json.loads(writer.getvalue())['result']['structuredContent']

    def wav(self, name='lead.wav', level=.2, high=0., varying=False):
        t = np.arange(96000) / 48000
        x = level * np.sin(2 * np.pi * 220 * t)
        if varying:
            x *= .6 + .35 * np.sin(2 * np.pi * 2 * t)
        y = high * np.sin(2 * np.pi * 5000 * t)
        path = self.job / 'audio' / name
        path.parent.mkdir(exist_ok=True)
        sf.write(path, np.stack([x + y, x - y], axis=1), 48000, subtype='FLOAT')
        return path

    def test_commands(self):
        self.assertEqual(self.call('inspect_song')['next_steps'][0]['action_id'], 'run_preparation')
        checkpoint = self.call('checkpoint', label='base')
        self.assertEqual(self.call('list_checkpoints')['checkpoints'], [checkpoint])
        def change(doc):
            doc.update(title='Sun', extra=True)
        first = commands.commit_song_mutation(self.job, action='rename', actor='human', command_id='one',
                                              if_revision=0, mutate_fn=change)
        self.assertTrue((self.job / first['snapshot_file']).is_file())
        repeat = commands.commit_song_mutation(self.job, action='rename', actor='human', command_id='one',
                                               if_revision=0, mutate_fn=self.fail)
        self.assertTrue(repeat['idempotent_replay'])
        with self.assertRaises(commands.CommandIdReuseError):
            commands.commit_song_mutation(self.job, action='rename', actor='agent',
                                          command_id='one', mutate_fn=self.fail)
        conflict = self.call('undo_last', if_revision=0)
        self.assertEqual((conflict['code'], conflict['expected_revision'], conflict['actual_revision']),
                         ('revision_conflict', 0, 1))
        self.assertEqual(self.call('restore_checkpoint', checkpoint_id=checkpoint['checkpoint_id'],
                                   if_revision=1)['revision_after'], 2)
        self.assertNotIn('extra', read_project(self.job))
        self.assertEqual(self.call('undo_last', command_id='undo')['reverted_seq'], 2)
        self.assertTrue(self.call('undo_last', command_id='undo')['idempotent_replay'])
        self.assertEqual(read_project(self.job)['title'], 'Sun')
        self.call('undo_last')
        journal = self.call('get_journal', since_seq=2)
        self.assertEqual([r['status'] for r in journal['entries']], ['undone'] * 2)
        self.assertFalse(journal['can_undo'])
        self.assertEqual(read_project(self.job)['song_revision'], 4)
        self.assertEqual(read_project(self.job)['schema_version'], 4)

    def test_native_batch_and_replay(self):
        path = self.exports / 'song.svp'
        write_svp(path)
        original = path.read_bytes()
        view = self.call('inspect_tuning', anchor_limit=1)
        first = view['notes'][0]
        self.assertIn('pitch', first['editable_fields'])
        self.assertEqual(len(view['anchors']), 1)
        ops = [dict(op='transpose', note_id=first['note_id'], semitones=1),
               dict(op='set_anchors', placement_id=first['placement_id'], channel='loudness',
                    anchors=[[10, 1], [20, 2]])]
        request = dict(operations=ops, source_sha256=view['source_sha256'], command_id='batch-1')
        files = {f: f.read_bytes() for f in self.job.rglob('*') if f.is_file()}
        preview = self.call('preview_edits', **request)
        self.assertTrue(preview.get('ok'), preview)
        self.assertEqual(files, {f: f.read_bytes() for f in self.job.rglob('*') if f.is_file()})
        result = self.call('batch', **request)
        self.assertEqual(result.get('song_revision'), 1, result)
        self.assertNotEqual(path.read_bytes(), original)
        self.assertTrue(self.call('batch', **request)['idempotent_replay'])
        ops[0]['semitones'] = 2
        self.assertEqual(self.call('batch', **request)['code'], 'COMMAND_ID_REUSED')
        self.assertEqual(self.call('undo_last')['song_revision'], 2)
        self.assertEqual(path.read_bytes(), original)
        rejected = self.call('batch', operations=[ops[0], dict(op='delete', note_id='missing')])
        self.assertEqual(rejected['code'], 'AMBIGUOUS_TARGET')
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.call('edit_notes', ops=[ops[0]])['song_revision'], 3)

    def test_inspection(self):
        self.wav()
        self.assertEqual(self.call('inspect_song')['next_steps'][0]['action_id'], 'transcribe')
        data = project()
        data['tracks'][0]['mainGroup']['parameters']['loudness']['points'] = [
            v for i in range(100) for v in (i * Q // 50, i % 2)]
        write_svp(self.exports / 'song.svp', data)
        report = dict(outputs=[dict(file='exports/song.svp')], capability_negotiation={'svp': 'ok'},
                      expression_proposal={'svp': {'tracks': 1}})
        (self.exports / 'report.json').write_text(json.dumps(dict(projects=report)), encoding='utf-8')
        song = self.call('inspect_song')
        self.assertEqual(song['capability_negotiation'], report['capability_negotiation'])
        self.assertEqual(song['expression_proposal'], report['expression_proposal'])
        self.assertEqual(song['next_steps'][0]['action_id'], 'review_negotiation')
        view = self.call('inspect_tuning', track_index=0, start_s=.2, end_s=2, offset=1, limit=1)
        self.assertEqual(view['notes'][0]['pitch'], 64)
        self.assertIn('declared_vocal_modes', view['host_capabilities'])
        curve = next(c for c in view['curves'] if c['parameter'] == 'loudness')
        self.assertGreater(curve['point_count'], 32)
        self.assertLessEqual(len(curve['preview']), 32)
        self.assertTrue(curve['variation'])
        self.assertTrue(all(.2 <= p[0] <= 2 for p in curve['preview']))

    def test_ustx(self):
        source = self.exports / 'song.ustx'
        score = dict(ustx_version='0.10', resolution=480, tempos=[dict(position=0, bpm=120)],
                     time_signatures=[dict(bar_position=0, beat_per_bar=4, beat_unit=4)],
                     tracks=[dict(track_name='Lead', singer='A')],
                     voice_parts=[dict(track_no=0, position=480, duration=960,
                                       notes=[dict(position=0, duration=480, tone=60, lyric='la'),
                                              dict(position=480, duration=480, tone=62, lyric='lu')])])
        source.write_bytes(encode(score, b''))
        view = songs.inspect_tuning(self.job, start_s=1.1, end_s=1.4)
        self.assertEqual([n['pitch'] for n in view['notes']], [62])
        self.assertIn('declared_voice_colors', view['host_capabilities'])
        target = view['notes'][0]
        self.assertTrue(target['note_id'])
        result = self.call('edit_curves', timebase='native_ticks', operations=[
            dict(op='set_anchors', placement_id=target['placement_id'], channel='pitd',
                 anchors=[[480, 4], [600, 20]])])
        self.assertTrue(result.get('ok'), result)
        page = self.call('inspect_tuning', anchor_offset=1, anchor_limit=1)
        self.assertEqual(page['anchors'][0]['native_tick'], 600)
        self.call('undo_last')
        self.wav(varying=True)
        result = songs.apply_tuning(self.job, tension=False, voicing=False, breathiness=False)
        self.assertEqual(result['capability_negotiation']['format'], 'ustx')

    def test_vpr_controllers(self):
        from tests.factories import vpr_project as vocaloid_project
        from tests.factories import write_vpr_source as write_source
        data = vocaloid_project()
        data['tracks'] = data['tracks'][:2]
        write_source(self.exports / 'song.vpr', data)
        view = songs.inspect_tuning(self.job, track_index=1)
        self.assertTrue(view['curves'])
        result = self.call('edit_curves', timebase='native_ticks', operations=[
            dict(op='set_anchors', placement_id=view['notes'][0]['placement_id'], channel='DYN',
                 anchors=[[10, 65], [20, 70]])])
        self.assertTrue(result.get('ok'), result)
        self.call('undo_last')
        self.wav(varying=True)
        result = songs.apply_tuning(self.job, tension=False, voicing=False, breathiness=False)
        self.assertEqual(result['capability_negotiation']['format'], 'vpr')

    def test_reference_and_style(self):
        from vwa.tuning.preset_documents import encode_document
        from vwa.tuning.style_authoring import make_recipe
        write_svp(self.exports / 'song.svp')
        self.wav(varying=True)
        first = songs.apply_tuning(self.job, tension=False, voicing=False, breathiness=False, command_id='a')
        self.assertIn('loudness', first['capability_negotiation']['summary']['direct'])
        self.assertEqual(first['capability_negotiation']['format'], 'svp')
        self.assertTrue(Path(first['file']).is_file())
        self.assertTrue(songs.apply_tuning(self.job, tension=False, voicing=False, breathiness=False, command_id='a')['idempotent_replay'])
        style = self.job / 'test.vwastyle'
        style.write_bytes(encode_document(make_recipe('Shape', [[0., 0.], [1., 1.]])))
        second = songs.apply_tuning(self.job, mode='style', style_path=style)
        self.assertTrue(Path(second['file']).is_file())
        with self.assertRaises(FileExistsError):
            songs.apply_tuning(self.job, mode='preserve', output=second['file'])
        commands.undo_last_command(self.job)
        self.assertEqual(read_project(self.job)['tuning']['mode'], 'reference')
        self.assertEqual(songs.apply_tuning(self.job, mode='preserve')['revision_after'], 4)

    def test_metrics(self):
        dark = self.wav()
        bright = self.wav('bright.wav', .7, .4)
        diff = diff_audio_metrics(dark, bright, instrumental_path=dark, vocal_paths=[bright])
        self.assertFalse(diff['before']['clipping_risk'])
        self.assertTrue(diff['after']['clipping_risk'])
        self.assertGreater(diff['delta']['presence_3000_8000hz_db'], 10)
        self.assertGreater(diff['delta']['stereo_width_ratio'], .1)
        self.assertGreater(diff['delta']['integrated_lufs'], 5)
        self.assertGreater(diff['after']['vocal_to_instrumental_db'], 0)
        self.assertAlmostEqual(analyze_audio_metrics(dark)['peak_dbfs'], -13.9794, places=3)
        self.assertIn('响度', diff['summary_zh'])
        self.assertEqual(self.call('diff_mixdown', before_path=str(dark), after_path=str(bright))['delta'],
                         diff['delta'])

    def test_config_and_guard(self):
        self.wav()
        self.call('update_mixdown_and_render', render=False, track_updates={'lead': dict(offset_ms=30, solo=True)},
                  master_updates=dict(target_lufs=-16))
        mix = self.call('inspect_mixdown')['mixdown']
        self.assertEqual(mix['tracks'][0]['offset_seconds'], .03)
        self.assertEqual(mix['master']['target_lufs'], -16)
        self.assertEqual(self.call('update_mixdown_and_render')['code'], 'invalid_input')

    def test_racing_commit_discards_staged_audio(self):
        from concurrent.futures import ThreadPoolExecutor
        from shutil import copyfile
        source = self.wav()
        output = self.job / 'result.wav'

        def render(request):
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(songs.update_mixdown_and_render, self.job, render=False,
                            command_id='other').result(timeout=5)
            copyfile(source, request['output_path'])

        with patch('vwa.mixdown.mixdown_export.render_wav', side_effect=render) as renderer:
            conflict = self.call('update_mixdown_and_render', output_path=str(output), if_revision=0)
            self.assertEqual(conflict['code'], 'revision_conflict')
            self.assertFalse(output.exists())
            self.assertFalse(list(self.job.glob('.vwa-*.wav')))
            self.assertTrue(self.call('update_mixdown_and_render', render=False, command_id='other')['idempotent_replay'])
            reused = self.call('update_mixdown_and_render', command_id='other', render=True)
            self.assertEqual(reused['error_code'], 'COMMAND_ID_REUSED')
            self.assertEqual(renderer.call_count, 1)

    def ffmpeg(self):
        try:
            return str(_ffmpeg_executable())
        except MixdownError as exc:
            self.skipTest(str(exc))

    def test_render(self):
        self.ffmpeg()
        wav = self.wav()
        first = songs.update_mixdown_and_render(self.job, request=dict(vocals=[dict(path=str(wav))]))
        second = songs.update_mixdown_and_render(self.job, track_updates=[dict(gain_db=-5)])
        self.assertLess(second['metrics_diff']['delta']['peak_dbfs'], -4)
        self.assertEqual(self.call('inspect_song')['next_steps'][0]['action_id'], 'render_pv')
        commands.undo_last_command(self.job)
        self.assertEqual(songs.inspect_mixdown(self.job)['last_export_path'], first['output_path'])

    def test_contact(self):
        video, output = self.job / 'test.mp4', self.job / 'preview.png'
        video.touch()
        def fake(argv, **kwargs):
            if '-show_entries' in argv:
                return subprocess.CompletedProcess(argv, 0, '10')
            Path(argv[-1]).write_bytes(b'image')
            return subprocess.CompletedProcess(argv, 0)
        with patch('subprocess.run', side_effect=fake):
            result = build_contact_sheet(video, output, ffmpeg='ffmpeg', ffprobe='ffprobe')
            self.assertEqual(result['timestamps_s'][0], .5)
            self.assertAlmostEqual(result['timestamps_s'][-1], 9.5)
            # Wave U4 (DP-4): overwriting a distinct existing PNG succeeds atomically.
            overwritten = build_contact_sheet(video, output, ffmpeg='ffmpeg', ffprobe='ffprobe')
            self.assertEqual(overwritten['image_path'], str(output))
        # Bucket C: never overwrite the input video file itself.
        with self.assertRaises(FileExistsError):
            build_contact_sheet(video, video, ffmpeg='ffmpeg', ffprobe='ffprobe')

    def test_real_contact(self):
        ffmpeg = self.ffmpeg()
        video = self.job / 'test.mp4'
        subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'color=red:s=160x90:d=2',
                        '-c:v', 'mpeg4', str(video)], check=True)
        result = self.call('preview_contact_sheet', video_path='test.mp4', output_path='preview.png', tile_width=80)
        self.assertEqual(result['frame_count'], 6, result)
        self.assertTrue(Path(result['image_path']).read_bytes().startswith(b'\x89PNG'))

    def test_sandbox(self):
        actions = self.call('describe_capabilities')['actions']
        self.assertGreaterEqual(len(actions), 25)
        for name in ('compare_lyrics', 'inspect_phrases', 'arrange_phrase_styles',
                     'distill_style_card', 'inject_reference_to_score', 'diff_rendered_vocal',
                     'audit_score', 'audit_tone_alignment', 'rescue_tone_pitch', 'finalize_host_project'):
            self.assertIn(name, actions)
        for args in (dict(request=dict(vocals=[dict(path='../escape')])),
                     dict(track_updates={'lead': dict(path='../escape')}),
                     dict(request=dict(output_path='../escape.wav')), dict(vocal_paths=['../escape']),
                     dict(ffmpeg='../escape.exe'), dict(style_path='../escape'), dict(source='../escape'),
                     dict(reference_audio='../escape.wav'), dict(rendered_audio='../escape.wav'),
                     dict(output_json='../escape.json'),
                     dict(backing_audio='../escape.wav'), dict(package_dir='../escape_dir')):
            self.assertEqual(self.call('update_mixdown_and_render', render=False, **args)['code'], 'invalid_input')
        self.assertEqual(self.call('restore_checkpoint', checkpoint_id='../escape')['code'], 'invalid_input')
        outside = write_svp(self.job.parent / 'outside.svp')
        update_project(self.job, {'tuning': {'active_project_path': str(outside)}})
        self.assertEqual(self.call('inspect_tuning')['code'], 'invalid_input')

    def test_preparation(self):
        options = dict(voice_mode='single', expression_tier='full_reference', project_formats=['svp'],
                       partition_policy='preserve_unison', svp_version='sv2_native')
        params = dict(name='run_preparation', arguments=dict(source=str(self.wav()), **options))
        with patch('vwa.preparation.pipeline.create_job', return_value=self.job) as create, \
             patch('vwa.preparation.pipeline.run'):
            self.scope.exchange_root = self.job
            result = server.invoke(self.scope, params)
            self.assertFalse(result['isError'], result)
            for key in options:
                self.assertEqual(create.call_args.kwargs[key], options[key])
            params['arguments']['project_formats'] = [1]
            self.assertTrue(server.invoke(self.scope, params)['isError'])


import inspect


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
        self.assertEqual(len(actions['actions']), 28)
        self.assertIn('generate_harmony_track', server.WHITEBOX_ACTIONS)
        self.assertIn('audit_tone_alignment', server.WHITEBOX_ACTIONS)
        self.assertIn('rescue_tone_pitch', server.WHITEBOX_ACTIONS)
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


sys.path.insert(0, str(APP / 'src'))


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
        self.assertLessEqual(len(server.TOOLS), 12)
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
        required_tools = {'list_projects', 'run_preparation', 'convert_score_project',
                          'apply_tuning_style_and_export', 'analyze_and_correct_chorus',
                          'chorus_ops', 'export_mixdown', 'package_delivery', 'get_diagnostics', 'song_ops'}
        self.assertTrue(required_tools <= names, names)
        self.assertLessEqual(len(names), 12)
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
        # Sandbox hardening: reject directory/root escape, default init overwrite, existing render_clip output, malformed ops
        # Wave U1 (I-7): explicit overwrite=True is now allowed on init; default overwrite=False still refuses.
        for bad_call, expected_code in (
            (dict(source='.', action='get_changes'), 'invalid_input'),
            (dict(source='.', action='checkpoint', args={'label': 'escape'}), 'invalid_input'),
            (dict(source='demo.vwachorus', action='init', args={}), 'file_error'),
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


import os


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
        # Wave U1 (I-7): explicit VWA_DESKTOP_ROOT pointing to a valid desktop install enables FULL tier.
        with patch.dict(os.environ, VWA_DESKTOP_ROOT=str(self.root / 'absent')):
            self.assertEqual(tier.detect_runtime_tier(), tier.LIGHT)
        with patch.dict(os.environ, VWA_DESKTOP_ROOT=str(self.root)):
            self.assertEqual(tier.detect_runtime_tier(), tier.FULL)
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
