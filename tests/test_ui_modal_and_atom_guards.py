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
ATOMS = ('UiG2Rect', 'UiText', 'UiPageHeader', 'UiBanner', 'UiDropZone', 'UiPopover',
         'UiFloatingDock', 'UiInspectorDrawer', 'WorkflowFormScaffold',
         'DawWorkspaceScaffold', 'MasterDetailScaffold')


def _find_matching_brace(text: str, start: int) -> int:
    depth = 0
    in_str = None
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        if in_str:
            if ch == '\\':
                i += 2
                continue
            if ch == in_str:
                in_str = None
        else:
            if ch in ('"', "'"):
                in_str = ch
            elif ch == '/' and i + 1 < n and text[i + 1] == '/':
                nl = text.find('\n', i)
                i = n if nl == -1 else nl
                continue
            elif ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0:
                    return i
        i += 1
    return n - 1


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

    def test_continuous_corner_contract(self):
        entries = json.loads((ROOT / 'packaging/portable-files.json').read_text(encoding='utf-8'))['entries']
        sources = {row['source'] for row in entries}
        for name in ('g2Corner.js', 'UiG2Rect.qml', 'UiActionButton.qml', 'UiGlyph.qml'):
            path = QML / 'core' / name
            self.assertTrue(path.is_file(), name)
            self.assertIn(path.relative_to(ROOT).as_posix(), sources)
        atom = (QML / 'core/UiG2Rect.qml').read_text(encoding='utf-8')
        for token in ('Shape.CurveRenderer', 'PathSvg', 'g2Corner.js'):
            self.assertIn(token, atom)
        self.assertIn('UiActionButton', (QML / 'UiButton.qml').read_text(encoding='utf-8'))
        for name in ('core/UiSurface', 'core/UiActionButton', 'core/UiTextField', 'core/UiTextArea', 'UiComboBox'):
            self.assertIn('UiG2Rect', (QML / f'{name}.qml').read_text(encoding='utf-8'), name)
        for path in (QML / 'core').iterdir():
            if path.suffix in ('.qml', '.js'):
                self.assertNotRegex(path.read_text(encoding='utf-8'), r"""import\s+["']\.\.(?:/|["'])""", path)
        theme = (QML / 'VwaTheme/VwaTheme.qml').read_text(encoding='utf-8')
        for tier, size in [('Sm', 6), ('Md', 10), ('Lg', 14), ('Xl', 18)]:
            self.assertIn(f'radius{tier}: Math.round({size} * scale)', theme)
        for path in QML.rglob('*.qml'):
            source = re.sub(r'//.*', '', path.read_text(encoding='utf-8'))
            for expr in re.findall(r'\bradius\s*:\s*([^;\n}]+)', source):
                # Exempt micro details and dimensions in conditions such as height <= 58.
                self.assertNotRegex(expr, r'(?:^|[?:,]\s*)(?:Math\.(?:round|min|max)\(\s*)?(?:[5-9]|\d{2,})\b',
                                    f'{path.name} uses a raw radius: {expr}')

    def test_pill_and_popup_layers(self):
        shader = (ROOT / 'tools/shaders/liquid_glass_pill.frag').read_text(encoding='utf-8')
        self.assertIn('float uStaticGlass;', shader)
        self.assertIn('sampleDispersed7(baseUv, dispUv)', shader)
        for path in QML.rglob('*.qml'):
            source = path.read_text(encoding='utf-8')
            if 'liquid_glass_pill.frag.qsb' in source:
                if path.name == 'UiSegmentedControl.qml':
                    mode = '1.0'
                elif path.name == 'ShellSidebar.qml':
                    mode = '0.55'
                else:
                    mode = '0.0'
                self.assertIn(f'property real uStaticGlass: {mode}', source, path)
        for name in ('UiComboBox', 'UiMenu', 'core/TextEditContextMenu'):
            source = (QML / f'{name}.qml').read_text(encoding='utf-8')
            self.assertIn('VwaTheme.matteMenu(', source)
            self.assertIn('? "elevated" : "glass"', source)
        sidebar = (QML / 'ShellSidebar.qml').read_text(encoding='utf-8')
        self.assertIn('active: sidebar.navLiquidActive', sidebar)
        self.assertIn('property real uStaticGlass: 0.55', sidebar)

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
        self.assertEqual(references.count('UiDialog {'), 0)
        self.assertEqual(references.count('UiInspectorDrawer {'), 1)
        self.assertNotRegex(references, r'UiDialog\s*\{\s*id:\s*clipRange')
        # Wave U4 modal demotion & visual declutter guards:
        #   - Blocking UiDialog count <= 18 across entire src/quick_ui/
        #   - Lightweight overlays demoted to UiPopover (>=12) and UiInspectorDrawer (>=9)
        #   - Zero nested UiCard / UiGroupedSection containers outside core/
        dialog_count = 0
        popover_count = 0
        drawer_count = 0
        nested_cards = []
        card_re = re.compile(r'\b(UiCard|UiGroupedSection)\s*\{')
        for path in sorted(QML.rglob('*.qml')):
            text = path.read_text(encoding='utf-8')
            if path != QML / 'UiDialog.qml':
                dialog_count += len(re.findall(r'(?<![\w.])UiDialog\s*\{', text))
            if path.parent.name != 'core':
                popover_count += len(re.findall(r'(?<![\w.])UiPopover\s*\{', text))
                drawer_count += len(re.findall(r'(?<![\w.])UiInspectorDrawer\s*\{', text))
                spans = []
                for match in card_re.finditer(text):
                    brace = text.find('{', match.start())
                    spans.append((match.start(), _find_matching_brace(text, brace), match.group(1)))
                for idx, (s1, e1, k1) in enumerate(spans):
                    for s2, e2, k2 in spans[idx + 1:]:
                        if s2 > s1 and e2 < e1:
                            nested_cards.append((path.relative_to(QML).as_posix(), k1, k2))
        self.assertLessEqual(dialog_count, 18, f'Blocking UiDialog budget exceeded: {dialog_count} > 18')
        self.assertGreaterEqual(popover_count, 12, f'Expected >=12 UiPopover demotions, got {popover_count}')
        self.assertGreaterEqual(drawer_count, 9, f'Expected >=9 UiInspectorDrawer demotions, got {drawer_count}')
        self.assertEqual(nested_cards, [], f'Nested UiCard/UiGroupedSection forbidden (Wave U4): {nested_cards}')
        for drawer_file in ('ShortcutSheetDialog.qml', 'DiagnosticsDialog.qml',
                            'TuningHarmonyDialog.qml', 'PreparationRecommendationDialog.qml'):
            self.assertIn('UiInspectorDrawer {', (QML / drawer_file).read_text(encoding='utf-8'), drawer_file)
        # Wave U3-U4 forensic audit regression guards (PM-052 / PM-053):
        mixdown_page = (QML / 'MixdownPage.qml').read_text(encoding='utf-8')
        self.assertNotIn('trackList.', mixdown_page, 'MixdownPage must scroll via trackDeck.scrollToEnd()')
        self.assertIn('trackDeck.scrollToEnd()', mixdown_page)
        results_page = (QML / 'ResultsPage.qml').read_text(encoding='utf-8')
        self.assertNotIn('color: page.theme.warningFill', results_page,
                         'resultsCleanupInlineError must not paint warning text on solid warningFill')
        for overlay_name in ('UiPopover.qml', 'UiInspectorDrawer.qml'):
            overlay_src = (QML / 'core' / overlay_name).read_text(encoding='utf-8')
            self.assertIn('VwaTheme.registerOverlay', overlay_src, overlay_name)
            self.assertIn('if (!_settled)', overlay_src, overlay_name)
            self.assertIn('implicitHeight: 1', overlay_src, overlay_name)
        drawer_src = (QML / 'core/UiInspectorDrawer.qml').read_text(encoding='utf-8')
        self.assertIn('sequence: "Esc"', drawer_src, 'UiInspectorDrawer must handle Escape while interactive: false')
        # Every DropArea in src/quick_ui/ must gate on !VwaTheme.hasActiveModal (PM-053).
        unguarded_drops = []
        for path in sorted(QML.rglob('*.qml')):
            text = path.read_text(encoding='utf-8')
            for match in re.finditer(r'\bDropArea\s*\{', text):
                brace = text.find('{', match.start())
                block = text[brace:_find_matching_brace(text, brace) + 1]
                if '!VwaTheme.hasActiveModal' not in block:
                    line = text[:match.start()].count('\n') + 1
                    unguarded_drops.append(f'{path.relative_to(QML).as_posix()}:{line}')
        self.assertEqual(unguarded_drops, [], f'DropArea missing !VwaTheme.hasActiveModal gate: {unguarded_drops}')
        shortcut_sheet = (QML / 'ShortcutSheetDialog.qml').read_text(encoding='utf-8')
        self.assertIn('closePolicy: recording ? Popup.NoAutoClose : Popup.CloseOnEscape', shortcut_sheet)
        master_detail = (QML / 'core/MasterDetailScaffold.qml').read_text(encoding='utf-8')
        self.assertIn('Layout.topMargin: scaffold.paneMargin', master_detail)
        self.assertIn('shellDockOccupiedHeight', master_detail)
        self.assertNotIn('anchors.bottomMargin: scaffold.theme.shellDockOccupiedHeight', master_detail)
        workflow_form = re.sub(r'//.*', '', (QML / 'core/WorkflowFormScaffold.qml').read_text(encoding='utf-8'))
        self.assertIn('workflowHeaderVeil', workflow_form)
        self.assertNotIn('Layout.bottomMargin: Math.max(scaffold.bottomClearance', workflow_form)
        self.assertNotIn('ShaderEffectSource', workflow_form)
        self.assertNotIn('MultiEffect', workflow_form)
        empty_launcher = (QML / 'TuningEmptyLauncher.qml').read_text(encoding='utf-8')
        self.assertIn('destination-out', empty_launcher)
        self.assertNotIn('rgba(14, 16, 21, 0.92)', empty_launcher)
        self.assertNotIn('emptyScroll.availableHeight', empty_launcher)
        toast_stack = (QML / 'UiToastStack.qml').read_text(encoding='utf-8')
        self.assertNotIn('blurSource: toastItem', toast_stack)
        activity_island = (QML / 'ShellActivityIsland.qml').read_text(encoding='utf-8')
        self.assertIn('keepBlurMounted: true', activity_island)
        self.assertIn('blurSource: island.backdropSource', activity_island)
        # PM-056: Keep PageLoader / Settings TabPane off Qt 6.10.3 QQmlIncubator (asynchronous: false).
        main_qml = (QML / 'Main.qml').read_text(encoding='utf-8')
        self.assertNotRegex(main_qml, r'component\s+PageLoader\s*:\s*Loader\s*\{[\s\S]*?\basynchronous\s*:\s*true\b')
        settings_page = (QML / 'SettingsPage.qml').read_text(encoding='utf-8')
        self.assertNotIn('asynchronous: true', settings_page)
        # PM-056: No core/*.qml may reference a root *.qml type that itself imports/uses core/.
        root_types = {p.stem for p in QML.glob('*.qml')}
        core_types = {p.stem for p in (QML / 'core').glob('*.qml')}
        root_using_core = {
            p.stem for p in QML.glob('*.qml')
            if any(re.search(rf'\b{ct}\b', p.read_text(encoding='utf-8')) for ct in core_types)
        }
        core_cycles = []
        for core_qml in sorted((QML / 'core').glob('*.qml')):
            core_src = re.sub(r'//.*', '', core_qml.read_text(encoding='utf-8'))
            for rt in sorted(root_types & root_using_core):
                if re.search(rf'\b{rt}\b', core_src):
                    core_cycles.append(f'core/{core_qml.name} <-> {rt}.qml')
        self.assertEqual(core_cycles, [], f'Circular core/<->root QML type cycles forbidden (PM-056): {core_cycles}')
        mixdown_inspector = (QML / 'MixdownInspectorPane.qml').read_text(encoding='utf-8')
        self.assertIn('id: eqScroll', mixdown_inspector)
        prep_page = (QML / 'PreparationPage.qml').read_text(encoding='utf-8')
        self.assertIn('readonly property bool locked: !!controller.workBusy', prep_page)
        prep_lyrics = (QML / 'PreparationLyricsSection.qml').read_text(encoding='utf-8')
        self.assertIn('function flushBacking()', prep_lyrics)
        vwa_theme = (QML / 'VwaTheme/VwaTheme.qml').read_text(encoding='utf-8')
        self.assertNotIn('"#0ea5e9"', vwa_theme)
        main = (QML / 'Main.qml').read_text(encoding='utf-8')
        self.assertIn('!VwaTheme.hasActiveOverlay', main)
        self.assertIn('VwaTheme.hasPageScopedModal', main)
        self.assertIn('pageScoped: false', main)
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
        self.assertIn('VwaTheme.registerOverlay', song_hub)
        self.assertIn('enabled: popup.currentTab === 0', song_hub)
        stage_peek = (QML / 'StagePeekPopover.qml').read_text(encoding='utf-8')
        self.assertIn('_closedAtMs', stage_peek)
        self.assertIn('onCompactChanged', stage_peek)
        self.assertIn('VwaTheme.registerOverlay', stage_peek)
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
            # Reference points from CNDY1390 geometry.ts for even and compressed corners.
            geometry = QQmlComponent(engine)
            geometry.setData(b'''import QtQuick
import "core/g2Corner.js" as G2
QtObject {
    function outline(w, h, r) { return G2.getSvgPath(w, h, r) }
}
''', QUrl.fromLocalFile(str(QML / 'GeometrySmoke.qml')))
            self.assertFalse(geometry.isError(), geometry.errorString())
            probe = geometry.create()
            self.assertEqual(probe.outline(0, 20, 4), '')
            self.assertEqual(probe.outline(40, 40, 80), 'M 20 0 A 20 20 0 1 1 20 40 A 20 20 0 1 1 20 0 Z')
            for size, prefix in (
                ((38, 38, 6), 'M 28 0 C 31.42221 0 33.080311 0 34.480668 0.580047'),
                ((21, 28, 9), 'M 11 0 C 12.134757 0 13.750166 0 15.509464 0.728725'),
                ((240, 26, 13), 'M 218.333333 0 C 225.748121 0 229.340674 0 232.37478 1.256768'),
            ):
                outline = probe.outline(*size)
                self.assertTrue(outline.startswith(prefix), outline)
                self.assertEqual(outline.count(' C '), 12)
                self.assertTrue(outline.endswith(' Z'))
            probe.deleteLater()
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

            menu_comp = QQmlComponent(engine)
            menu_comp.setData(b'''
import QtQuick
import "."
import "core"
Item {
    property bool glassHost: false
    readonly property bool menuGlass: menu.background.isGlassTier
    readonly property bool comboGlass: combo.popup.background.isGlassTier
    readonly property real menuAlpha: menu.background.resolvedFillColor.a
    readonly property bool flatButton: button.flatFinish
    UiMenu { id: menu }
    UiComboBox { id: combo }
    UiButton { id: button }
}
''', QUrl.fromLocalFile(str(QML / 'MenuLayerSmoke.qml')))
            self.assertFalse(menu_comp.isError(), menu_comp.errorString())
            host = menu_comp.create()
            self.assertIsNotNone(host)
            host.setParent(window)
            host.setParentItem(window.contentItem())
            self.assertTrue(host.property('menuGlass'))
            self.assertTrue(host.property('comboGlass'))
            host.setProperty('glassHost', True)
            self.assertTrue(host.property('flatButton'))
            self.assertFalse(host.property('menuGlass'))
            self.assertFalse(host.property('comboGlass'))
            self.assertEqual(host.property('menuAlpha'), 1)
            host.setProperty('glassHost', False)
            host.setVisible(False)

            # 1. Non-blocking UiInspectorDrawer (ShortcutSheetDialog) stays off the modal lock,
            #    registers on hasActiveOverlay, and closes cleanly via real Escape key (PM-053).
            window.showShortcutSheet(False)
            sheet = opened('shortcutSheetDialog')
            check_count(0)
            self.assertTrue(theme.property('hasActiveOverlay'))
            self.assertFalse(host.property('menuGlass'))
            self.assertFalse(host.property('comboGlass'))
            toast = find('uiToastStack')
            for preferred in (480, 520):
                sheet.setProperty('preferredWidth', preferred)
                pump(app, 50)
                self.assertEqual(theme.property('activeDrawerWidth'), sheet.property('width'))
                self.assertLess(toast.x() + toast.width(), sheet.property('x'))
            drawer_rejects = []
            sheet.rejected.connect(lambda: drawer_rejects.append(True))
            QTest.keyClick(window, Qt.Key_Escape)
            wait(lambda: not sheet.property('visible'), 'shortcut drawer closed by Escape')
            self.assertEqual(drawer_rejects, [True])
            self.assertEqual(theme.property('activeDrawerWidth'), 0)
            self.assertFalse(theme.property('hasActiveOverlay'))

            # 1a. SongHubPopover registers on hasActiveOverlay and does not type into hidden search on Files tab (PM-053).
            find('shellSongButton').clicked.emit()
            hub = opened('shellSongPopover')
            self.assertTrue(theme.property('hasActiveOverlay'))
            self.assertGreater(hub.property('x'), find('shellSidebar').width())
            self.assertGreater(hub.property('y'), find('shellTopBar').height())
            find('songHubModeSwitch').activated.emit(1)
            pump(app, 120)
            QTest.keyClick(window, Qt.Key_X)
            pump(app, 80)
            self.assertEqual(find('shellSongSearch').property('text'), '')
            hub.close()
            wait(lambda: not hub.property('visible'), 'song hub closed')
            self.assertFalse(theme.property('hasActiveOverlay'))

            # 1b. Passive Escape on UiPopover must emit rejected() and clear hasActiveOverlay (PM-052).
            pop_comp = QQmlComponent(engine)
            pop_comp.setData(b'''
import QtQuick
import "core"
UiPopover {
    objectName: "testEscPopover"
    width: 300
    title: "Esc Popover"
    contentItem: Item { implicitHeight: 60 }
}
''', QUrl.fromLocalFile(str(QML / 'PopoverEscSmoke.qml')))
            self.assertFalse(pop_comp.isError(), pop_comp.errorString())
            pop = pop_comp.create()
            self.assertIsNotNone(pop)
            pop.setParent(window)
            pop.setProperty('parent', window.contentItem())
            pop_rejects = []
            pop.rejected.connect(lambda: pop_rejects.append(True))
            pop.open()
            opened('testEscPopover')
            check_count(0)
            self.assertTrue(theme.property('hasActiveOverlay'))
            QTest.keyClick(window, Qt.Key_Escape)
            wait(lambda: not pop.property('visible'), 'popover escaped')
            self.assertEqual(pop_rejects, [True])
            self.assertFalse(theme.property('hasActiveOverlay'))
            pop.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

            # 2. Blocking page-scoped UiDialog enforces inlineError, primary actions, shortcut lock,
            #    route auto-dismiss, and destruction lock cleanup.
            modal_comp = QQmlComponent(engine)
            modal_comp.setData(b'''
import QtQuick
UiDialog {
    objectName: "testModalDialog"
    width: 360
    height: 220
    title: "Test Modal"
}
''', QUrl.fromLocalFile(str(QML / 'ModalLifecycleSmoke.qml')))
            self.assertFalse(modal_comp.isError(), modal_comp.errorString())
            modal = modal_comp.create()
            self.assertIsNotNone(modal)
            modal.setParent(window)
            modal.setProperty('parent', window.contentItem())
            modal.open()
            opened('testModalDialog')
            self.assertFalse(host.property('menuGlass'))
            self.assertFalse(host.property('comboGlass'))
            host.deleteLater()
            theme.registerModal(modal)
            check_count(1)
            modal.setProperty('primaryText', 'Apply')
            modal.setProperty('primaryEnabled', False)
            modal.setProperty('inlineError', 'Invalid value')
            error = modal.findChild(QObject, 'dialogInlineError')
            wait(lambda: error.property('visible') and error.property('height') > 0, 'inline error')
            self.assertEqual(error.property('text'), 'Invalid value')
            primary = modal.findChild(QObject, 'dialogPrimaryAction')
            self.assertFalse(primary.property('enabled'))
            modal.setProperty('primaryEnabled', True)
            triggers = []
            modal.primaryTriggered.connect(lambda: triggers.append(True))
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
            wait(lambda: not modal.property('visible'), 'route dismissed modal')
            self.assertEqual(modal.property('inlineError'), '')
            theme.unregisterModal(modal)
            check_count(0)
            # Re-open and destroy while open to verify destruction releases modal lock.
            modal.open()
            opened('testModalDialog')
            check_count(1)
            modal.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            wait(lambda: not theme.property('hasActiveModal'), 'destroyed dialog released lock')
            check_count(0)

            # 3. Unlocked keyboard shortcuts open SpotlightPalette (modal) & navigate routes.
            QTest.keyClick(window, Qt.Key_K, Qt.ControlModifier)
            spotlight = opened('shellSpotlight')
            check_count(1)
            spotlight.close()
            wait(lambda: not theme.property('hasActiveModal'), 'spotlight closed')
            QTest.keyClick(window, Qt.Key_1, Qt.AltModifier)
            wait(lambda: controller.route == 'processing', 'unlocked route shortcut')

            # 4. Non-blocking User Manual drawer hands off cleanly to blocking FeedbackDialog.
            for _ in range(2):
                window.openUserManual()
                opened('quickUserManualDialog')
                check_count(0)
                find('manualFeedbackButton').clicked.emit()
                opened('feedbackDialog')
                check_count(1)
                controller.support.feedback.closeDialog()
                wait(lambda: not theme.property('hasActiveModal'), 'feedback closed')
                check_count(0)
            self.assertEqual(counts, [1, 0] * 5)

            # 5. MixdownPage.add() scrolls via trackDeck.scrollToEnd() with zero ReferenceError (PM-052).
            controller.navigate('audio_mixdown', skip_song_apply=True)
            mix_loader = find('shellLoader_audio_mixdown')
            wait(lambda: mix_loader and mix_loader.isVisible() and mix_loader.property('item'), 'mixdown')
            pump(app, 150)
            mix_page = mix_loader.property('item')
            before_tracks = len(controller.mixdown.tracks)
            mix_page.add()
            pump(app, 200)
            self.assertGreater(len(controller.mixdown.tracks), before_tracks)

            # 6. Modal dialog (Spotlight) blocks page-local DropArea on ProjectConvertPage (PM-053).
            from PySide6.QtCore import QMimeData, QPoint
            from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent
            controller.navigate('project_convert', skip_song_apply=True)
            conv_loader = find('shellLoader_project_convert')
            wait(lambda: conv_loader and conv_loader.isVisible() and conv_loader.property('item'), 'project_convert')
            pump(app, 150)
            # Empty ProjectConvertPage must not display an empty floating glass dock pill:
            # when LibreSVIP runtime is available the dock & notice stay hidden; when absent
            # (e.g. headless CI without bundled runtime) the notice must show real text.
            conv_page = conv_loader.property('item')
            conv_view = conv_page.property('view') or {}
            conv_notice = find('convertFooterNotice')
            self.assertIsNotNone(conv_notice)
            if conv_view.get('runtimeAvailable'):
                self.assertFalse(conv_notice.isVisible())
            else:
                self.assertTrue(conv_notice.isVisible())
                self.assertTrue(bool(str(conv_notice.property('text') or '').strip()))
            QTest.keyClick(window, Qt.Key_K, Qt.ControlModifier)
            spot = opened('shellSpotlight')
            check_count(1)
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(str(Path(tmp) / 'blocked.svp'))])
            drag_ev = QDragEnterEvent(QPoint(420, 300), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
            app.sendEvent(window, drag_ev)
            self.assertFalse(drag_ev.isAccepted())
            app.sendEvent(window, QDragLeaveEvent())
            spot.close()
            wait(lambda: not theme.property('hasActiveModal'), 'spotlight closed after drag check')
            check_count(0)

            # 7. confirmExit() arms pendingExitConfirmation during page-scoped modal async fade-out (PM-053).
            theme.setProperty('reduceMotion', False)
            exit_modal = modal_comp.create()
            self.assertIsNotNone(exit_modal)
            exit_modal.setParent(window)
            exit_modal.setProperty('parent', window.contentItem())
            exit_modal.open()
            opened('testModalDialog')
            self.assertTrue(theme.property('hasPageScopedModal'))
            dummy_prompt = modal_comp.create()
            dummy_prompt.setParent(window)
            dummy_prompt.setProperty('parent', window.contentItem())
            window.confirmExit(dummy_prompt)
            self.assertTrue(bool(window.property('pendingExitConfirmation')) or bool(dummy_prompt.property('visible')))
            window.setProperty('pendingExitConfirmation', False)
            if dummy_prompt.property('visible'):
                dummy_prompt.close()
            wait(lambda: not theme.property('hasActiveModal'), 'exit handoff modals cleared')
            exit_modal.deleteLater()
            dummy_prompt.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            theme.setProperty('reduceMotion', True)

            # 8. Accent palette defaults to 'prism_frost' and switches cleanly to 'iris' at runtime.
            from vwa.app.vwa_config import normalize_appearance
            self.assertEqual(normalize_appearance({})['accent_palette'], 'prism_frost')
            self.assertEqual(normalize_appearance({'accent_palette': 'invalid'})['accent_palette'], 'prism_frost')
            self.assertEqual(normalize_appearance({'accent_palette': 'iris'})['accent_palette'], 'iris')
            self.assertEqual(theme.property('accentPalette'), 'prism_frost')
            self.assertTrue(bool(theme.property('prismFrost')))
            controller.support.setSetting('accent_palette', 'iris')
            pump(app, 80)
            self.assertEqual(theme.property('accentPalette'), 'iris')
            self.assertFalse(bool(theme.property('prismFrost')))
            controller.support.setSetting('accent_palette', 'prism_frost')
            pump(app, 80)
            self.assertEqual(theme.property('accentPalette'), 'prism_frost')
            self.assertTrue(bool(theme.property('prismFrost')))

            # 9. Unified bottom morphing Liquid Glass dock merges page docks & shell activities cleanly.
            island = find('shellActivityIsland')
            divider = find('shellMergedDockDivider')
            self.assertIsNotNone(island)
            self.assertIsNotNone(divider)
            controller.navigate('audio_mixdown', skip_song_apply=True)
            mix_loader = find('shellLoader_audio_mixdown')
            wait(lambda: mix_loader and mix_loader.isVisible() and mix_loader.property('item'), 'mixdown unified dock')
            pump(app, 120)
            self.assertTrue(bool(island.property('visible')))
            self.assertTrue(bool(island.property('hasPageDock')))
            self.assertFalse(bool(island.property('merged')))
            solo_h = float(island.height())
            controller._notice = '测试活动合并提示'
            controller.activityChanged.emit()
            wait(lambda: bool(island.property('merged')), 'mixdown merged dock')
            pump(app, 120)
            self.assertTrue(bool(divider.property('visible')))
            self.assertGreater(float(island.height()), solo_h + 20.0)
            self.assertGreater(float(theme.property('shellDockOccupiedHeight')), solo_h + 20.0)
            window.openUserManual()
            drawer = opened('quickUserManualDialog')
            self.assertLess(island.x() + island.width(), drawer.property('x'))
            self.assertLess(toast.x() + toast.width(), drawer.property('x'))
            drawer.close()
            wait(lambda: not theme.property('activeDrawerWidth'), 'drawer released dock space')
            controller.navigate('updates', skip_song_apply=True)
            wait(lambda: not bool(island.property('hasPageDock')), 'settings activity only')
            self.assertTrue(bool(island.property('visible')))
            self.assertTrue(bool(island.property('hasActivities')))
            self.assertFalse(bool(island.property('merged')))
            controller._notice = ''
            controller.activityChanged.emit()
            wait(lambda: not bool(island.property('visible')), 'settings hidden dock')
            self.assertEqual(float(theme.property('shellDockOccupiedHeight')), 0.0)

            # 10. Resetting audio output sessions emits Chorus changed signal to clear UI playing state.
            from unittest.mock import Mock
            controller.navigate('chorus', skip_song_apply=True)
            chorus_loader = find('shellLoader_chorus')
            wait(lambda: chorus_loader and chorus_loader.isVisible() and chorus_loader.property('item'), 'chorus audio reset')
            chorus_panel = controller.chorus
            chorus_panel._session = Mock()
            chorus_panel._intent = True
            chorus_panel.changed.emit()
            pump(app, 60)
            self.assertTrue(bool(controller.shellStatus.get('chorusPlaying')))
            controller.reset_audio_output_sessions()
            pump(app, 60)
            self.assertFalse(bool(chorus_panel._intent))
            self.assertFalse(bool(controller.shellStatus.get('chorusPlaying')))
        finally:
            window.hide()
            modes.close()
            controller.close()
            engine.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.assertEqual(fatal, [])


if __name__ == '__main__':
    unittest.main()
