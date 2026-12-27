"""Exercise the real phrase controller and dialog in Qt Quick."""
import os
from pathlib import Path
import tempfile
import unittest

from tests.qt_harness import has_qt6, make_tuning, wait_until


@unittest.skipUnless(has_qt6(), 'Requires Qt 6')
class HarmonyDialogTests(unittest.TestCase):
    def test_preview_generate_and_undo(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtCore import QObject, QUrl
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQml import QQmlComponent, QQmlEngine
        from PySide6.QtQuick import QQuickWindow

        from PySide6.QtQuickControls2 import QQuickStyle
        from vwa.ui.quick_icon_provider import VwaIconProvider

        QQuickStyle.setStyle('VwaControls')
        app = QGuiApplication.instance() or QGuiApplication([])
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            parent, lane, tuning = make_tuning(Path(tmp))
            tuning._display_source = str(tuning.project.snapshot.path)
            tuning.phrases.refresh()
            source = Path(__file__).resolve().parents[1]/'src'/'quick_ui'
            engine = QQmlEngine()
            engine.addImportPath(str(source))
            engine.addImageProvider('vwa-icon', VwaIconProvider(source.parents[1]))
            warnings = []
            engine.warnings.connect(lambda rows: warnings.extend(r.toString() for r in rows))
            component = QQmlComponent(engine)
            component.setData(b"""
                import QtQuick
                import QtQuick.Controls
                import VwaTheme
                ApplicationWindow {
                    id: window
                    required property QtObject tuning
                    visible: true
                    width: 960
                    height: 720
                    TuningHarmonyDialog {
                        id: dialog
                        theme: VwaTheme
                        controller: window.tuning
                        selectedCount: 1
                    }
                    Component.onCompleted: dialog.open()
                }
            """, QUrl.fromLocalFile(str(source/'HarmonySmoke.qml')))
            self.assertFalse(component.isError(), component.errorString())
            window = component.createWithInitialProperties({'tuning': tuning})
            self.assertIsInstance(window, QQuickWindow)
            try:
                dialog = window.findChild(QObject, 'tuningHarmonyDialog')
                wait_until(lambda: dialog.property('opened'), 3, 'dialog', fatal=warnings)
                preview = dialog.findChild(QObject, 'tuningHarmonyPreview')
                self.assertIn(' – ', preview.property('text'), warnings)
                initial = preview.property('text')
                mode = dialog.findChild(QObject, 'tuningHarmonyMode')
                mode.setProperty('currentIndex', 6)
                wait_until(lambda: preview.property('text') != initial, 2, 'live preview', fatal=warnings)
                button = dialog.findChild(QObject, 'tuningGenerateHarmonyButton')
                self.assertTrue(button.property('enabled'))
                button.clicked.emit()
                wait_until(lambda: not lane.kind, 10, 'generation', fatal=warnings)
                self.assertEqual(len(tuning.project.tracks), 2, tuning.message)
                self.assertEqual(tuning.project.tracks[tuning._active]['index'], 1)
                self.assertEqual(tuning.project.snapshot.score.tracks[-1].name, 'Harmony - chorus_double')
                tuning.undo()
                wait_until(lambda: not lane.kind, 10, 'undo', fatal=warnings)
                self.assertEqual(len(tuning.project.tracks), 1, tuning.message)
                self.assertEqual(warnings, [])
            finally:
                tuning.close()
                lane.close()
                window.close()
                window.deleteLater()
                app.processEvents()


if __name__ == '__main__':
    unittest.main()
