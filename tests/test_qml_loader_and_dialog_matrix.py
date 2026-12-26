"""Load workspace pages and deferred controls in a real offscreen scene."""
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from time import monotonic
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'tests')]
os.environ.update(QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software', VWA_TESTING='1', BVWA_TESTING='1')
try:
    from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPointF, QRectF, QUrl, qInstallMessageHandler
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlExpression
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtTest import QTest
    HAS_PYSIDE6 = True
except ImportError:
    HAS_PYSIDE6 = False

FATAL = re.compile(r'ReferenceError|TypeError|Binding loop|Unable to assign \[undefined\]|Cannot load|'
                   r'is not a type|is unavailable|Loader:|Cannot assign to non-existent property', re.I)


@unittest.skipUnless(HAS_PYSIDE6, 'PySide6 unavailable')
class LoaderMatrix(unittest.TestCase):
    def test_workspace(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        self.enterContext(patch.dict(os.environ, VWA_DATA_DIR=tmp, VWA_JOBS_DIR=str(Path(tmp) / 'jobs')))
        from vwa.ui.quick_app import create_workspace

        app = QGuiApplication.instance() or QGuiApplication([])
        fatal = []

        def capture(level, context, message):
            if '.qml' in message and FATAL.search(message):
                fatal.append(message)

        previous = qInstallMessageHandler(capture)
        self.addCleanup(qInstallMessageHandler, previous)
        engine, window, controller, modes = create_workspace(app, root=ROOT, viewport=(1440, 900), scale=100)

        def find(name):
            return window.findChild(QObject, name)

        def wait(predicate, label):
            deadline = monotonic() + 10
            while not predicate():
                self.assertFalse(fatal, fatal)
                if monotonic() >= deadline:
                    self.fail(f'Timed out waiting for {label}')
                QTest.qWait(15)

        def bounds(item):
            name = item.objectName() or item.metaObject().className()
            self.assertTrue(item.property('visible'), name)
            origin = (item.mapToScene(QPointF()) if isinstance(item, QQuickItem)
                      else QPointF(item.property('x'), item.property('y')))
            rect = QRectF(origin.x(), origin.y(), item.property('width'), item.property('height'))
            self.assertTrue(rect.isValid(), (name, rect))
            self.assertTrue(QRectF(-1, -1, window.width() + 2, window.height() + 2).contains(rect), (name, rect))
            return rect

        def separate(*names):
            checked = {}
            for name in names:
                wait(lambda: find(name) and find(name).property('visible'), name)
                rect = bounds(find(name))
                for other, previous_rect in checked.items():
                    self.assertFalse(rect.intersects(previous_rect), (name, rect, other, previous_rect))
                checked[name] = rect

        def loaded(name):
            loader = find(name)
            self.assertIsNotNone(loader, name)
            wait(lambda: loader.isVisible() and loader.property('item'), name)
            QTest.qWait(200)  # Allow the page reveal and layout polish to finish.
            bounds(loader)
            bounds(loader.property('item'))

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
                    loaded('shellLoader_' + ('video_mixdown' if route == 'publishing' else route))
                    if route == 'processing':
                        separate('shellSongButton', 'shellFeedbackButton', 'shellSidebarFooter')
                        with patch.object(controller.support, '_open_external_url') as feedback:
                            find('shellFeedbackButton').clicked.emit()
                            feedback.assert_called_once()
                        if not window.property('drawerDocked'):
                            find('shellDrawerButton').clicked.emit()
                        loaded('shellArtifactLoader')
                        separate('workspaceStage', 'shellArtifactDrawer')
                        bounds(find('artifactScroll'))
                        find('shellDrawerButton').clicked.emit()
                    elif route == 'tuning':
                        from test_wave4_3_piano_roll_ux import _sample_svp_dict
                        path = Path(tmp) / 'matrix.svp'
                        path.write_text(json.dumps(_sample_svp_dict()), encoding='utf-8')
                        controller.tuning.chooseProject(QUrl.fromLocalFile(str(path)))
                        wait(lambda: find('tuningTimelineCanvas') and not controller.tuning.worker.kind, 'score')
                        find('tuningTabs').activated.emit(1)
                        wait(lambda: find('phraseSource') and find('phraseSource').isVisible(), 'arrangement')
                        QTest.qWait(100)
                        bounds(find('tuningPage').property('arrangement'))
                        separate('phraseSource', 'applyPhraseStyle', 'tuningHostCapabilityCard')
                        find('tuningTabs').activated.emit(0)
                        find('tuningLyricPanelOpen').clicked.emit()
                        wait(lambda: find('tuningLyricBatchDialog') and find('tuningLyricBatchDialog').isVisible(), 'lyrics')
                        QTest.qWait(100)
                        separate('tuningTimelineCanvas', 'tuningLyricBatchDialog')
                        separate('tuningLyricBatchText', 'tuningLyricIntent', 'tuningLyricBatchApply')
                        find('tuningLyricPanelClose').clicked.emit()
                    elif route == 'chorus':
                        from test_chorus_user_journeys import _write_vocal_wav
                        from vwa.chorus.chorus_project import ChorusProject, Recording
                        clip = Path(tmp) / 'voice.wav'
                        _write_vocal_wav(clip)
                        controller.loaded_panel('chorus')._commit(ChorusProject.fresh().add((Recording.read(clip),)))
                        QTest.qWait(150)
                        bounds(find('chorusTimeline'))
                        separate('chorusRuler', 'chorusTrackViewport')
                    elif route == 'video_mixdown':
                        separate('deliveryVideoPanel', 'deliveryPublicationPanel')
                        separate('deliveryPvMode', 'deliveryAudioDrop')
                    elif route == 'updates':
                        separate('settingsTabs', 'settingsContentFlickable')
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
