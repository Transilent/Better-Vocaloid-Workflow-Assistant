"""Inline style library navigation and Quick route parity."""
import importlib.util
import os
from pathlib import Path
import re
import sys
from time import monotonic
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
HAS_PYSIDE6 = importlib.util.find_spec('PySide6') is not None


class InlineStyleTests(unittest.TestCase):
    def test_registry_and_shell(self):
        from vwa.state.workspace_routes import ROUTE_SPECS, canonical_route, resolve_route

        qml = ROOT / 'src/quick_ui'
        shell = (qml / 'Main.qml').read_text('utf8')
        loaders = set(re.findall(r'PageLoader [{][^}]*route: "([a-z_]+)"', shell))
        self.assertEqual(loaders, {s.section for s in ROUTE_SPECS})
        self.assertEqual(canonical_route('tuning_workshop'), 'tuning')
        self.assertIn('tuning_workshop', resolve_route('tuning').aliases)
        self.assertFalse((qml / 'StyleWorkshop.qml').exists())
        manifest = (ROOT / 'packaging/portable-files.json').read_text('utf8')
        self.assertNotIn('StyleWorkshop.qml', manifest)
        self.assertIn('TuningInlineDistillCard.qml', manifest)
        for path in qml.rglob('*.qml'):
            self.assertNotIn('StyleWorkshop', path.read_text('utf8'), path)

    @unittest.skipUnless(HAS_PYSIDE6, 'PySide6 not installed')
    def test_cold_alias_launcher_and_empty_diff(self):
        from PySide6.QtCore import QObject, QUrl, qInstallMessageHandler
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtTest import QTest
        from vwa.ui.quick_app import create_workspace

        app = QGuiApplication.instance() or QGuiApplication([])
        warnings = []
        previous = qInstallMessageHandler(lambda k, c, msg: warnings.append(msg) if '.qml' in msg else None)
        self.addCleanup(qInstallMessageHandler, previous)
        engine, window, bridge, _ = create_workspace(app, root=ROOT, viewport=(1440, 900), scale=100)

        def item(name):
            return window.findChild(QObject, name)

        def wait(predicate):
            deadline = monotonic() + 15
            while not predicate() and monotonic() < deadline:
                QTest.qWait(20)
            self.assertTrue(predicate(), warnings[:5])

        try:
            bridge.navigate('tuning_workshop', skip_song_apply=True)
            self.assertEqual(bridge.route, 'tuning')
            name = 'tuningInlineDistillCard'
            wait(lambda: item(name) and item(name).isVisible())
            self.assertFalse(item('tuningPage').property('hasProject'))
            for action in (lambda: item('launcherStyleLibrary').clicked.emit(),
                           lambda: bridge.navigate('tuning_workshop'),
                           lambda: bridge.restore_shell('tuning_workshop', defer_song_apply=True)):
                item('tuningCloseInlineDistill').clicked.emit()
                wait(lambda: item('launcherStyleLibrary').isVisible())
                action()
                wait(lambda: item(name).isVisible())
                self.assertEqual(item('tuningPage').property('workspaceTab'), 1)
                self.assertFalse(item('tuningStyleCurvePreview').isVisible())
                self.assertFalse(item('inlineDistillSaveAndPick').isVisible())
                self.assertTrue(item('inlineDistillSaveOnly').isVisible())

            diff = bridge.tuning.phrases.renderDiff
            diff._report = {'phrases': [{'number': 1, 'issues': [1, 2], 'severity_score': 3},
                                        {'number': 2, 'issues': [1], 'severity_score': 90}]}
            self.assertEqual(diff.rankedPhrases[0]['number'], 2)
            with patch('vwa.ui.quick_render_diff.analyze_vocal_render_diff', return_value={'phrases': []}):
                diff.setReferenceAudio(QUrl.fromLocalFile(__file__))
                diff.setRenderedAudio(QUrl.fromLocalFile(__file__))
                self.assertTrue(diff.runDiff())
                wait(lambda: not diff.busy)
            self.assertFalse(diff.report)
            self.assertTrue(diff.notice)
            self.assertNotIn('100/100', diff.notice)
        finally:
            bridge.close()
            window.hide()
            engine.deleteLater()
            QTest.qWait(100)
        self.assertFalse(warnings, warnings[:5])


if __name__ == '__main__':
    unittest.main()
