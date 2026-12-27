"""Protect the shared Quick controls and exercise modal ownership in the shell."""
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from tests.qt_harness import QmlHarness, capture_fatal_qml_warnings, has_qt6, pump

ROOT = Path(__file__).resolve().parents[1]
QML = ROOT / 'src/quick_ui'
ATOMS = ('UiText', 'UiPageHeader', 'UiBanner', 'UiDropZone', 'UiPopover',
         'UiFloatingDock', 'UiInspectorDrawer', 'WorkflowFormScaffold',
         'DawWorkspaceScaffold', 'MasterDetailScaffold')


class ModalGuards(unittest.TestCase):
    def test_shared_controls(self):
        entries = json.loads((ROOT / 'packaging/portable-files.json').read_text(encoding='utf-8'))['entries']
        sources = {row['source'] for row in entries}
        for name in ATOMS:
            path = QML / 'core' / f'{name}.qml'
            self.assertTrue(path.is_file(), name)
            self.assertIn(path.relative_to(ROOT).as_posix(), sources)
        for path in [*QML.glob('core/*.qml'), QML / 'UiToastStack.qml']:
            self.assertNotIn('required property QtObject theme', path.read_text(encoding='utf-8'), path)

    def test_modal_ownership(self):
        for path in QML.rglob('*.qml'):
            text = path.read_text(encoding='utf-8')
            self.assertNotRegex(text, r'Overlay\.modal\s*:\s*Rectangle\s*\{[^}]*0\.82', path)
            if path != QML / 'UiDialog.qml':
                self.assertNotRegex(text, r'(?<![\w.])Dialog\s*\{', path)
                self.assertNotRegex(text, r'\bPopup\s*\{[^}]*\bmodal:\s*true', path)
            for shortcut in re.findall(r'\bShortcut\s*\{([^}]*)', text):
                self.assertIn('!VwaTheme.hasActiveModal', shortcut, path)
        library = (QML / 'SettingsPresetLibrary.qml').read_text(encoding='utf-8')
        self.assertNotIn('UiDialog', library)
        references = (QML / 'TuningStyleReferences.qml').read_text(encoding='utf-8')
        self.assertEqual(references.count('UiDialog {'), 1)
        self.assertNotRegex(references, r'UiDialog\s*\{\s*id:\s*clipRange')
        main = (QML / 'Main.qml').read_text(encoding='utf-8')
        self.assertRegex(main, r'userManualDialog\.openAfterClosed\(\(\) => .*openFeedbackDialog')
        # Wave U2 shell extraction & right-drawer retirement guards
        self.assertFalse((QML / 'core/ArtifactDrawer.qml').exists(), 'Legacy push ArtifactDrawer must stay removed')
        self.assertNotIn('shellDrawerButton', main)
        self.assertIn('shellBackdropProxy', main)
        self.assertLess(len(main.splitlines()), 1250, 'Main.qml shell decomposition budget exceeded')
        shell_parts = (
            'ShellAmbientBackdrop', 'ShellTopBar', 'ShellSidebar', 'SongHubPopover',
            'StagePeekPopover', 'SpotlightPalette', 'ShellActivityIsland', 'ShellExitDialogs',
        )
        entries = json.loads((ROOT / 'packaging/portable-files.json').read_text(encoding='utf-8'))['entries']
        sources = {row['source'] for row in entries}
        for name in shell_parts:
            path = QML / f'{name}.qml'
            self.assertTrue(path.is_file(), f'Missing extracted shell part: {name}')
            self.assertIn(path.relative_to(ROOT).as_posix(), sources)
        # Prevent page-nested UiDialog from binding backdropSource during async PageLoader incubation (PM-050).
        ui_dialog = (QML / 'UiDialog.qml').read_text(encoding='utf-8')
        self.assertNotIn('backdropSource', ui_dialog,
                         'UiDialog.qml must not bind VwaTheme.backdropSource directly (PM-050)')
        # Prevent QML circular directory type-loader cycles (core/ must never instantiate/inherit UiDialog).
        for core_qml in (QML / 'core').glob('*.qml'):
            self.assertNotIn('UiDialog', core_qml.read_text(encoding='utf-8'),
                             f'{core_qml.name} inside core/ must not depend on root UiDialog (Qt 6 async loader cycle risk)')
        # Wave U0-U2 audit regression guards:
        song_hub = (QML / 'SongHubPopover.qml').read_text(encoding='utf-8')
        self.assertIn('Popup.CloseOnPressOutside', song_hub)
        self.assertNotIn('CloseOnPressOutsideParent', song_hub)
        stage_peek = (QML / 'StagePeekPopover.qml').read_text(encoding='utf-8')
        self.assertIn('_closedAtMs', stage_peek)
        self.assertIn('onCompactChanged', stage_peek)
        exit_dialogs = (QML / 'ShellExitDialogs.qml').read_text(encoding='utf-8')
        self.assertGreaterEqual(exit_dialogs.count('onRejected:'), 3)
        floating_dock = (QML / 'core/UiFloatingDock.qml').read_text(encoding='utf-8')
        self.assertIn('property bool dockToParent: false', floating_dock)
        startup_cards = (QML / 'StartupCards.qml').read_text(encoding='utf-8')
        self.assertGreaterEqual(startup_cards.count('pageScoped: false'), 2)
        # Ensure dark-background text never uses dark warningInk (#1d1404) outside solid yellow fills.
        for prefix in ('Preparation', 'ProjectConvert', 'Results'):
            for path in QML.glob(f'{prefix}*.qml'):
                self.assertNotRegex(path.read_text(encoding='utf-8'), r'color\s*:\s*[^;\n]*\bwarningInk\b', path)

    def test_page_scaffolds(self):
        for name, limit, scaffold in (
            ('Preparation', 700, 'WorkflowFormScaffold'),
            ('Settings', 350, 'WorkflowFormScaffold'),
            ('ProjectConvert', 350, 'WorkflowFormScaffold'),
            ('Results', 500, 'MasterDetailScaffold'),
            ('Components', 450, 'MasterDetailScaffold'),
            ('Delivery', 500, 'MasterDetailScaffold'),
            ('Tuning', 600, 'DawWorkspaceScaffold'),
            ('Chorus', 550, 'DawWorkspaceScaffold'),
            ('Mixdown', 500, 'DawWorkspaceScaffold'),
        ):
            source = (QML / f'{name}Page.qml').read_text(encoding='utf-8')
            self.assertIn(scaffold + ' {', source, name)
            self.assertLessEqual(len(source.splitlines()), limit, name)
            if scaffold == 'DawWorkspaceScaffold':
                for part in ('Toolbar', 'InspectorPane'):
                    self.assertIn(f'{name}{part} {{', source)
                    self.assertTrue((QML / f'{name}{part}.qml').is_file())
                if name in ('Tuning', 'Chorus'):
                    toolbar = (QML / f'{name}Toolbar.qml').read_text(encoding='utf-8')
                    self.assertIn(f'objectName: "{name.lower()}InspectorToggle"', toolbar)
                    self.assertIn('property alias inspectorOpen: daw.inspectorOpen', source)
                if name in ('Chorus', 'Mixdown'):
                    self.assertIn(f'dockContent: {name}TransportDock {{', source)
        for part in ('RecommendationDialog', 'MediaSourceSection', 'OutputParamsSection',
                     'LyricsSection', 'AdvancedSection', 'ActionDock'):
            self.assertTrue((QML / f'Preparation{part}.qml').is_file())

    @unittest.skipUnless(has_qt6(), 'Requires Qt 6')
    def test_shell_modal_lifecycle(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        self.enterContext(patch.dict(os.environ, QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software',
                                     VWA_TESTING='1', BVWA_TESTING='1', VWA_DATA_DIR=tmp,
                                     VWA_JOBS_DIR=str(Path(tmp) / 'jobs')))
        from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPointF, Qt, QUrl
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQml import QQmlComponent
        from PySide6.QtTest import QTest
        from vwa.ui.quick_app import create_workspace

        app = QGuiApplication.instance() or QGuiApplication([])
        fatal = self.enterContext(capture_fatal_qml_warnings())
        engine, window, controller, modes = create_workspace(app, root=ROOT, viewport=(1440, 900), scale=100)
        scene = QmlHarness(window, fatal)
        find, wait = scene.find, scene.wait
        theme = window.property('theme')
        counts = []

        def check_count(expected):
            self.assertEqual(theme.property('activeModalCount'), expected)
            self.assertEqual(theme.property('hasActiveModal'), bool(expected))

        def opened(name):
            wait(lambda: find(name) and find(name).property('opened'), name)
            return find(name)

        try:
            atom_warnings = []
            def record_warnings(errors):
                atom_warnings.extend(error.toString() for error in errors)

            engine.warnings.connect(record_warnings)
            component = QQmlComponent(engine)
            component.setData(b'import QtQuick\nimport "core"\nItem {\n' +
                              b''.join(f'    {name} {{}}\n'.encode() for name in ATOMS) +
                              b'''    DawWorkspaceScaffold {
        width: 1000; height: 600
        toolbarContent: Item { implicitHeight: 40 }
        bannerContent: Item { implicitHeight: 24 }
        leftRailContent: Item {}
        canvasContent: Item {}
        rightInspectorContent: Item {}
        emptyOverlayContent: Item {}
        dockContent: Item { implicitWidth: 180; implicitHeight: 32 }
    }
}''', QUrl.fromLocalFile(str(QML / 'AtomSmoke.qml')))
            self.assertFalse(component.isError(), component.errorString())
            atoms = component.create()
            self.assertIsNotNone(atoms)
            engine.warnings.disconnect(record_warnings)
            self.assertEqual(atom_warnings, [])
            atoms.deleteLater()
            window.requestActivate()
            wait(window.isActive, 'active shell')
            pump(app, 250)
            check_count(0)
            theme.activeModalCountChanged.connect(lambda: counts.append(theme.property('activeModalCount')))
            window.showShortcutSheet(False)
            sheet = opened('shortcutSheetDialog')
            theme.registerModal(sheet)
            check_count(1)
            sheet.setProperty('primaryText', 'Apply')
            sheet.setProperty('primaryEnabled', False)
            sheet.setProperty('inlineError', 'Invalid value')
            error = sheet.findChild(QObject, 'dialogInlineError')
            wait(lambda: error.property('visible') and error.property('height') > 0, 'inline error')
            self.assertEqual(error.property('text'), 'Invalid value')
            primary = sheet.findChild(QObject, 'dialogPrimaryAction')
            self.assertFalse(primary.property('enabled'))
            sheet.setProperty('primaryEnabled', True)
            triggers = []
            sheet.primaryTriggered.connect(lambda: triggers.append(True))
            pump(app, 100)
            center = primary.mapToScene(QPointF(primary.width() / 2, primary.height() / 2))
            self.assertGreater(center.y(), error.mapToScene(QPointF(0, error.height())).y())
            QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, center.toPoint())
            self.assertEqual(triggers, [True])
            QTest.keyClick(window, Qt.Key_K, Qt.ControlModifier)
            QTest.keyClick(window, Qt.Key_2, Qt.AltModifier)
            pump(app, 200)
            self.assertIsNone(find('shellSpotlight'))
            self.assertEqual(controller.route, 'processing')
            controller.navigate('tuning', skip_song_apply=True)
            wait(lambda: not sheet.property('visible'), 'route dismissed sheet')
            self.assertEqual(sheet.property('inlineError'), '')
            theme.unregisterModal(sheet)
            check_count(0)
            QTest.keyClick(window, Qt.Key_K, Qt.ControlModifier)
            spotlight = opened('shellSpotlight')
            check_count(1)
            spotlight.close()
            wait(lambda: not theme.property('hasActiveModal'), 'spotlight closed')
            QTest.keyClick(window, Qt.Key_1, Qt.AltModifier)
            wait(lambda: controller.route == 'processing', 'unlocked route shortcut')
            for _ in range(2):
                window.openUserManual()
                opened('quickUserManualDialog')
                check_count(1)
                find('manualFeedbackButton').clicked.emit()
                opened('feedbackDialog')
                check_count(1)
                controller.support.feedback.closeDialog()
                wait(lambda: not theme.property('hasActiveModal'), 'feedback closed')
                check_count(0)
            window.showShortcutSheet(False)
            opened('shortcutSheetDialog')
            find('shellShortcutSheetLoader').setProperty('active', False)
            wait(lambda: not theme.property('hasActiveModal'), 'destroyed dialog released lock')
            check_count(0)
            self.assertEqual(counts, [1, 0] * 7)
        finally:
            window.hide()
            modes.close()
            controller.close()
            engine.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.assertEqual(fatal, [])


if __name__ == '__main__':
    unittest.main()
