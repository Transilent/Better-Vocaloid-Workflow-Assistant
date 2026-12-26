"""Preparation task, raw lyric and live navigation contracts."""
import json
import os
import shutil
from threading import Event
from zipfile import ZipFile
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]
from tests.factories import structural_note_fixture as fixture
from vwa.preparation import lyrics_sources, pipeline, preparation_commands as commands
from vwa.state import project_state, task_actions_service, task_contract


class PreparationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def score(self, fmt):
        kind = {'vsqx': 'vsqx4', 'vprx': 'vpr'}.get(fmt, fmt)
        source = fixture(self.root / f'input.{fmt}', kind, notes=[(480*i, 480, 60+i) for i in range(4)])
        if fmt == 'vprx':
            with ZipFile(source) as archive:
                data = json.loads(archive.read('Project/sequence.json'))
            data['version']['major'] = 7
            with ZipFile(source, 'w') as archive:
                archive.writestr('Project/sequence.json', json.dumps(data))
        return source

    def test_injection_arguments(self):
        draft = commands.PreparationDraft()
        self.assertFalse(draft.injecting)
        draft = draft.edit('preparation_mode', 'inject').edit('reference_mode', 'netease')
        for path in ('', 'missing.svp', 'input.mid', 'input.acep2'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                commands._job_arguments(draft.edit('score_path', path))
        protected = self.root / 'encrypted.acep'
        protected.write_bytes(b'ACEP2')
        with self.assertRaisesRegex(ValueError, 'ACEP2'):
            commands._job_arguments(draft.edit('score_path', str(protected)))
        for key in commands.workflow.REFERENCE_FLAGS:
            draft = draft.edit('injection_' + key, True)
        for fmt, timbre in [('svp', ['tension', 'breathiness', 'voicing']),
                            ('ustx', ['tension', 'breathiness', 'voicing']),
                            ('acep', ['tension', 'breathiness', 'falsetto']),
                            ('vpr', ['breathiness']), ('vprx', []), ('vsqx', ['breathiness'])]:
            with self.subTest(fmt=fmt), patch('vwa.analysis.expression_component.status', return_value={'ready': True}):
                selected = draft.edit('score_path', str(self.score(fmt)))
                args = commands._job_arguments(selected)
                self.assertFalse(args['recognize_lyrics'])
                self.assertEqual(args['project_formats'], [])
                self.assertEqual([s[0] for s in pipeline.planned_steps(args)[0]],
                                 ['metadata', 'download', 'audio', 'separation', 'exports'])
                flags = args['injection']['options']
                self.assertEqual({k for k, v in flags.items() if v},
                                 {'export_pitch', 'reference_dynamics', *('reference_' + k for k in timbre)})
                self.assertNotIn('score_path', commands.draft_settings_changes(selected)['quick_preparation']['options'])

    def test_injection_runner(self):
        import numpy as np
        try:
            import soundfile as sf
            import scipy.signal  # noqa: F401
        except ImportError:
            self.skipTest('Audio runtime unavailable')
        audio = self.root / 'vocal.wav'
        sf.write(audio, np.zeros((44100 * 3, 2)), 44100, subtype='FLOAT')
        source = self.score('svp')
        original = source.read_bytes()
        draft = commands.PreparationDraft(voice_mode='import').set_stem('lead', str(audio))
        draft = draft.edit('preparation_mode', 'inject').edit('score_path', str(source))
        pitch = np.r_[np.full(80, np.nan), np.repeat([63., 64., 65., 66.], 50) + .1]

        def run(job, **kwargs):
            pipeline.run(job)
            pipeline.run(job)
            return 0

        with (patch.object(pipeline, 'validate_job_root', return_value=self.root),
              patch.object(pipeline, 'validate_dependencies'),
              patch.object(pipeline, 'resolve_tools', return_value={'python': sys.executable, 'ffmpeg': sys.executable}),
              patch.object(pipeline, 'run_process', side_effect=lambda args, *_: shutil.copyfile(audio, args[-1])),
              patch.object(commands, 'run_process', side_effect=run),
              patch('vwa.preparation.score_vocal_injection.infer_pitch', return_value=(pitch, .01)) as infer,
              patch('vwa.tuning.vocal_expression.analyze', return_value={'points': [(0, 0), (1, 1), (3, 0)]})):
            result = task_actions_service.run_preparation(draft, None, False, Event(), lambda _: None)
        self.assertEqual(result['state'], 'done', result)
        self.assertEqual(infer.call_count, 1)
        job = Path(result['job'])
        output = job / 'exports/voices.svp'
        self.assertEqual(source.read_bytes(), original)
        notes = json.loads(original)['tracks'][0]['mainGroup']['notes']
        group = json.loads(output.read_text(encoding='utf8').rstrip(chr(0)))['tracks'][0]['mainGroup']
        self.assertEqual(group['notes'], notes)
        self.assertTrue(group['parameters']['pitchDelta']['points'])
        self.assertTrue(json.loads((job / 'injection_receipt.json').read_bytes())['notes_preserved_exact'])
        self.assertTrue(result['injection_receipt']['pitch_written'])
        self.assertEqual(result['injection_receipt']['direct'], ['loudness'])
        self.assertEqual(project_state.read_project(job)['preparation']['projects'], ['exports/voices.svp'])
        self.assertEqual(task_contract.handoff(job, verify=True), 'awaiting_tuning')
        self.assertEqual([d for d in self.root.iterdir() if d.is_dir()], [job])

    def test_lyrics_round_trip(self):
        raw = '你好，世界。！？；、\nHello,.!?'
        timed = '[00:01]' + raw.replace('\n', '\n[00:03]')
        source = self.root / 'song.wav'
        source.write_bytes(b'fixture')
        local = self.root / 'lyrics.lrc'
        local.write_text(timed, encoding='utf8')
        online = lyrics_sources.fetch('12345', reader=lambda *_: {'lrc': {'lyric': timed}})
        draft = commands.PreparationDraft(music_path=str(source)).edit('target', 'separation')
        draft = draft.apply_lyrics('lead', online, display_raw=True)
        draft = draft.apply_lyrics('backing', lyrics_sources.preparation_lrc(local), display_raw=True)
        self.assertEqual(draft.view['lyrics'], raw)
        self.assertEqual(draft.view['backing_lyrics'], raw)
        pasted = raw + '\n\nEncore!'
        draft = draft.edit('backing_lyrics', pasted)
        with patch.object(pipeline, 'validate_job_root', return_value=self.root):
            job = commands.create_from_draft(draft)
        request = json.loads((job / 'request.json').read_bytes())
        self.assertEqual(request['lyrics_raw'], raw)
        self.assertEqual(request['backing_lyrics_raw'], pasted)
        self.assertEqual(lyrics_sources.load_reference_lyrics(job).display_text, raw)
        self.assertEqual(lyrics_sources.load_reference_lyrics(job, voice='backing').display_text, pasted)

    def test_ace_falsetto_only(self):
        from vwa.preparation.score_vocal_injection import _measure

        report = {'parameters': {}, 'falsetto': {'points': [(0, 0), (1, .5)], 'status': 'detected'}}
        with patch('vwa.tuning.vocal_timbre.analyze', return_value=report) as analyze:
            result = _measure(self.root / 'vocal.wav', [(0, 1, 60)], .6,
                              {'reference_falsetto': True, 'reference_dynamics': False}, None, 'acep')
        self.assertTrue(analyze.call_args.kwargs['falsetto_only'])
        self.assertEqual(result['falsetto']['points'], [[0, 0], [1, .3]])

    def test_navigation_offscreen(self):
        os.environ.update(QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software')
        for path in (os.getenv('VWA_TEST_QT6_ROOT'), ROOT / 'runtime/qt6', ROOT.parent / 'preview/vwa/runtime/qt6'):
            if path and Path(path).is_dir():
                sys.path.append(str(path))
        try:
            from PySide6.QtCore import QObject, QUrl, qInstallMessageHandler
            from PySide6.QtGui import QGuiApplication
            from PySide6.QtTest import QTest
        except ImportError:
            self.skipTest('Qt 6 unavailable')
        from vwa.ui.quick_app import create_workspace

        app = QGuiApplication.instance() or QGuiApplication([])
        messages = []
        previous = qInstallMessageHandler(lambda kind, context, msg: messages.append(msg))
        try:
            engine, window, controller, _ = create_workspace(app, root=ROOT, viewport=(1440, 900), scale=100)
            try:
                controller.navigate('processing', skip_song_apply=True)
                for _ in range(100):
                    QTest.qWait(50)
                    page = window.findChild(QObject, 'preparationPage')
                    if page is not None:
                        break
                groups = window.property('navGroups').toVariant()
                tuning = next(row for row in groups[0]['pages'] if row['route'] == 'tuning')
                self.assertEqual(tuning['label'], controller.text('校对与快速调教'))
                self.assertEqual(tuning['short'], controller.text('校对'))
                self.assertIsNotNone(page, messages)
                for field, name in [('lyrics', 'preparationLeadLyrics'), ('backing_lyrics', 'preparationBackingLyrics')]:
                    controller.setPreparationField(field, 'One，two！\n三。')
                    QTest.qWait(120)
                    self.assertEqual(controller.preparation[field], 'One，two！\n三。')
                    self.assertEqual(page.findChild(QObject, name).property('text'), 'One，two！\n三。')
                mode = page.findChild(QObject, 'preparationMode')
                self.assertEqual(mode.property('currentIndex'), 0)
                mode.activated.emit(1)
                QTest.qWait(150)
                self.assertTrue(page.property('injecting'))
                self.assertFalse(page.findChild(QObject, 'preparationLyricSettings').property('visible'))
                controller.chooseInjectionScore(QUrl.fromLocalFile(str(self.score('vprx'))))
                pitch_control = page.findChild(QObject, 'preparationInjectionPitch')
                for _ in range(100):
                    QTest.qWait(50)
                    if pitch_control.property('visible'):
                        break
                self.assertTrue(page.property('hasParamFormat'), messages)
                self.assertEqual(controller.preparation['injection_controls'], ['dynamics'])
                self.assertTrue(pitch_control.property('visible'), messages)
                controller.state.preparation_task.update(state='done', job=str(self.root),
                    injection_receipt={'available': True, 'direct': ['loudness'], 'phrases': 2})
                controller.preparationTaskChanged.emit()
                QTest.qWait(150)
                self.assertTrue(page.findChild(QObject, 'preparationInjectionReceipt').property('visible'))
                mode.activated.emit(0)
                QTest.qWait(150)
                self.assertTrue(page.findChild(QObject, 'preparationLyricSettings').property('visible'))
            finally:
                window.close()
                QTest.qWait(100)
                del window, engine
        finally:
            qInstallMessageHandler(previous)
        self.assertFalse([msg for msg in messages if '.qml' in msg or 'QQml' in msg])


if __name__ == '__main__':
    unittest.main()
