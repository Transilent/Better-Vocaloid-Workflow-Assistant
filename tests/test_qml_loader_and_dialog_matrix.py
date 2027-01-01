"""Load workspace pages and deferred controls in a real offscreen scene."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]
os.environ.update(QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software', VWA_TESTING='1', BVWA_TESTING='1')
try:
    from PySide6.QtCore import QCoreApplication, QEvent, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlExpression
    from PySide6.QtQuick import QQuickItem
    HAS_PYSIDE6 = True
except ImportError:
    HAS_PYSIDE6 = False

from tests.qt_harness import QmlHarness, capture_fatal_qml_warnings, pump


@unittest.skipUnless(HAS_PYSIDE6, 'PySide6 unavailable')
class LoaderMatrix(unittest.TestCase):
    def test_workspace(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        self.enterContext(patch.dict(os.environ, VWA_DATA_DIR=tmp, VWA_JOBS_DIR=str(Path(tmp) / 'jobs')))
        from vwa.ui.quick_app import create_workspace

        app = QGuiApplication.instance() or QGuiApplication([])
        fatal = self.enterContext(capture_fatal_qml_warnings())
        engine, window, controller, modes = create_workspace(app, root=ROOT, viewport=(1440, 900), scale=100)

        scene = QmlHarness(window, fatal)
        find, wait = scene.find, scene.wait
        bounds, separate = scene.bounds, scene.separate

        def loaded(name):
            loader = find(name)
            self.assertIsNotNone(loader, name)
            wait(lambda: loader.isVisible() and loader.property('item'), name)
            pump(app, 200)  # Allow the page reveal and layout polish to finish.
            bounds(loader)
            bounds(loader.property('item'))

        def check_inspector(prefix, canvas, panel):
            from PySide6.QtCore import Qt
            from PySide6.QtTest import QTest

            toggle = find(prefix + 'InspectorToggle')
            def click_toggle():
                QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, bounds(toggle).center().toPoint())
                pump(app, 250)

            pump(app, 150)
            if not toggle.property('selected'):
                click_toggle()
            separate(canvas, panel)
            width = bounds(find(canvas)).width()
            click_toggle()
            self.assertFalse(find(panel).isVisible())
            self.assertGreater(bounds(find(canvas)).width(), width)
            click_toggle()
            separate(canvas, panel)
            self.assertAlmostEqual(bounds(find(canvas)).width(), width, delta=1)
            click_toggle()
            if prefix == 'chorus':
                find('chorusPage').nextIssue()
            else:
                find('tuningDetails').clicked.emit()
            wait(lambda: find(panel).isVisible(), panel)

        def check_loaders():
            for item in window.findChildren(QQuickItem):
                if item.inherits('QQuickLoader'):
                    meta = item.metaObject()
                    enum = meta.property(meta.indexOfProperty('status')).enumerator()
                    status = QQmlExpression(engine.rootContext(), item, 'Number(status)')
                    self.assertNotEqual(status.evaluate()[0], enum.keyToValue('Error')[0], item.objectName())
                    self.assertFalse(status.hasError(), status.error().toString())

        try:
            for route in ('processing', 'tuning', 'chorus', 'audio_mixdown', 'video_mixdown',
                          'publishing', 'project_convert', 'results', 'components', 'updates'):
                with self.subTest(route=route):
                    controller.navigate(route, skip_song_apply=True)
                    self.assertEqual(controller.route, route)
                    loaded('shellLoader_' + route)
                    if route == 'processing':
                        separate('shellSongButton', 'shellFeedbackButton', 'shellSidebarFooter')
                        find('shellFeedbackButton').clicked.emit()
                        wait(lambda: find('feedbackDialog') and find('feedbackDialog').property('opened'), 'feedbackDialog')
                        with patch.object(controller.support, '_open_external_url') as feedback:
                            find('feedbackOpenWebDirect').clicked.emit()
                            feedback.assert_called_once()
                        controller.support.feedback.closeDialog()
                        wait(lambda: not find('feedbackDialog').property('opened'), 'feedbackDialog close')
                        find('shellSongButton').clicked.emit()
                        wait(lambda: find('shellSongPopover') and find('shellSongPopover').property('visible'), 'shellSongPopover')
                        find('songHubModeSwitch').activated.emit(1)
                        wait(lambda: find('songHubFilesScroll') and find('songHubFilesScroll').isVisible(), 'songHubFilesScroll')
                        bounds(find('songHubFilesScroll'))
                        find('shellSongPopover').close()
                        wait(lambda: not find('shellSongPopover').property('visible'), 'shellSongPopover close')
                    elif route == 'tuning':
                        from tests.factories import sample_svp_dict as _sample_svp_dict
                        path = Path(tmp) / 'matrix.svp'
                        path.write_text(json.dumps(_sample_svp_dict()), encoding='utf-8')
                        controller.tuning.chooseProject(QUrl.fromLocalFile(str(path)))
                        wait(lambda: find('tuningTimelineCanvas') and not controller.tuning.worker.kind, 'score')
                        check_inspector('tuning', 'tuningTimelineCanvas', 'tuningInspectorPanel')
                        find('tuningTabs').activated.emit(1)
                        wait(lambda: find('phraseSource') and find('phraseSource').isVisible(), 'arrangement')
                        pump(app, 100)
                        bounds(find('tuningPage').property('arrangement'))
                        separate('phraseSource', 'applyPhraseStyle', 'tuningHostCapabilityCard')
                        find('tuningTabs').activated.emit(0)
                        find('tuningLyricPanelOpen').clicked.emit()
                        wait(lambda: find('tuningLyricBatchDialog') and find('tuningLyricBatchDialog').isVisible(), 'lyrics')
                        pump(app, 100)
                        separate('tuningTimelineCanvas', 'tuningLyricBatchDialog')
                        separate('tuningLyricBatchText', 'tuningLyricIntent', 'tuningLyricBatchApply')
                        find('tuningLyricPanelClose').clicked.emit()
                    elif route == 'chorus':
                        from tests.factories import write_vocal_wav as _write_vocal_wav
                        from vwa.chorus.chorus_project import ChorusProject, Recording
                        clip = Path(tmp) / 'voice.wav'
                        _write_vocal_wav(clip)
                        controller.loaded_panel('chorus')._commit(ChorusProject.fresh().add((Recording.read(clip),)))
                        pump(app, 150)
                        bounds(find('chorusTimeline'))
                        separate('chorusRuler', 'chorusTrackViewport')
                        check_inspector('chorus', 'chorusTimeline', 'chorusInspector')
                        separate('chorusInspector', 'chorusTransport')
                    elif route == 'audio_mixdown':
                        separate('mixdownTrackDeck', 'mixdownFooter')
                    elif route == 'video_mixdown':
                        separate('deliveryVideoPanel', 'deliveryStagePanel')
                        separate('deliveryPvMode', 'deliveryAudioDrop')
                    elif route == 'publishing':
                        separate('publishingSummaryPanel', 'deliveryPublicationPanel')
                    elif route == 'updates':
                        wait(lambda: find('settingsPresetLibraryButton'), 'general tab')
                        separate('settingsTabs', 'settingsFormContent')
                        find('settingsPresetLibraryButton').clicked.emit()
                        wait(lambda: (
                            find('settingsPresetEntries')
                            and find('settingsPresetEntries').isVisible()
                            and find('settingsPresetEntries').property('width') > 0
                            and find('settingsPresetEntries').property('height') > 0
                        ), 'inline preset library')
                        self.assertEqual(controller.settingsTab, 'presets')
                        self.assertFalse(window.property('theme').property('hasActiveModal'))
                        bounds(find('settingsPresetEntries'))
                        controller.openSettingsTab('general')
                        controller.support.showDiagnostics()
                        wait(lambda: find('diagnosticsDialog') and find('diagnosticsDialog').property('opened'), 'diagnostics')
                        bounds(find('diagnosticsDialog'))
                        separate('diagnosticsScroll', 'refreshDiagnostics', 'closeDiagnostics')
                        find('diagnosticsDialog').close()
                    check_loaders()
        finally:
            window.hide()
            modes.close()
            controller.close()
            engine.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.assertEqual(fatal, [])


if __name__ == '__main__':
    unittest.main()
