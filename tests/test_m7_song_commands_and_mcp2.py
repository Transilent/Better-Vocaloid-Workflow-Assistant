"""Exercise the durable song API and its stdio boundary with generated fixtures."""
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
        with self.assertRaises(FileExistsError):
            build_contact_sheet(video, output)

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
                     'audit_score', 'finalize_host_project'):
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


if __name__ == '__main__':
    unittest.main()
