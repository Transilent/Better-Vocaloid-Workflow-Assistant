"""Opt-in v4 acceptance on local recordings, scores and a historical song."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
from queue import Queue
import shutil
import subprocess
import sys
from threading import Thread
from time import monotonic
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf
from PySide6.QtCore import QCoreApplication, QEvent, QUrl
from PySide6.QtGui import QGuiApplication, QImageReader
from PySide6.QtTest import QTest

from vwa.app import common
from vwa.app.vwa_io import resilient_tempdir
from vwa.delivery import video_mixdown
from vwa.formats import project_convert_service as convert, project_io
from vwa.formats.score_ir import ScoreProject
from vwa.mixdown import mixdown_export
from vwa.mixdown.mixdown_realtime_service import MixdownRealtimeService
from vwa.state import legacy_reader, project_state
from vwa.tuning.preset_documents import freeze_recipe
from vwa.tuning.style_authoring import make_structure_recipe, structure_draft
from vwa.tuning.style_patch import StylePatch
from vwa.ui.quick_app import create_workspace
from vwa.ui.quick_tuning import QuickTuning
from vwa.ui.quick_work import WorkerLane

APP = Path(__file__).resolve().parents[1]


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def url(path):
    return QUrl.fromLocalFile(str(path))


def dry_mix(vocals, output):
    return {'vocals': vocals, 'output_path': str(output), 'instrumental_db': 0.,
            'eq_low_cut_hz': 0., 'eq_presence_db': 0., 'compression_strength': 0.,
            'reverb_mix': 0.}


def wait(predicate, describe, seconds=45):
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        if value := predicate():
            return value
        QTest.qWait(20)
    raise AssertionError(describe() if callable(describe) else describe)


@contextmanager
def mcp_client(exchange):
    """Line-delimited, correlated RPC against one real child process."""
    env = dict(os.environ, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1',
               APPDATA=str(exchange / 'appdata'), LOCALAPPDATA=str(exchange / 'localappdata'))
    command = [sys.executable, '-B', '-u', str(APP / 'src/vwa/mcp/server.py'), '--exchange-root', str(exchange)]
    log = exchange / 'mcp-stderr.log'
    with log.open('w+b') as stderr, subprocess.Popen(
        command, cwd=APP, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
    ) as process:
        replies = Queue()
        def read_replies():
            for line in process.stdout:
                replies.put(line)

        reader = Thread(target=read_replies, daemon=True)
        reader.start()
        counter = 0

        def rpc(method, params, *, notify=False):
            nonlocal counter
            counter += 1
            data = {'jsonrpc': '2.0', 'method': method, 'params': params}
            if not notify:
                data['id'] = counter
            process.stdin.write(json.dumps(data).encode() + b'\n')
            process.stdin.flush()
            if notify:
                return None
            reply = json.loads(replies.get(timeout=45))
            assert reply['id'] == counter and reply['jsonrpc'] == '2.0' and 'error' not in reply, reply
            return reply['result']

        def call(name, **arguments):
            result = rpc('tools/call', {'name': name, 'arguments': arguments})
            assert not result['isError'], result['structuredContent']
            assert json.loads(result['content'][0]['text']) == result['structuredContent']
            return result['structuredContent']

        try:
            assert rpc('initialize', {'protocolVersion': '2025-06-18'})['protocolVersion'] == '2025-06-18'
            rpc('notifications/initialized', {}, notify=True)
            yield call
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            reader.join(timeout=2)
        assert process.returncode == 0, log.read_bytes()[-1200:]


def local_files(root):
    """Never descend into Windows reparse points or source symlinks."""
    pending = [root]
    while pending:
        for item in pending.pop().iterdir():
            info = item.lstat()
            if item.is_symlink() or getattr(info, 'st_file_attributes', 0) & 1024:
                raise ValueError(f'Reparse point in a real fixture: {item.name}')
            if item.is_dir():
                pending.append(item)
            elif item.is_file():
                yield item


class RealMaterialE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert os.environ.get('VWA_TESTING') == '1' and APP.parent.name in ('sb', 'test-sandboxes'), APP
        cls.manifest = read_json(os.environ['VWA_TEST_REAL_MATERIAL_MANIFEST'])
        cls.runtime = Path(cls.manifest['runtime_root']).resolve(strict=True)
        cls.enterClassContext(patch.dict(os.environ, {'VWA_REALTIME_SILENT_PROBE': '1'}))
        cls.time = monotonic()
        cls.metrics = {}
        cls.originals = {}
        temporary = resilient_tempdir(APP / 'work', 'real-e2e-')
        cls.root = Path(temporary.__enter__())
        cls.addClassCleanup(temporary.__exit__, None, None, None)
        cls.ffmpeg = Path(common.load_config()['ffmpeg']).resolve(strict=True)

        cls.media = cls.root / 'inputs'
        cls.scores = [cls.copy(path, cls.media / f'score-{i}.svp') for i, path in enumerate(cls.manifest['scores'])]
        cls.sv2 = cls.copy(cls.manifest['sv2'], cls.media / 'real-sv2.svp')
        cls.version = cls.copy(cls.manifest['legacy_version'], cls.media / 'legacy-version.json')
        cls.voices = []
        for i, (path, start) in enumerate(cls.manifest['voices'].items(), 1):
            full = cls.copy(path, cls.media / f'raw-{i}.wav')
            with sf.SoundFile(full) as stream:
                rate = stream.samplerate
                stream.seek(round(start * rate))
                pcm = stream.read(8 * rate, dtype='float32')
            assert len(pcm) == 8 * rate and np.max(np.abs(pcm)) > .01, path
            excerpt = cls.media / f'voice-{i}.wav'
            sf.write(excerpt, pcm, rate, subtype='FLOAT')
            cls.voices.append(excerpt)
        assert len(cls.voices) == 5
        cls.legacy = cls.root / 'history' / 'old-song'
        original_job = Path(cls.manifest['legacy_job']).resolve(strict=True)
        for path in local_files(original_job):
            cls.copy(path, cls.legacy / path.relative_to(original_job))
        cls.app = QGuiApplication.instance() or QGuiApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.engine, cls.window, cls.bridge, cls.modes = create_workspace(cls.app, viewport=(1200, 760))
        cls.addClassCleanup(cls.close_workspace)

    @classmethod
    def copy(cls, source, destination):
        source = Path(source).resolve(strict=True)
        destination = Path(destination)
        assert destination.resolve().is_relative_to(APP) and source.is_file()
        assert not source.is_relative_to(APP), source
        destination.parent.mkdir(parents=True, exist_ok=True)
        digest = cls.originals.setdefault(source, common.file_hash(source))
        shutil.copy2(source, destination)
        assert common.file_hash(destination) == digest, source.name
        return destination

    @classmethod
    def close_workspace(cls):
        cls.modes.close()
        cls.bridge.close()
        cls.window.close()
        cls.engine.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    @classmethod
    def tearDownClass(cls):
        for source, digest in cls.originals.items():
            assert common.file_hash(source) == digest, f'Original fixture changed: {source.name}'
        report = {'scenarios': cls.metrics, 'seconds': round(monotonic() - cls.time, 3),
                  'protected_inputs': len(cls.originals), 'verified_original_sha256': True,
                  'verified_original_bytes': sum(p.stat().st_size for p in cls.originals)}
        path = APP / 'work/test-results/real-material.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    def run_ffmpeg(self, *args):
        result = subprocess.run([str(self.ffmpeg), '-nostdin', '-hide_banner', '-loglevel', 'error', *map(str, args)],
                                capture_output=True, timeout=35)
        self.assertEqual(result.returncode, 0, result.stderr[-1500:])
        return result.stdout

    def assert_audio(self, path):
        pcm, rate = sf.read(path, dtype='float32', always_2d=True)
        self.assertTrue(np.isfinite(pcm).all(), path.name)
        peak = float(np.max(np.abs(pcm)))
        self.assertGreater(peak, .005, path.name)
        self.assertLess(peak, 1.0, path.name)
        # Bound single-sample excursions as well as full-scale clipping.
        difference = float(np.max(np.abs(np.diff(pcm, axis=0))))
        self.assertLess(difference, .8, path.name)
        return {'rate': rate, 'channels': pcm.shape[1], 'frames': len(pcm),
                'sample_peak': peak, 'max_sample_jump': difference, 'nan_or_inf': 0, 'clipped_samples': 0}

    def test_01_legacy_song_upgrade_move_and_stage_recovery(self):
        job = self.legacy
        old = {path.relative_to(job): common.file_hash(path) for path in local_files(job)}
        records = legacy_reader.read_job(job)
        self.assertEqual(records['status']['state'], 'done')
        project = project_state.read_project(job)
        self.assertEqual(project['preparation']['processor'], records['status'])
        self.assertEqual({path.relative_to(job) for path in local_files(job)}, set(old))
        self.assertFalse((job / project_state.PROJECT_FILE).exists())
        score = job / 'exports/voices.svp'
        self.assertTrue(score.is_file())
        self.assertIn('exports/voices.svp', project['preparation']['projects'])
        # Pin real song assets in the v4 stages that have files, while preserving
        # idle stages for a history job that has never been mixed or delivered.
        stored = project_state.update_project(job, {'tuning': {'active_project_path': str(score)}})
        self.assertEqual(stored['tuning']['active_project_path'], 'exports/voices.svp')
        self.bridge.songs._set_job(job, persist=False)
        wait(lambda: self.bridge.songs.fileCount, 'song files before move')
        before = self.bridge.songs.pipeline
        old_id = self.bridge.songs.current['title']
        moved = self.root / 'relocated' / '带 空格的歌'
        moved.parent.mkdir()
        job.rename(moved)
        self.bridge.songs._set_job(moved, persist=False)
        wait(lambda: self.bridge.songs.fileCount, 'song files after move')
        self.assertEqual(self.bridge.songs.pipeline, before)
        self.assertEqual(self.bridge.songs.current['title'], old_id)
        self.assertEqual(set(before), {'preparation', 'tuning', 'chorus', 'mixdown', 'delivery'})
        self.assertEqual(before['preparation']['state'], 'ready')
        self.assertEqual(before['tuning']['state'], 'ready')
        self.assertTrue(all(before[k]['state'] == 'idle' for k in ('chorus', 'mixdown', 'delivery')))
        self.assertTrue(all(Path(row['path']).is_relative_to(moved) and Path(row['path']).exists()
                            for group in self.bridge.songs.files for row in group['files']))
        self.assertEqual(project_state.read_project(moved), stored)
        for name, digest in old.items():
            self.assertEqual(common.file_hash(moved / name), digest, str(name))
        self.bridge.songs._set_job(None, persist=False)
        self.metrics['legacy'] = {'on_disk_version': read_json(self.version)['version'],
                                  'legacy_request_version': records['request']['version'], 'files': len(old),
                                  'song_schema': 4, 'unchanged_legacy_files': len(old), 'pipeline': before}

    def test_02_score_ir_multiformat_and_native_extensions(self):
        metrics = []
        for source, count in zip(self.scores, (332, 336)):
            original_hash = common.file_hash(source)
            score = project_io.read_source(source).score
            self.assertIsInstance(score, ScoreProject)
            self.assertEqual([len(track.notes) for track in score.tracks if track.notes], [count])
            self.assertTrue(score.tracks[0].pitch_points)
            row = {}
            def run_format(fmt):
                output, = convert.convert_project_file(source, fmt, self.root / 'converted' / source.stem,
                    {'selected_tracks': [0], 'pitch_mode': 'keep', 'include_instrumental': False})['outputs']
                return fmt, output, convert.inspect_project_file(output['path'])

            with ThreadPoolExecutor(max_workers=3) as pool:
                results = list(pool.map(run_format, ('ustx', 'vpr', 'vsqx', 'mid')))
            for fmt, output, result in results:
                with self.subTest(song=source.name, fmt=fmt):
                    self.assertTrue(output['verified'], output)
                    self.assertEqual(output['outputNotes'], count, output)
                    self.assertEqual(sum(track['noteCount'] for track in result['tracks']), count)
                    if fmt != 'mid':
                        self.assertTrue(any(track.get('hasPitch') for track in result['tracks']), output)
                    row[fmt] = {'notes': count, 'has_pitch': any(track.get('hasPitch') for track in result['tracks'])}
            self.assertEqual(common.file_hash(source), original_hash)
            metrics.append(row)
        sv2 = project_io.read_source(self.sv2)
        self.assertGreater(len(sv2.data['library']), 0)
        score = sv2.score
        main_count = len(score.tracks[0].notes)
        self.assertGreater(sum(len(track.notes) for track in score.tracks), main_count)
        lead, = convert.convert_project_file(self.sv2, 'ustx', self.root / 'selected-lead',
            {'selected_tracks': [0], 'pitch_mode': 'keep', 'include_instrumental': False})['outputs']
        self.assertEqual(lead['outputNotes'], main_count)
        self.assertTrue(lead['verified'], lead)
        # Use the native save route so fields without equivalents in other
        # formats remain in the same document, including independent groups.
        from vwa.tuning.tuning_workflow import export_current_project
        target = self.media / 'sv2-roundtrip.svp'
        export_current_project(self.sv2, sv2.sha256, None,
                               target, dict.fromkeys(('loudness', 'tension', 'breathiness'), 1.))
        self.assertEqual(project_io.read_source(target).data, sv2.data)
        metrics.append({'sv2_version': sv2.data['version'], 'selected_lead_notes': main_count,
                        'native_structural_roundtrip': True,
                        'native_top_level_keys': len(sv2.data)})
        self.metrics['score_ir'] = metrics

    def test_03_vocal_only_preset_loop_and_loudness(self):
        self.bridge.navigate('audio_mixdown')
        mixer = self.bridge.mixdown
        mixer.chooseSource('vocal-1', url(self.voices[0]))
        mixer.selectMix('B')
        mixer.selectStudioTrack('vocal-1')
        self.assertFalse(mixer._state.instrumental()['path'])

        def fx():
            return next(row['fx'] for row in mixer.tracks if row['id'] == 'vocal-1')

        effects = {'compression': True, 'threshold': -26., 'ratio': 3.5, 'room': 'plate', 'wet': .30}
        for key, value in effects.items():
            mixer.setStudioTrack('vocal-1', key, value)
        saved_fx = fx()
        self.assertEqual({key: saved_fx[key] for key in effects}, effects)
        self.assertTrue(mixer.savePreset('Real-material track', False), mixer.view['message'])
        key = next(row['key'] for row in mixer.presets if row.get('label') == 'Real-material track')
        mixer.resetStudioTrack('vocal-1')
        reset = fx()
        self.assertNotEqual(reset, saved_fx)
        mixer.applyStudioPreset(key)
        self.assertEqual(fx(), saved_fx)
        self.assertTrue(mixer.undoPreset())
        self.assertEqual(fx(), reset)
        mixer.refresh_presets()
        mixer.applyStudioPreset(key)
        self.assertEqual(fx(), saved_fx)

        self.assertTrue(mixer.setPreviewRange(.25, 2.5))
        mixer.setLoop(True)
        self.assertEqual(mixer._preview_loop_range_ms(8000), (250, 2750))
        service = MixdownRealtimeService(self.root / 'resident-probe')
        try:
            self.assertTrue(service.start()['silent_probe'])
        finally:
            service.close(timeout=3)
        # Dispatch the production A/B worker with the controller's loop bounds.
        # Its render and metering do not require an opened WASAPI device.
        mixer._start_loudness_match()
        wait(lambda: mixer._match['status'] != 'measuring', lambda: str(mixer._match))
        match = mixer._match
        self.assertEqual(match['status'], 'ready', match)
        self.assertEqual((match['start_ms'], match['end_ms']), (250, 2750))
        self.assertTrue(all(np.isfinite(v) and v <= 0 for v in match['trim_db'].values()), match)
        self.assertAlmostEqual(*(match['lufs'][key] + match['trim_db'][key] for key in ('A', 'B')), delta=.1)

        folder = self.root / 'mixes'
        folder.mkdir()
        single = folder / 'one.wav'
        mixer.exportStudioMix(url(single), 24, False)
        wait(lambda: single.is_file() and not mixer._active_kind, lambda: str(mixer.view['message']))
        single_report = self.assert_audio(single)

        rows = [{'path': str(path), 'gain_db': -18., 'pan': (i - 2) / 10, 'offset_seconds': 0.}
                for i, path in enumerate(self.voices)]
        request = dry_mix(rows, folder / 'base.wav')
        base = mixdown_export.render_wav(request)
        goals = {}
        for target in (-14., -16.):
            mixer.setTargetLoudness(target)
            self.assertEqual(mixer.view['targetLufs'], target)
            output = folder / f'five-{abs(int(target))}.wav'
            gain = target - base['integrated_lufs']
            updated = [{**row, 'gain_db': row['gain_db'] + gain} for row in rows]
            report = mixdown_export.render_wav({**request, 'vocals': updated, 'output_path': str(output)})
            self.assertAlmostEqual(report['integrated_lufs'], target, delta=.8)
            goals[str(target)] = {**self.assert_audio(output), 'lufs': report['integrated_lufs'],
                                  'true_peak_dbtp': report['true_peak_dbtp']}
        self.metrics['mixdown'] = {'single': single_report, 'vocal_tracks': len(rows), 'track_fx_fields': len(saved_fx),
                                   'preview_loop_ms': [250, 2750], 'resident_worker_started': True,
                                   'wasapi_playback_verified': False, 'ab': match, 'targets': goals}

    def test_04_tuning_draft_and_real_syllable_handoff(self):
        source = self.scores[0]
        lane = WorkerLane(None, 'real-tuning-writer')
        editor = QuickTuning(None, lane)
        try:
            editor.chooseProject(url(source))
            wait(lambda: editor.project and not lane.kind, 'real SVP did not load')
            note = next(row for row in editor.project.notes.values()
                        if row['id'] in editor.project.pitch_layer.notes and
                        row['trackId'] == editor.view['activeTrack'] and row['end'] - row['start'] > .27)
            start, end = note['start'], note['end']
            a, b = start + .04, end - .04
            pitch = [[a, 24.], [b, -18.]]
            self.assertTrue(editor.editPitchStroke(note['id'], 'draw', pitch), editor.view['message'])
            self.assertTrue(editor.editPitchStroke(note['id'], 'erase', pitch), editor.view['message'])
            self.assertTrue(editor.editPitchStroke(note['id'], 'draw', pitch), editor.view['message'])
            for channel in ('loudness', 'tension', 'breathiness'):
                self.assertTrue(editor.paintExpression(channel, 'draw', [[a, .25], [b, .45]]), channel)
                self.assertTrue(editor.paintExpression(channel, 'erase', [[a, 0.], [b, 0.]]), channel)
                self.assertTrue(editor.paintExpression(channel, 'draw', [[a, .3], [b, .5]]), channel)
            draft = structure_draft('gentle')
            style = StylePatch.from_document(make_structure_recipe('Real phrase envelope', draft))
            style_file = self.root / 'real-style.vwastyle'
            style_file.write_text(json.dumps(style.to_dict(), ensure_ascii=False), encoding='utf-8')
            recipe = freeze_recipe(style_file.read_bytes())
            editor.use_workshop_style(recipe)
            wait(lambda: not editor._dirty, 'four strokes and style did not autosave')
            strokes = dict(editor.studioExpression)
            self.bridge.navigate('tuning')
            restored = self.bridge.tuning
            restored.chooseProject(url(source))
            wait(lambda: restored.view['draftReview'] and not restored.view['busy'], lambda: str(restored.view['message']))
            restored.resolveDraftRecovery(True)
            self.assertEqual(restored.studioExpression, strokes)
            self.assertTrue(restored.project.pitch_strokes)
            self.assertEqual(restored.studioStyle, recipe['document']['id'] + '@' + recipe['document']['version'])
            target = self.root / 'four-channel.svp'
            restored.exportStudioProject(url(target))
            wait(lambda: target.is_file() and not restored.view['busy'], lambda: str(restored.view['message']))
            edited = project_io.read_source(target).score
            original = project_io.read_source(source).score
            self.assertEqual(len(edited.tracks[0].notes), 332)
            for key in ('pitch_points', 'dynamics_points', 'tension_points', 'breathiness_points'):
                self.assertNotEqual(getattr(edited.tracks[0], key), getattr(original.tracks[0], key), key)
        finally:
            lane.close()
            editor.close()
        self.bridge.navigate('chorus')
        chorus = self.bridge.chorus
        chorus.importAudio('vocal', [url(path) for path in self.voices])
        wait(lambda: len(chorus.project.tracks) == 5 and not chorus.worker.kind, lambda: str(chorus.view['notice']))
        chorus.selectTrack(next(row.id for row in chorus.project.tracks if row.name == 'voice-5'))
        chorus.selectRange(.12, 3.0)
        chorus.setLyrics('track', 'そしたらね ふたりで', 'ja', True)
        chorus.setAlignmentEngine('tifa')
        # Only model resolution reads the pre-installed component. The worker
        # and its temporary audio/cache still belong to the isolated checkout.
        with patch.object(common, 'ROOT', self.runtime):
            chorus.analyzeGain()
            wait(lambda: not chorus.worker.kind, lambda: str(chorus.view['notice']))
        result = chorus.view['syllableGain']
        self.assertFalse(chorus.view['error'], chorus.view['notice'])
        self.assertGreaterEqual(len(result['rows']), 2, result)
        self.assertTrue(all(np.isfinite(row['level']) for row in result['rows']), result)
        first = next(i for i, row in enumerate(result['rows']) if row['limit'] > .5)
        chorus.setSyllableGain(first, .5)
        chorus.applySyllableGain()
        applied = chorus.view['syllableGain']['applied']
        self.assertGreater(applied, 0)
        handoffs = []
        chorus.mixdownHandoffReady.connect(handoffs.append)
        chorus.sendToMixdown(True, 'processed', False, False)
        payload = wait(lambda: handoffs and handoffs[0], lambda: str(chorus.view['notice']))
        self.assertEqual(self.bridge.route, 'audio_mixdown')
        paths = [Path(row['path']) for row in payload['vocals']]
        self.assertEqual(len(paths), 5)
        exported = [self.assert_audio(path) for path in paths]
        self.assertEqual(len({(row['rate'], row['frames']) for row in exported}), 1)
        received = {Path(row['path']) for row in self.bridge.mixdown.tracks
                    if row['id'].startswith('vocal-') and row['path']}
        self.assertEqual(received, set(paths))
        self.metrics['tuning_and_chorus'] = {'curve_channels': 4, 'draft_restored': True,
            'style_schema': style.to_dict()['schema_version'], 'notes': 332, 'syllables': len(result['rows']),
            'gain_edits': applied, 'aligner': chorus._syllable_route, 'handed_off_tracks': len(paths),
            'handoff_frames': exported[0]['frames'], 'handoff_peak': max(row['sample_peak'] for row in exported)}

    def test_05_stdio_mcp_and_real_delivery(self):
        (APP / 'jobs').mkdir(exist_ok=True)
        with resilient_tempdir(APP / 'jobs', 'mcp-real-') as directory:
            job = Path(directory)
            score = job / 'source.svp'
            vocal = job / 'voice.wav'
            shutil.copy2(self.scores[1], score)
            shutil.copy2(self.voices[0], vocal)
            project_state.update_project(job, {'title': '真实素材交付检查'})
            video = job / 'source.mp4'
            cover = job / 'cover.jpg'
            original = Path(self.manifest['legacy_job']).resolve()
            raw_video = self.copy(original / 'video/source.mp4', self.media / 'source-full.mp4')
            self.copy(original / 'cover.jpg', cover)
            self.run_ffmpeg('-i', raw_video, '-t', '5', '-map', '0:v:0', '-map', '0:a?', '-c', 'copy', video)

            def video_hash(path):
                return self.run_ffmpeg('-i', path, '-map', '0:v:0', '-c:v', 'copy', '-f', 'hash', '-hash', 'sha256', '-').decode().strip()

            with mcp_client(job) as rpc:
                rows = rpc('list_projects')['projects']
                self.assertIn(str(job), [row['project'] for row in rows])
                summary = rpc('list_projects', project=str(job))
                self.assertEqual(summary['title'], '真实素材交付检查')
                output, = rpc('convert_score_project', project=str(job), source=score.name,
                              target_format='ustx', output_dir='converted')['outputs']
                self.assertEqual(output['outputNotes'], 336)
                self.assertTrue(output['verified'])
                mix = rpc('export_mixdown', project=str(job), request=dry_mix(
                    [{'path': vocal.name, 'gain_db': 0., 'offset_seconds': 0.}], 'mixed.wav'))
                mix_path = Path(mix['output_path'])
                mix_metrics = self.assert_audio(mix_path)
                finished = job / 'delivery.mp4'
                video_result = video_mixdown.render(job, video, mix_path, finished, offset=0.)
                self.assertEqual(video_result['video_policy'], 'copy_full_video_replace_original_audio')
                self.assertEqual(video_hash(video), video_hash(finished))
                project_state.update_project(job, {'delivery': {'last_mp4_path': str(finished),
                    'mix_audio_path': str(mix_path), 'video_path': str(video), 'cover_path': str(cover),
                    'platform': 'bilibili', 'title': '真实素材交付检查', 'description': '歌声与视频交付验证',
                    'tags': ['翻唱'], 'ai_declaration': True}})
                result = Path(rpc('package_delivery', project=str(job))['directory'])
                new_summary = rpc('list_projects', project=str(job))
                self.assertEqual(new_summary['delivery']['last_pack_dir'], result.name)
            self.assertEqual(common.file_hash(result / finished.name), common.file_hash(finished))
            covers = {}
            for ratio, size in (('4-3', (1440, 1080)), ('16-9', (1920, 1080))):
                image = QImageReader(str(result / f'cover-bilibili-{ratio}.jpg')).read()
                self.assertFalse(image.isNull())
                self.assertEqual((image.width(), image.height()), size)
                covers[ratio] = size
            text = (result / '发布文案.txt').read_text(encoding='utf-8-sig')
            self.assertIn('本作品包含 AI 合成歌声。', text)
            self.metrics['mcp_delivery'] = {'stdio_requests': 6, 'tools': 4, 'notes': output['outputNotes'],
                'video_copy_policy': video_result['video_policy'], 'video_stream_sha256': video_hash(finished),
                'video_bytes': finished.stat().st_size, 'covers': covers, 'ai_declaration': True, 'mix': mix_metrics}


if __name__ == '__main__':
    unittest.main(verbosity=2)
