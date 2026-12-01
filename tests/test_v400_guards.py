"""VWA 4.0 UI release rules, from source through real Qt mounting."""

import re
import sys
import unicodedata
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
if str(APP / 'src') not in sys.path:
    sys.path.insert(0, str(APP / 'src'))
UI = APP / 'src' / 'quick_ui'

# Section 0.3. Short names in compact controls and diagnostic log details have
# separate contextual rules. Only creator-facing literals are scanned here.
BLACKLIST = (
    '人工登记', '登记产物', '取消登记', '解除登记', '重建文件清单', '刷新索引', '扫描清单',
    '上游依赖', '依赖审计树', '血缘关系', '会话', '共享草稿', '本地副本', '工作区快照',
    '保存新修订', '修订版本', '候选基线', '冻结预览', '解除冻结', '加密采样', '原始采样',
    '特征缓存', '声部路线', '音色校准', '任务回执', '执行回执', '运行库指纹', '推理后端',
    '识别歌词并写入 MIDI', '一键自动修音',
)
TECHNICAL_COPY = re.compile(r'\b(?:Manifest|ExecutionProvider|RuntimeError|OSError|Traceback)\b', re.I)
AUDIO_CONTROL = re.compile(
    r'试听|播放|playback|audition|proxy.?play|\b(?:play|pause|stop|headphones)\b|'
    r'togglePlay|transportRequested|onTransportRequested|tuning(?:Play|Pause|StopAudio)', re.I,
)
QML_TOKEN = re.compile(r'''//[^\r\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`''')
UNICODE_ESCAPE = re.compile(r'\\u(?:\{([0-9a-fA-F]{1,6})\}|([0-9a-fA-F]{4}))|\\x([0-9a-fA-F]{2})')


def literals(source):
    for token in QML_TOKEN.finditer(source):
        if not token[0].startswith('/'):
            message = UNICODE_ESCAPE.sub(lambda m: chr(min(int(next(v for v in m.groups() if v), 16), 0x10FFFF)),
                                         token[0][1:-1])
            yield source.count('\n', 0, token.start()) + 1, message


def blank(match):
    return re.sub(r'[^\r\n]', ' ', match[0])


def qml_edges(path, sources):
    source = sources[path]
    namespaces = {'': [path.parent]}
    for folder, alias in re.findall(r'^\s*import\s+"([^"]+)"(?:\s+as\s+(\w+))?', source, re.M):
        namespaces.setdefault(alias, []).append((path.parent / folder).resolve())
    code = QML_TOKEN.sub(blank, source)
    edges = set()
    for alias, kind in re.findall(r'\b(?:(\w+)\.)?([A-Z]\w*)\s*\{', code):
        for folder in namespaces.get(alias, ()):
            target = folder / (kind + '.qml')
            if target in sources:
                edges.add(target)
                break
    for _, value in literals(source):
        if value.endswith('.qml') and (target := (path.parent / value).resolve()) in sources:
            edges.add(target)
    return edges


def fake_icon(char):
    return char not in '♯♭−' and ord(char) > 127 and (
        unicodedata.category(char) in {'So', 'Sk', 'Sm', 'Cs'} or char in '\ufe0e\ufe0f\u20e3'
    )


class StaticGuards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sources = {path: path.read_text(encoding='utf-8') for path in UI.rglob('*.qml')}
        assert cls.sources, 'Missing QML source tree'

    def test_creator_copy_follows_section_03(self):
        errors = []
        for path, source in self.sources.items():
            for line, value in literals(source):
                if (any(term in value for term in BLACKLIST) or TECHNICAL_COPY.search(value)
                        or value.strip() in {'导出', '预设'}):
                    errors.append(f'{path.relative_to(UI)}:{line}: {value}')
        main = self.sources[UI / 'Main.qml']
        for route, label in (('tuning', '虚拟歌手调音'), ('chorus', '人声修音')):
            self.assertRegex(main, rf'route:\s*"{route}"\s*,\s*label:\s*window\.t\("{label}"\)')
        self.assertFalse(errors, '\n'.join(errors))

    def test_virtual_singer_copy_keeps_only_the_external_legacy_alias(self):
        retired = '歌姬'
        parser = APP / 'src/vwa/preparation/pipeline.py'
        legacy_line = r'lead = re.search(r"(?im)^\s*(?:歌|演唱|主唱|虚拟歌手|歌手|歌姬|vocal)\s*[:：]\s*(.+)$", description)'
        sources = (*self.sources, *(APP / 'src/vwa').rglob('*.py'), *(APP / 'assets/i18n').glob('*.json'))
        hits = []
        allowed = 0
        for path in sources:
            for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
                if retired in line or '歌姫' in line:
                    if path == parser and line.strip() == legacy_line:
                        allowed += 1
                    else:
                        hits.append(f'{path.relative_to(APP)}:{number}: {line.strip()}')
        self.assertEqual(allowed, 1, 'Keep the old external credits label readable')
        self.assertFalse(hits, '\n'.join(hits))

    def test_external_video_credits_keep_old_and_new_singer_labels(self):
        from vwa.preparation.pipeline import singer_candidate

        for label in ('歌姬', '虚拟歌手', '歌手'):
            with self.subTest(label=label):
                self.assertEqual(singer_candidate(f'{label}：星音\n和声：月音'), '星音（和声：月音）')
        self.assertEqual(singer_candidate('无署名'), '[虚拟歌手待核对]')

    def test_icons_are_assets_and_music_accidentals_are_allowed(self):
        self.assertFalse(any(map(fake_icon, 'C♯ D♭ −3 dB')))
        self.assertTrue(all(map(fake_icon, '▶⚙📦↶')))
        errors = [f'{path.relative_to(UI)}:{line}: {value}' for path, source in self.sources.items()
                  for line, value in literals(source) if any(map(fake_icon, value))]
        self.assertFalse(errors, '\n'.join(errors))

    def test_every_qml_file_is_reachable_from_main_or_the_selected_qt_style(self):
        styles = (UI / 'VwaControls' / 'qmldir').read_text(encoding='utf-8')
        registered = {UI / 'VwaControls' / name for name in re.findall(r'(\w+\.qml)\s*$', styles, re.M)}
        self.assertLessEqual(registered, self.sources.keys())
        pending = [UI / 'Main.qml', *registered]
        reached = set()
        while pending:
            path = pending.pop()
            if path not in reached:
                reached.add(path)
                pending.extend(qml_edges(path, self.sources) - reached)
        self.assertEqual(sorted(str(path.relative_to(UI)) for path in self.sources.keys() - reached), [])

    def test_tuning_has_no_transport_controls_or_signals(self):
        for name in ('TuningPage.qml', 'TuningTimeline.qml', 'TuningParameterLane.qml',
                     'StyleWorkshop.qml', 'TuningLyricBatchDialog.qml'):
            source = self.sources[UI / name]
            with self.subTest(name=name):
                code = QML_TOKEN.sub(blank, source)
                self.assertIsNone(AUDIO_CONTROL.search(code))
                for _, value in literals(source):
                    self.assertIsNone(AUDIO_CONTROL.search(value), value)
        self.assertRegex(self.sources[UI / 'TuningPage.qml'], r'\bshowPlayhead:\s*false\b')
        self.assertRegex(self.sources[UI / 'TuningPage.qml'], r'\benableAudioTransport:\s*false\b')

    def test_theme_tooltip_is_registered_and_inherited(self):
        style = (UI / 'VwaControls' / 'qmldir').read_text(encoding='utf-8')
        self.assertIn('ToolTip 2.15 ToolTip.qml', style)
        self.assertIn('QQuickStyle.setStyle(\'VwaControls\')',
                      (APP / 'src/vwa/ui/quick_app.py').read_text(encoding='utf-8'))
        tooltip = self.sources[UI / 'VwaControls' / 'ToolTip.qml']
        self.assertIn('color: tip.palette.toolTipBase', tooltip)
        self.assertIn('color: tip.palette.toolTipText', tooltip)
        self.assertRegex(tooltip, r'radius:\s*[1-9]\d*')
        button = self.sources[UI / 'UiButton.qml']
        self.assertIn('ToolTip.visible: (hovered || visualFocus) && !!ToolTip.text', button)
        self.assertIn('ToolTip.text: helpText', button)


class MountedGuards(unittest.TestCase):
    def test_real_tuning_tabs_and_theme_tooltip(self):
        sys.path.insert(0, str(APP / 'src'))
        from PySide6.QtCore import QObject, QUrl
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQml import QQmlComponent
        from PySide6.QtTest import QTest
        from vwa.ui.quick_app import create_workspace

        app = QGuiApplication.instance() or QGuiApplication([])
        engine, window, bridge, modes = create_workspace(app, viewport=(1440, 900), scale=100)
        try:
            bridge.support.setSetting('reduce_motion', True)
            bridge.navigate('tuning')
            QTest.qWait(70)
            page = window.findChild(QObject, 'tuningPage')
            self.assertTrue(page.isVisible())
            roll = page.findChild(QObject, 'tuningTimelineCanvas')
            self.assertIs(roll.property('showPlayhead'), False)
            self.assertIs(roll.property('enableAudioTransport'), False)
            self.assertFalse(roll.findChild(QObject, 'coreTimelinePlayhead').property('visible'))
            for tab in (0, 1):
                bridge.setTuningTab(tab)
                QTest.qWait(35)
                self.assertEqual(page.property('tab'), tab)
                if tab:
                    self.assertTrue(page.findChild(QObject, 'styleWorkshop').isVisible())
                for control in page.findChildren(QObject):
                    if control.metaObject().indexOfSignal('clicked()') >= 0:
                        values = (control.objectName(), *(control.property(k) for k in ('text', 'glyph', 'helpText')))
                        self.assertFalse(any(AUDIO_CONTROL.search(str(value or '')) for value in values), values)
            for name in ('shellSongButton', 'shellDrawerButton', 'tuningReference', 'tuningCheckIssues'):
                button = window.findChild(QObject, name)
                self.assertTrue(button.property('helpText'), name)

            probe = QQmlComponent(engine)
            probe.setData(b"""
import QtQuick
import QtQuick.Controls
Item {
    id: sample
    property var host
    readonly property real cornerRadius: hint.background.radius
    readonly property color backgroundInk: hint.background.color
    readonly property color textInk: hint.contentItem.color
    ToolTip {
        id: hint
        text: "Help"
        palette.toolTipBase: sample.host ? sample.host.palette.toolTipBase : "white"
        palette.toolTipText: sample.host ? sample.host.palette.toolTipText : "black"
    }
}
""", QUrl.fromLocalFile(str(UI / 'TooltipProbe.qml')))
            fixture = probe.create()
            self.assertIsNotNone(fixture, probe.errorString())
            fixture.setProperty('host', window)
            self.assertIsNotNone(fixture.findChild(QObject, 'workspaceToolTip'))
            self.assertGreater(fixture.property('cornerRadius'), 0)
            colours = []
            for theme in ('dark', 'light'):
                bridge.support.setSetting('theme', theme)
                QTest.qWait(35)
                surface = fixture.property('backgroundInk')
                colours.append(surface.lightness())
                self.assertNotEqual(surface, fixture.property('textInk'))
            self.assertLess(colours[0], colours[1])
            fixture.deleteLater()
        finally:
            modes.close()
            bridge.close()
            window.close()
            app.processEvents()


if __name__ == '__main__':
    unittest.main(verbosity=2)
