"""Preparation snapshot, explicit style collection, and Quick handoff regressions."""

from copy import deepcopy
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(Path(__file__).resolve().parent)]

from tests.factories import prepared_reference
from vwa.analysis import vocal_analyzer
from vwa.app.common import atomic_json
from vwa.formats import project_exports
from vwa.state import task_contract
from vwa.tuning import style_presets, vocal_expression, vocal_timbre
from vwa.tuning.preset_documents import freeze_recipe
from vwa.tuning.style_patch import read_style_sources, reference_measurement

CHANNELS = ['pitch', 'loudness', 'tension', 'breathiness', 'voicing']


def export_fixture(job, *, short=False):
    job.mkdir()
    exports, audio_dir = job / 'exports', job / 'audio'
    exports.mkdir()
    audio_dir.mkdir()
    source, audio, project, pitch, frames = prepared_reference(audio_dir, wet=True)
    if short:
        project['tracks'][0]['mainGroup']['notes'][0]['duration'] = 1
        project['tracks'][0]['mainGroup']['notes'] = project['tracks'][0]['mainGroup']['notes'][:1]
        source.write_text(json.dumps(project), encoding='utf-8')
    base = exports / 'base'
    base.mkdir()
    source.replace(base / 'voices.svp')
    (exports / 'voices.svp').write_text(json.dumps(project), encoding='utf-8')
    (audio_dir / 'vocals.wav').write_bytes(audio.read_bytes())
    request = {'voice_mode': 'dual', 'language': 'zh', 'project_formats': ['svp'], 'audio_formats': [],
               'source_title': ' Fixture   lead ', 'singer_candidate': 'Singer'}
    atomic_json(job / 'request.json', request)
    atomic_json(job / 'status.json', {'state': 'done'})
    result = project_exports._project_report(
        job, request, [{'file': 'exports/voices.svp', 'base_output': 'exports/base/voices.svp'}],
        [{'voice': 'lead', 'notes': len(project['tracks'][0]['mainGroup']['notes'])}], None,
    )
    with patch.object(project_exports, 'export_projects', return_value=result), patch.object(
        vocal_analyzer, 'cached_rmvpe_pitch', return_value=pitch,
    ) as lookup, patch.object(vocal_timbre, 'feature_frames', return_value=(frames, {'f0_source': 'rmvpe'})):
        report = project_exports.export_job(job, request)
    if not short:
        assert lookup.call_args.args[0] == audio
    return report, project, pitch, frames


class PreparedStyleSnapshotTests(unittest.TestCase):
    def test_preparation_writes_portable_five_channel_snapshot(self):
        with TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            job = root / 'job'
            report, _project, _pitch, _frames = export_fixture(job)
            saved = json.loads((job / 'exports/report.json').read_text(encoding='utf-8'))
            self.assertEqual(saved, report)
            profile = task_contract.read_style_profile(job)
            self.assertEqual(report['style_profile']['channels'], CHANNELS)
            self.assertEqual(profile['suggested_name'], 'Fixture lead · Singer')
            self.assertEqual(profile['project_path'], 'exports/base/voices.svp')
            self.assertEqual(profile['audio_path'], 'audio/lead.wav')
            self.assertEqual(list(profile['evidence']), CHANNELS)
            self.assertTrue((job / 'temp/reference-features/lead.timbre.npz').is_file())
            self.assertFalse((root / 'user-presets').exists())
            self.assertFalse((job / 'user-presets').exists())
            (job / profile['audio_path']).unlink()
            self.assertEqual(task_contract.read_style_profile(job), {})

    def test_short_clip_and_separation_only_produce_skipped_reports(self):
        with TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            short = root / 'short'
            report, _, _, _ = export_fixture(short, short=True)
            self.assertEqual(report['style_profile'], {'status': 'skipped', 'reason': 'no_eligible_notes'})
            self.assertFalse((short / task_contract.STYLE_PROFILE_FILE).exists())
            separated = root / 'separated'
            separated.mkdir()
            report = project_exports.export_job(separated, {'language': 'zh', 'audio_formats': []})
            self.assertEqual(report['style_profile'], {'status': 'skipped', 'reason': 'no_reference_project'})
            self.assertEqual(task_contract.read_style_profile(separated), {})


def apply_to_different_svp(root, project, raw, channels):
    from vwa.tuning import tuning_workflow

    target = deepcopy(project)
    group = target['tracks'][0]['mainGroup']
    group['uuid'], group['name'] = 'target', 'Different singer'
    group['parameters'] = {}
    for note in group['notes']:
        note['pitch'] += 3
        note['onset'] += vocal_expression.SV_QUARTER
    path = root / 'target.svp'
    atomic_json(path, target)
    score = tuning_workflow.read_source(path).data
    styled, _ = style_presets.apply_style(
        score, 'none', recipe=freeze_recipe(raw), strength=1., track_indices=[0], pitch_enabled=True,
        density_mode='original',
    )
    params = styled['tracks'][0]['mainGroup']['parameters']
    for channel in channels:
        points = params['pitchDelta' if channel == 'pitch' else channel]['points']
        assert max(points[1::2]) > min(points[1::2]), channel
    return styled


HAS_PYSIDE6 = importlib.util.find_spec('PySide6') is not None


@unittest.skipUnless(HAS_PYSIDE6, 'PySide6 not installed')
class PreparedStyleQuickTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('VWA_TESTING', '1')
        os.environ.setdefault('BVWA_TESTING', '1')
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        os.environ.setdefault('QT_QUICK_BACKEND', 'software')
        if 'WINDIR' in os.environ:
            os.environ.setdefault('QT_QPA_FONTDIR', str(Path(os.environ['WINDIR']) / 'Fonts'))
        try:
            from PySide6.QtGui import QGuiApplication
        except ImportError as error:
            raise unittest.SkipTest(str(error)) from error
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def wait(self, predicate):
        from PySide6.QtTest import QTest

        deadline = monotonic() + 25
        while monotonic() < deadline:
            value = predicate()
            if value:
                return value
            QTest.qWait(10)
            sleep(.01)
        self.fail('Timed out waiting for the Quick workspace')

    def test_pages_save_jump_mix_and_apply(self):
        from PySide6.QtCore import QObject, QMetaObject, QtMsgType, QUrl, qInstallMessageHandler
        from PySide6.QtTest import QTest
        from tests.qt_harness import visual_items
        from vwa.app.operation_diagnostics import journal_for
        from vwa.ui.quick_app import create_workspace
        from vwa.ui.quick_tuning import QuickTuning
        from vwa.ui import quick_results

        with TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            scratch = Path(directory)
            job = scratch / 'job'
            report, project, pitch, frames = export_fixture(job)
            (scratch / 'packaging').mkdir()
            shutil.copyfile(ROOT / 'packaging/version.json', scratch / 'packaging/version.json')
            profile = task_contract.read_style_profile(job)
            warnings = []

            def log(mode, _context, message):
                if mode in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg):
                    warnings.append(message)

            tuning_init = QuickTuning.__init__

            def scratch_tuning(panel, parent, worker):
                tuning_init(panel, parent, worker, root=scratch)

            with patch('vwa.app.common.ROOT', scratch), patch.object(QuickTuning, '__init__', scratch_tuning), patch(
                'vwa.ui.quick_bridge.journal_for', return_value=journal_for(scratch),
            ), patch('vwa.state.task_store.job_directories', return_value=[job]), patch(
                'vwa.state.task_store.is_registered_job', side_effect=lambda path: Path(path) == job,
            ), patch(
                'vwa.ui.quick_song_workspace.job_directories', return_value=[job],
            ), patch.object(vocal_analyzer, 'cached_rmvpe_pitch', return_value=pitch), patch.object(
                vocal_timbre, 'feature_frames', return_value=(frames, {}),
            ):
                previous = qInstallMessageHandler(log)
                try:
                    engine, window, bridge, _ = create_workspace(
                        self.app, root=ROOT, viewport=(1200, 780), scale=100,
                    )
                    try:
                        def item(name, visible=False):
                            for node in window.findChildren(QObject, name):
                                if not visible or node.property('visible'):
                                    return node
                            if name.startswith(('styleFeature_', 'styleRefinePreparedSpan', 'styleSourceWeight_')):
                                workshop = window.findChild(QObject, 'tuningInlineDistillCard')
                                return next((node for node in visual_items(workshop, name)
                                             if not visible or node.property('visible')), None)

                        def click(name):
                            self.wait(lambda: item(name, visible=True)).clicked.emit()

                        bridge.navigate('results', skip_song_apply=True)
                        bridge.focus_song_task(str(job))
                        self.wait(lambda: bridge.taskStyleProfile['available'])
                        bridge.inspectTaskProgress(str(job))
                        # PageLoader is asynchronous; wait for the processing page and
                        # its style hint to mount before asserting/clicking it.
                        self.wait(lambda: bridge.route == 'processing' and not bridge.workBusy
                                  and item('shellLoader_processing', visible=True) is not None
                                  and item('preparationStyleHint', visible=True) is not None)
                        self.assertTrue(item('preparationStyleHint', visible=True))
                        self.assertEqual(bridge.preparationTask['styleProfile']['recipeId'], profile['recipe']['id'])
                        click('preparationSaveStyle')
                        self.wait(lambda: item('preparedStyleName', visible=True))
                        save_dialog = self.wait(lambda: next(
                            (node for node in window.findChildren(QObject, 'preparedStyleDialog')
                             if node.property('opened')), None,
                        ))
                        self.assertEqual(item('preparedStyleName', visible=True).property('text'), profile['suggested_name'])
                        self.assertTrue(item('preparedStyleTags', visible=True).property('text'))
                        self.assertTrue(bridge.taskStyleProfile['qualityNote'])
                        self.assertEqual(set(CHANNELS) - bridge.taskStyleProfile['summary'].keys(), set())
                        item('preparedStyleName', visible=True).setProperty('text', '  ')
                        click('preparedStyleSave')
                        self.assertFalse(bridge.preparedStyleAction)
                        item('preparedStyleName', visible=True).setProperty('text', 'Collected vocal')
                        item('preparedStyleTags', visible=True).setProperty('text', 'Favorite，Lead')
                        click('preparedStyleSave')
                        self.wait(lambda: bridge.preparedStyleAction and not bridge.preparedStyleAction['busy'])
                        self.assertTrue(bridge.preparedStyleAction['ok'], bridge.preparedStyleAction)
                        self.assertTrue(bridge.taskStyleProfile['saved'])
                        self.assertTrue(bridge.preparationStyleProfile['saved'])
                        self.wait(lambda: not save_dialog.property('opened'))
                        board = bridge.tuning.styleBoard
                        self.assertEqual(board.library.root.resolve(), scratch / 'user-presets')
                        identity = profile['recipe']['id']
                        saved = board.library.get_snapshot(identity, '1.0.0')
                        self.assertEqual(saved['document']['metadata']['tags'], ['Favorite', 'Lead'])
                        self.assertEqual(saved['document']['metadata']['name'], 'Collected vocal')
                        self.assertEqual(saved['document']['payload'], profile['recipe']['payload'])
                        self.assertEqual(reference_measurement(read_style_sources(saved['raw']))[0], profile['evidence'])
                        self.assertTrue(any(row['id'] == identity for row in board.boardLibrary))
                        self.assertTrue(any(row['id'] == identity + '@1.0.0' for row in bridge.tuning.studioStyles))
                        apply_to_different_svp(scratch, project, saved['raw'], CHANNELS)
                        bridge.navigate('results', skip_song_apply=True)
                        click('resultsPreparedStyle')
                        click('preparedStyleLibrary')
                        self.wait(lambda: bridge.tuningTab == 1 and item('tuningInlineDistillCard', visible=True))
                        self.assertEqual(bridge.route, 'tuning')
                        self.assertEqual(bridge.tuning.job, str(job))
                        self.assertEqual(bridge.tuning._display_source, str(job / profile['project_path']))
                        source = board._board_sources[0]
                        self.assertEqual(source['prepared']['span'], profile['span'])
                        self.assertEqual(source['prepared']['audio'], str(job / profile['audio_path']))
                        self.assertEqual(source['prepared']['cache'], str(job / 'temp/reference-features'))
                        self.assertTrue(item('inlineDistillName', visible=True))
                        # The source rows bind to the style board projection; with an
                        # asynchronous page/tab mount they can arrive one tick later.
                        self.wait(lambda: item('styleSourceWeight_0') is not None)
                        self.assertFalse(item('styleSourceWeight_0').property('visible'))
                        self.assertTrue(self.wait(lambda: item('styleBatchImportButton', visible=True)))
                        for feature in ('onset', 'connection', 'vibrato', 'release', *CHANNELS[1:]):
                            self.assertTrue(self.wait(lambda feature=feature:
                                                      item('styleFeature_' + feature, visible=True)), feature)
                        for channel in CHANNELS[2:]:
                            self.assertTrue(board.board['timbrePreview'][channel])
                        click('styleRefinePreparedSpan')
                        self.wait(lambda: item('styleAudioRangeDialog').property('opened'))
                        item('styleAudioRangeEnd').setProperty('text', '8.30')
                        click('styleConfirmAudioSpan')
                        self.wait(lambda: not board.worker.kind and board._board_sources[0]['prepared']['span'][1] == 8.3)
                        board.addBoardTemplate(board.boardTemplates[0]['id'])
                        self.wait(lambda: item('styleSourceWeight_0', visible=True) and item('styleSourceWeight_1', visible=True))
                        self.assertTrue(all(board.board['learnedCurves'][channel] for channel in CHANNELS))
                        board.editBoardText('name', 'Workshop mix')
                        click('inlineDistillSaveOnly')
                        self.wait(lambda: any(row['name'] == 'Workshop mix' for row in board.boardLibrary))
                        mix = next(row for row in board.boardLibrary if row['name'] == 'Workshop mix')
                        exported = board.library.get_snapshot(mix['id'], mix['version'])
                        self.assertEqual(set(reference_measurement(read_style_sources(exported['raw']))[0]), set(CHANNELS))
                        self.assertEqual({row['channel'] for row in exported['document']['payload']['controls']},
                                         set(CHANNELS[1:]))
                        bridge.setTuningTab(0)
                        click('tuningDetails')
                        click('tuningPreparedStyle')
                        self.wait(lambda: item('preparedStyleName', visible=True))
                        self.assertTrue(bridge.tuning.preparedStyleProfile['saved'])
                        self.assertEqual(quick_results.detail(job)['styleProfile']['channels'], report['style_profile']['channels'])

                        for dialog in window.findChildren(QObject, 'preparedStyleDialog'):
                            if dialog.property('opened'):
                                QMetaObject.invokeMethod(dialog, 'close')
                        external = scratch / 'external.svp'
                        shutil.copyfile(job / profile['project_path'], external)
                        bridge.tuning.chooseProject(QUrl.fromLocalFile(str(external)))
                        self.wait(lambda: bridge.tuning.view['source'] == str(external) and not bridge.tuning.worker.kind)
                        board.newBoardStyle()
                        bridge.tuning.setStudioReference(QUrl.fromLocalFile(str(job / profile['audio_path'])))
                        click('tuningPreparedStyle')
                        self.wait(lambda: item('tuningInlineDistillCard', visible=True) and bool(board.board['sources']) and not board.worker.kind)
                        self.assertEqual(board._board_sources[0]['recording']['project'], str(external))
                        self.assertTrue(item('styleRefinePreparedSpan', visible=True))
                    finally:
                        for dialog in window.findChildren(QObject, 'preparedStyleDialog'):
                            QMetaObject.invokeMethod(dialog, 'close')
                        QTest.qWait(150)
                        bridge.close()
                        window.hide()
                        engine.deleteLater()
                        self.app.processEvents()
                finally:
                    qInstallMessageHandler(previous)
            self.assertEqual(warnings, [])


if __name__ == '__main__':
    unittest.main()
