"""Exercise the Phase 3.3 shell, design controls and file drawer offscreen."""

import json
import os
from pathlib import Path
import tempfile
from time import monotonic, perf_counter
from unittest.mock import patch

from PySide6.QtCore import QObject, QPoint, QPointF, QSize, Qt, QtMsgType, QUrl, qInstallMessageHandler
from PySide6.QtGui import QFontInfo, QGuiApplication
from PySide6.QtTest import QTest
from PySide6.QtQml import QQmlComponent

from vwa.app import component_operations
from vwa.app.i18n import current_language, set_language
from vwa.state.project_state import update_project
from vwa.state.ui_state import save_ui_state
from vwa.ui.quick_app import create_workspace
from vwa.ui import quick_song_workspace


def wait_for(fn, message):
    end = monotonic() + 4
    while monotonic() < end:
        if value := fn():
            return value
        QTest.qWait(15)
    raise AssertionError(message)


def find(window, name):
    item = window.findChild(QObject, name)
    if item is None:
        pending = [window.contentItem()]
        while pending:
            candidate = pending.pop()
            if candidate.objectName() == name:
                return candidate
            pending.extend(candidate.childItems())
    assert item is not None, name
    return item


def exercise_live_translations(engine):
    initial = current_language()
    try:
        for locale, expected in (
            ('en', ('2 songs selected', 'Prepare', 'Paste')),
            ('ja', ('2 曲を選択中', '準備', '貼り付け')),
            ('zh-CN', ('已选 2 首', '准备', '粘贴')),
        ):
            set_language(locale)
            component = QQmlComponent(engine)
            component.setData(
                ('import QtQuick\nQtObject {'
                 ' property string qtLabel: qsTr("已选 %1 首").arg(2);'
                 ' property string appLabel: quickTranslation.text("准备");'
                 ' property string pasteLabel: qsTr("粘贴")'
                 ' }').encode('utf-8'), QUrl())
            item = component.create()
            assert item is not None, component.errors()
            actual = item.property('qtLabel'), item.property('appLabel'), item.property('pasteLabel')
            assert actual == expected, (locale, actual, expected)
            item.deleteLater()
    finally:
        set_language(initial)


def exercise_text_context_menus(engine, window, bridge, directory):
    clipboard = QGuiApplication.clipboard()

    def open_for(editor, owner=None):
        point = editor.mapToScene(QPointF(24, 12)).toPoint()
        QTest.mouseClick(window, Qt.MouseButton.RightButton, pos=point)
        menu = (owner or editor).findChild(QObject, 'textEditContextMenu')
        assert menu is not None
        wait_for(lambda: menu.property('visible'), f'No context menu for {editor.objectName()}')
        assert editor.property('activeFocus'), editor.objectName()
        return menu

    def action(menu, name):
        item = menu.findChild(QObject, 'textEdit' + name)
        assert item is not None, name
        return item

    bridge.navigate('processing')
    window.setProperty('drawerRequested', False)
    bridge.support.state.values['reduce_motion'] = True
    editor = find(window, 'preparationBilibiliInput')
    clipboard.setText('clipboard-fixture')
    for theme in ('dark', 'light'):
        bridge.support.state.values['theme'] = theme
        bridge.support.settingsChanged.emit()
        assert window.property('tokens').property('reduceMotion')
        assert window.property('tokens').property('dark') == (theme == 'dark')
        menu = open_for(editor)
        assert action(menu, 'Paste').property('enabled')
        if directory and os.environ.get('VWA_TEXT_MENU_SCREENSHOTS'):
            QTest.qWait(150)
            shot = window.grabWindow()
            assert (shot.width(), shot.height()) == (1440, 900)
            assert shot.save(str(directory / f'{theme}-text-edit-menu.png'))
        QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=QPoint(
            round(menu.property('x') + 40), round(menu.property('y') + 85)))
        wait_for(lambda: editor.property('text') == 'clipboard-fixture', 'Paste menu item did not paste')
        menu = open_for(editor)
        action(menu, 'SelectAll').trigger(editor)
        assert editor.property('selectedText') == 'clipboard-fixture'
        action(menu, 'Copy').trigger(editor)
        assert clipboard.text() == 'clipboard-fixture'
        action(menu, 'Clear').trigger(editor)
        assert not editor.property('text') and clipboard.text() == 'clipboard-fixture'
        menu.close()
    find(window, 'preparationPasteLink').clicked.emit()
    assert editor.property('text') == 'clipboard-fixture'
    editor.clear()

    bridge.navigate('video_mixdown')
    field = wait_for(lambda: find(window, 'deliveryReference'), 'Delivery link did not load')
    find(window, 'deliveryPasteLink').clicked.emit()
    assert field.property('text') == 'clipboard-fixture'
    staff = find(window, 'deliveryStaff')
    clipboard.setText('First line\nSecond line')
    menu = open_for(staff)
    action(menu, 'Paste').trigger(staff)
    assert staff.property('text') == 'First line\nSecond line'
    staff.selectAll()
    action(menu, 'Cut').trigger(staff)
    assert not staff.property('text') and clipboard.text() == 'First line\nSecond line'
    action(menu, 'Paste').trigger(staff)
    menu.close()
    staff.setProperty('readOnly', True)
    menu = open_for(staff)
    action(menu, 'SelectAll').trigger(staff)
    assert action(menu, 'Copy').property('enabled')
    assert all(not action(menu, name).property('enabled') for name in ('Cut', 'Paste', 'Clear'))
    menu.close()
    staff.setProperty('readOnly', False)
    staff.clear()
    field.clear()
    bridge.navigate('audio_mixdown')
    monitor = find(window, 'mixMonitorControls')
    monitor.open()
    spin = find(window, 'mixdownLoopDuration')
    number = spin.property('contentItem')
    clipboard.setText('7')
    menu = open_for(number, spin)
    action(menu, 'SelectAll').trigger(number)
    action(menu, 'Paste').trigger(number)
    assert number.property('text') == '7'
    menu.close()
    monitor.close()

    component = QQmlComponent(engine)
    source = Path(__file__).resolve().parents[1] / 'src/quick_ui'
    component.setData(b'''
import QtQuick
import "core"
UiTextField { theme: testTheme; width: 54; height: 32; required property QtObject testTheme }
''', QUrl.fromLocalFile(str(source / 'TextMenuEdgeTest.qml')))
    edge = component.createWithInitialProperties({'testTheme': window.property('tokens')})
    assert edge is not None, component.errors()
    edge.setParentItem(window.contentItem())
    edge.setX(window.width() - edge.width())
    edge.setY(window.height() - edge.height())
    menu = open_for(edge)
    assert menu.property('x') < edge.x() and menu.property('y') < edge.y()
    assert 8 <= menu.property('x') <= window.width() - menu.property('width') - 8
    assert 8 <= menu.property('y') <= window.height() - menu.property('height') - 8
    menu.close()
    edge.deleteLater()

    bridge.navigate('processing')
    print('PASS right-click editing, read-only menu actions, and both link paste buttons')



def exercise_design_controls(engine):
    source = Path(__file__).resolve().parents[1] / 'src' / 'quick_ui'
    component = QQmlComponent(engine)
    component.setData(b"""
import QtQuick
import QtQuick.Layouts
import "."
import "core"

Window {
    width: 420; height: 250; visible: true
    WorkspaceTheme { id: theme; dark: false; reduceMotion: true }
    UiGroupedSection {
        x: 10; y: 10; width: 400
        theme: theme
        title: "Controls"
        UiInspectorSection {
            objectName: "inspector"
            Layout.fillWidth: true
            theme: theme
            title: "Inspector"
            UiSettingRow {
                Layout.fillWidth: true
                theme: theme
                title: "Gain"
                detail: "Fine adjustment"
                action: UiSlider {
                    objectName: "precisionSlider"
                    implicitWidth: 190
                    theme: theme
                    from: 0; to: 1; value: .7; resetValue: .5
                }
            }
            UiTextField { theme: theme; Layout.fillWidth: true; leadingGlyph: "search" }
        }
    }
}
""", QUrl.fromLocalFile(str(source / 'DesignControlsSmoke.qml')))
    fixture = component.create()
    assert fixture is not None, component.errorString()
    try:
        QTest.qWait(80)
        slider = find(fixture, 'precisionSlider')
        x = round(slider.width() * .7)
        pos = slider.mapToScene(QPointF(x, slider.height() / 2)).toPoint()
        target = pos + QPoint(28, 0)
        QTest.mousePress(fixture, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.AltModifier, pos)
        QTest.mouseMove(fixture, target, delay=35)
        QTest.mouseRelease(fixture, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.AltModifier, target)
        assert .7 < slider.property('value') < .75, slider.property('value')
        click = slider.mapToScene(QPointF(slider.width() / 2, slider.height() / 2)).toPoint()
        QTest.mouseClick(fixture, Qt.MouseButton.LeftButton, pos=click - QPoint(32, 0))
        assert slider.property('value') < .49
        QTest.qWait(QGuiApplication.styleHints().mouseDoubleClickInterval() + 20)
        QTest.mouseClick(fixture, Qt.MouseButton.LeftButton, pos=click + QPoint(16, 0))
        QTest.mouseDClick(fixture, Qt.MouseButton.LeftButton, pos=click + QPoint(16, 0))
        assert abs(slider.property('value') - .5) < .001, slider.property('value')
        find(fixture, 'inspector').setProperty('expanded', False)
        assert not slider.isVisible()
    finally:
        fixture.close()
        fixture.deleteLater()
        QTest.qWait(10)

def exercise_viewport_strip(engine):
    source = Path(__file__).resolve().parents[1] / 'src' / 'quick_ui'
    component = QQmlComponent(engine)
    component.setData(b"""
import QtQuick
import "core"

Window {
    width: 640; height: 100; visible: true
    WorkspaceTheme { id: theme; dark: true; reduceMotion: true }
    TimelineViewportStrip {
        id: strip
        x: 12; y: 28; width: 616; height: implicitHeight
        theme: theme
        timelineStart: 0; timelineDuration: 120
        viewportStart: 24; viewportSpan: 36
        onViewportRequested: (start, span) => { viewportStart = start; viewportSpan = span }
    }
}
""", QUrl.fromLocalFile(str(source / 'TimelineControlsSmoke.qml')))
    fixture = component.create()
    assert fixture is not None, component.errorString()
    try:
        QTest.qWait(80)
        strip = find(fixture, 'timelineViewportStrip')
        thumb = find(fixture, 'timelineViewportThumb')
        assert strip.property('rangeStart') == '0:24.0'
        assert strip.property('rangeEnd') == '1:00.0'
        assert not find(fixture, 'timelineViewportPlayhead').isVisible()
        playhead = find(fixture, 'timelineViewportPlayhead')
        strip.setProperty('playheadPosition', 120.0)
        assert playhead.isVisible() and playhead.x() + playhead.width() <= playhead.parentItem().width()
        moved = thumb.mapToScene(QPointF(thumb.width() / 2, thumb.height() / 2)).toPoint()
        QTest.mousePress(fixture, Qt.MouseButton.LeftButton, pos=moved)
        QTest.mouseMove(fixture, moved + QPoint(36, 0), delay=25)
        QTest.mouseRelease(fixture, Qt.MouseButton.LeftButton, pos=moved + QPoint(36, 0))
        dragged = (strip.property('viewportStart'), strip.property('viewportSpan'))
        assert dragged[0] > 24 and abs(dragged[1] - 36) < 1e-8, dragged
        left = thumb.mapToScene(QPointF(4, thumb.height() / 2)).toPoint()
        QTest.mousePress(fixture, Qt.MouseButton.LeftButton, pos=left)
        QTest.mouseMove(fixture, left + QPoint(30, 0), delay=25)
        QTest.mouseRelease(fixture, Qt.MouseButton.LeftButton, pos=left + QPoint(30, 0))
        narrowed = strip.property('viewportSpan')
        assert 0 < narrowed < 36
        QTest.keyClick(fixture, Qt.Key.Key_Minus)
        assert strip.property('viewportSpan') > narrowed
        QTest.keyClick(fixture, Qt.Key.Key_Home)
        assert strip.property('viewportStart') == 0
    finally:
        fixture.close()
        fixture.deleteLater()
        QTest.qWait(10)


def capture_52u(window, bridge, root, directory):
    def save(theme, name):
        QTest.qWait(100)
        image = window.grabWindow()
        assert (image.width(), image.height()) == (1440, 900)
        assert image.save(str(directory / f'{theme}-{name}.png'))

    def work(stop, send):
        send({'stage_progress': {'done': 68, 'total': 100, 'unit': 'items'}})
        return stop.wait(3)

    def visible(name):
        return find(window, name).property('visible')

    window.setProperty('drawerRequested', False)
    with patch('vwa.ui.quick_bridge.ROOT', root):
        for theme in ('dark', 'light'):
            if issue := bridge.latestOperationIssue.get('id'):
                bridge.dismissOperationIssue(issue)
            bridge.support.state.values.update(theme=theme, reduce_motion=True)
            bridge.support.settingsChanged.emit()
            assert window.property('tokens').property('reduceMotion')
            assert window.property('tokens').property('dark') == (theme == 'dark')
            bridge.navigate('chorus')
            assert bridge._work.start('preparation', work, lambda *_: None, route='processing')
            island = find(window, 'shellActivityIsland')
            wait_for(island.isVisible, 'background work not shown for screenshot')
            QTest.qWait(70)
            assert island.y() + island.height() == 848
            save(theme, 'activity-island')
            bridge._work.cancel()
            task = find(window, 'shellBackgroundTask')
            wait_for(lambda: not task.isVisible(), 'finished task still occupies the island')
            spotlight = find(window, 'shellSpotlight')
            spotlight.open()
            wait_for(lambda: visible('shellSpotlight'), 'Spotlight not shown for screenshot')
            save(theme, 'spotlight')
            spotlight.close()
            bridge.openSettingsTab('general')
            find(window, 'settingsShortcutButton').clicked.emit()
            wait_for(lambda: visible('shortcutSettingsDialog'), 'shortcut settings not shown for screenshot')
            save(theme, 'settings-shortcuts')
            find(window, 'shortcutSettingsDialog').close()
            find(window, 'settingsPresetLibraryButton').clicked.emit()
            wait_for(lambda: bridge.support.presetLibrary['loaded'] and not bridge.support.presetLibrary['busy'],
                     'preset list not loaded for screenshot')
            save(theme, 'settings-presets')
            find(window, 'settingsPresetLibrary').close()
            bridge.showQuickGuide()
            wait_for(lambda: visible('quickWelcomeGuide'), 'welcome guide not shown for screenshot')
            save(theme, 'welcome')
            find(window, 'quickWelcomeGuide').close()


def main():
    started = float(os.environ.get('VWA_STARTUP_T0', perf_counter()))
    output = os.environ.get('VWA_TEST_SCREENSHOT_DIR')
    directory = Path(output) if output else None
    if directory:
        directory.mkdir(parents=True, exist_ok=True)
    app = QGuiApplication.instance() or QGuiApplication([])
    warnings = []
    def check_message(kind, _context, message):
        if kind in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
            warnings.append(message)
    old_handler = qInstallMessageHandler(check_message)

    with tempfile.TemporaryDirectory(prefix='vwa-shell-') as tmp:
        root = Path(tmp)
        song = root / 'jobs' / 'moon'
        mix = song / 'audio' / '伴奏.wav'
        mix.parent.mkdir(parents=True)
        mix.write_bytes(bytes(1024))
        score = song / '修过的乐谱.svp'
        score.touch()
        mp4 = song / '月光下的歌.mp4'
        mp4.write_bytes(bytes(8192))
        update_project(song, {
            'title': '月光下的歌',
            'preparation': {'status': 'completed', 'stems': {'instrumental': str(mix)}},
            'tuning': {'active_project_path': str(score)},
            'delivery': {'last_mp4_path': str(mp4)},
        })
        second = root / 'jobs' / 'morning'
        update_project(second, {'title': '清晨练习'})
        save_ui_state({'last_song_id': 'moon', 'last_song_path': str(song)}, root)

        with (
            patch.object(quick_song_workspace, 'ROOT', root),
            patch.object(quick_song_workspace, 'job_directories', return_value=(song, second)),
            patch.object(quick_song_workspace, 'remember_job'),
            patch.object(component_operations, 'catalog', return_value=[
                component_operations._row('builtin', 'ready', detail='可以开始分轨。', can_use=True),
                component_operations._row('chinese', 'ready', detail='可以识别中文和英文歌词。'),
                component_operations._row('roformer', 'missing', detail='需要时可下载。', can_install=True),
            ]),
        ):
            engine, window, bridge, modes = create_workspace(app, viewport=(1440, 900), scale=100)
            timings = {}
            def first_frame():
                if 'first_frame_seconds' not in timings:
                    timings['first_frame_seconds'] = round(perf_counter() - started, 6)
            window.afterRendering.connect(first_frame, Qt.ConnectionType.DirectConnection)
            try:
                wait_for(lambda: timings, 'first frame missing')
                timings.update(theme='system', viewport=[1440, 900], backend='offscreen/software',
                               scope='fresh Python process through the first rendered frame')
                if directory:
                    (directory / 'cold-startup.json').write_text(json.dumps(timings, indent=2), encoding='utf-8')
                assert bridge.songs.current['title'] == '月光下的歌'
                assert all(bridge.loaded_panel(name) is None
                           for name in ('tuning', 'mixdown', 'chorus', 'converter', 'video', 'support'))
                top = find(window, 'shellTopBar')
                sidebar = find(window, 'shellSidebar')
                stage = find(window, 'workspaceStage')
                drawer = find(window, 'shellArtifactLoader')
                prep = find(window, 'shellLoader_processing').property('item')
                assert prep is not None and top.height() == 40 and sidebar.width() == 198
                assert top.x() == 198 and sidebar.y() == 0 and sidebar.height() == 900
                assert window.property('font').family() == 'Microsoft YaHei UI'
                assert QFontInfo(app.font()).family() == 'Microsoft YaHei UI'
                assert not find(window, 'shellActivityButton').isVisible()
                assert find(window, 'shellShortcutSheetLoader').property('item') is None
                settings = find(window, 'nav_settings')
                assert settings.property('leadingGlyph') == 'nav_settings' and settings.property('text') == '设置'
                assert bridge.ux.inspectDropUrls([str(mix)])['defaultTarget'] == 'prep_audio'
                assert bridge.ux.inspectDropUrls(['source.vwastyle'])['targets'][0]['id'] == 'style_import'
                wait_for(lambda: bridge.songs.fileCount == 3, 'fixture artifacts unavailable')
                assert bridge.songs.pipeline['preparation'] == {'state': 'ready', 'count': 1}
                pipeline = find(window, 'pipeline_preparation')
                assert pipeline.property('status') == 'ready'
                assert pipeline.property('count') == 1

                def snapshot(name, stage_width, viewport=(1440, 900)):
                    QTest.qWait(175)
                    assert (window.width(), window.height()) == viewport
                    assert (stage.x(), stage.width(), stage.height()) == (0, stage_width, viewport[1] - 40)
                    if directory:
                        shot = window.grabWindow()
                        assert (shot.width(), shot.height()) == viewport
                        assert shot.save(str(directory / (name + '.png')))

                for theme in ('dark', 'light'):
                    bridge.support.state.values['theme'] = theme
                    bridge.support.settingsChanged.emit()
                    window.setProperty('drawerRequested', False)
                    snapshot(theme + '-default', 1242)
                    assert find(window, 'preparationForm').width() == 820
                    assert find(window, 'preparationProjectFormats').isVisible()
                    assert bridge.state.set_preparation_field('target', 'separation')
                    bridge.draftChanged.emit()
                    assert not find(window, 'preparationProjectFormats').isVisible()
                    assert not find(window, 'preparationLyricSettings').isVisible()
                    assert not find(window, 'preparationReferenceLyrics').isVisible()
                    assert bridge.state.set_preparation_field('target', 'midi')
                    bridge.draftChanged.emit()
                    if os.environ.get('VWA_BATCH6_SCREENSHOTS'):
                        snapshot(theme + '-preparation', 1242)
                    bridge.openSettingsTab('hardware')
                    wait_for(lambda: find(window, 'settingsHardware').isVisible(), 'hardware settings did not open')
                    bridge.openSettingsTab('storage')
                    wait_for(lambda: find(window, 'settingsStorage').isVisible(), 'storage settings did not open')
                    if os.environ.get('VWA_BATCH6_SCREENSHOTS'):
                        snapshot(theme + '-settings', 1242)
                    find(window, 'nav_processing').clicked.emit()
                    find(window, 'pipeline_delivery').clicked.emit()
                    wait_for(lambda: drawer.width() == 300, 'drawer width')
                    assert drawer.x() == 942 and drawer.height() == 860
                    assert drawer.property('item').property('focusedStage') == 'delivery'
                    assert find(window, 'artifacts_delivery').property('highlighted')
                    assert bridge.songs.files[0]['files'][0]['name'] == '伴奏.wav'
                    assert bridge.songs.files[0]['files'][0]['glyph'] == 'waveform'
                    snapshot(theme + '-drawer', 942)
                    find(window, 'pipeline_delivery').clicked.emit()
                    wait_for(lambda: not drawer.isVisible(), 'same pipeline point did not close drawer')
                    find(window, 'nav_convert').clicked.emit()
                    assert bridge.route == 'project_convert' and not window.property('stageTool')
                    assert find(window, 'projectConvertPage').isVisible()
                    if os.environ.get('VWA_BATCH6_SCREENSHOTS'):
                        snapshot(theme + '-convert', 1242)
                    find(window, 'nav_processing').clicked.emit()
                    find(window, 'shellModelsButton').clicked.emit()
                    assert window.property('stageTool') == 'components'
                    assert not drawer.isVisible() and not prep.isVisible()
                    assert find(window, 'shellToolBack').isVisible()
                    wait_for(lambda: bridge.componentModel.rowCount() == 3, 'component list did not load')
                    catalog, detail = (find(window, name) for name in ('componentList', 'componentDetail'))
                    assert catalog.isVisible() and detail.isVisible()
                    assert catalog.mapToScene(QPointF(catalog.width(), 0)).x() <= detail.mapToScene(QPointF()).x()
                    find(window, 'componentRow_roformer').clicked.emit()
                    assert bridge.selected['id'] == 'roformer'
                    assert find(window, 'componentHardwareBanner').isVisible()
                    snapshot(theme + '-models', 1242)
                    QTest.keyClick(window, Qt.Key.Key_Escape)
                    wait_for(lambda: not window.property('stageTool'), 'Escape did not return to the work page')
                    assert find(window, 'shellLoader_processing').property('item') is prep and prep.isVisible()
                    modes.preferred_size = QSize(1040, 900)
                    modes.fit_normal_window()
                    wait_for(lambda: sidebar.width() == 66, 'sidebar did not fold')
                    folded = find(window, 'nav_chorus')
                    assert folded.property('stackedIcon') and folded.property('leadingIconSize') == 19
                    assert folded.property('text') == '修音'
                    glyph = find(window, 'nav_chorus').findChild(QObject, 'leadingIcon_nav_chorus')
                    label = find(window, 'nav_chorus').findChild(QObject, 'uiButtonLabel')
                    assert glyph.y() + glyph.height() <= label.y(), 'stacked icon overlaps its label'
                    snapshot(theme + '-narrow', 974, (1040, 900))
                    modes.preferred_size = QSize(1440, 900)
                    modes.fit_normal_window()
                    wait_for(lambda: sidebar.width() == 198, 'sidebar did not unfold')

                def work(stop, send):
                    send({'stage_progress': {'done': 68, 'total': 100, 'unit': 'items'}})
                    return stop.wait(3)

                assert bridge._work.start('preparation', work, lambda *_: None, route='processing')
                wait_for(lambda: pipeline.property('status') == 'running', 'running node did not pulse')
                wait_for(lambda: abs(pipeline.property('fraction') - .68) < .01, 'running node progress unavailable')
                pipeline.clicked.emit()
                assert drawer.property('item').property('focusedStage') == 'preparation'
                if directory:
                    snapshot('light-running', 942)
                bridge._work.cancel()
                wait_for(lambda: not bridge._work.kind, 'test operation did not cancel')
                find(window, 'shellSongButton').clicked.emit()
                assert find(window, 'shellSongPopover').property('visible')
                QTest.keyClick(window, Qt.Key.Key_Escape)
                QTest.keyClick(window, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
                assert find(window, 'shellSpotlight').property('visible')
                search = find(window, 'shellSpotlightSearch')
                wait_for(search.hasActiveFocus, 'Spotlight focus did not move to search')
                results = find(window, 'shellSpotlightResults')
                wait_for(lambda: results.property('count') > 1, 'Spotlight did not list actions')
                QTest.keyClick(window, Qt.Key.Key_Down)
                assert results.property('currentIndex') == 1
                QTest.keyClick(window, Qt.Key.Key_Up)
                assert results.property('currentIndex') == 0
                search.setProperty('text', '格式互转')
                wait_for(lambda: results.property('count') == 1, f'Spotlight action did not match: {warnings}')
                QTest.keyClick(window, Qt.Key.Key_Return)
                wait_for(lambda: bridge.route == 'project_convert', 'Spotlight did not run the selected action')
                QTest.keyClick(window, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
                wait_for(search.hasActiveFocus, 'Spotlight song search did not get focus')
                search.setProperty('text', '清晨练习')
                wait_for(lambda: results.property('count') == 1, 'Spotlight song did not match')
                QTest.keyClick(window, Qt.Key.Key_Return)
                wait_for(lambda: bridge.songs.current.get('title') == '清晨练习', 'Spotlight did not switch songs')
                # Same-page and cross-page positions are checked while an actual lane is alive.
                def staged_work(stop, send):
                    send({'stage_progress': {'done': 2, 'total': 5, 'unit': 'items'}})
                    return stop.wait(15)

                bridge.navigate('processing')
                bridge.state.preparation_task.update(state='running', current='fixture-align', stages=[
                    {'key': 'fixture-source', 'label': '读取素材'},
                    {'key': 'fixture-align', 'label': '对齐歌词'},
                    {'key': 'fixture-write', 'label': '写出文件'},
                ])
                assert bridge._work.start('preparation', staged_work, lambda *_: None, route='processing')
                island = find(window, 'shellActivityIsland')
                headline = find(window, 'operationHeadline')
                timing = find(window, 'operationTiming')
                wait_for(lambda: '2/3' in headline.property('text'), 'running stage count missing')
                assert '对齐歌词' in headline.property('text')
                elapsed = timing.property('text')
                assert '已用时' in elapsed
                wait_for(lambda: timing.property('text') != elapsed, 'elapsed display did not tick')
                diagnostics = find(window, 'operationDiagnostics')
                assert diagnostics.isVisible() and diagnostics.property('text') == '本机诊断'
                diagnostics.clicked.emit()
                wait_for(lambda: find(window, 'diagnosticsDialog').property('visible'), 'diagnostics did not open')
                bridge.support.closeDiagnostics()
                for route, gap in (('processing', 14), ('chorus', 52), ('audio_mixdown', 52)):
                    bridge.navigate(route)
                    wait_for(lambda: island.isVisible() and abs(window.height() - island.y() - island.height() - gap) < .5,
                             f'activity island must sit {gap}px from bottom on {route}')
                find(window, 'operationSecondary').clicked.emit()
                wait_for(lambda: not bridge._work.kind and not find(window, 'shellBackgroundTask').isVisible(),
                         'cancelled preparation row did not clear')
                bridge.navigate('processing')
                for route in ('tuning', 'results', 'project_convert', 'updates', 'audio_mixdown', 'video_mixdown'):
                    bridge.navigate(route)
                    QTest.qWait(25)
                pages = find(window, 'shellPages').childItems()
                # Pruning runs on the next event turn and retains pages with active work.
                def idle_background_pages():
                    return [loader.objectName() for loader in pages if loader.property('visited')
                            and not loader.property('selected') and not loader.property('inUse')]
                limit = window.property('backgroundPageLimit')
                wait_for(lambda: len(idle_background_pages()) <= limit, 'Idle page cache exceeded its limit')
                QTest.keyClick(window, Qt.Key.Key_F1)
                sheet = find(window, 'shortcutSheetDialog')
                wait_for(lambda: sheet.property('visible'), 'shortcut sheet did not open')
                QTest.keyClick(window, Qt.Key.Key_Escape)
                bridge.openSettingsTab('general')
                def settings_button():
                    try:
                        return find(window, 'settingsShortcutButton')
                    except AssertionError:
                        return None
                wait_for(settings_button, f'settings management entry missing: {warnings}').clicked.emit()
                recording = find(window, 'shortcutSettingsDialog')
                wait_for(lambda: recording.property('visible'), 'shortcut settings did not open')
                bound = find(window, 'shortcutKey_spotlight')
                # Persist this test only under the temporary song root, never in an installed profile.
                bridge.ux._root = root
                bound.clicked.emit()
                QTest.keyClick(window, Qt.Key.Key_B, Qt.KeyboardModifier.ControlModifier)
                assert '产物栏' in recording.property('feedback')
                QTest.keyClick(window, Qt.Key.Key_J, Qt.KeyboardModifier.ControlModifier)
                assert json.loads((root / 'config.json').read_text(encoding='utf-8-sig'))['keyboard_shortcuts']['spotlight'] == 'Ctrl+J'
                recording.close()
                QTest.keyClick(window, Qt.Key.Key_J, Qt.KeyboardModifier.ControlModifier)
                wait_for(lambda: find(window, 'shellSpotlight').property('visible'), 'custom shortcut was not live')
                QTest.keyClick(window, Qt.Key.Key_Escape)
                from vwa.ui.quick_ux_hub import QuickUxHub
                reopened = QuickUxHub(bridge, root=root)
                assert reopened.shortcutKeys['spotlight'] == ['Ctrl+J']
                reopened.deleteLater()
                def control_in(dialog, predicate):
                    pending = [dialog.property('contentItem')]
                    while pending:
                        item = pending.pop()
                        if predicate(item):
                            return item
                        pending.extend(item.childItems())
                    raise AssertionError('Missing dialog control: ' + dialog.objectName())

                def binding_in(dialog):
                    return control_in(dialog, lambda item: item.objectName() == 'shortcutKey_spotlight')

                QTest.keyClick(window, Qt.Key.Key_F1)
                wait_for(lambda: sheet.property('visible'), 'updated shortcut sheet did not open')
                assert binding_in(sheet).property('text') == 'Ctrl+J'
                sheet.close()
                find(window, 'settingsShortcutButton').clicked.emit()
                wait_for(lambda: recording.property('visible'), 'recording did not reopen')
                restore = control_in(recording, lambda item: item.property('text') == bridge.text('恢复默认')
                                     and item.metaObject().indexOfSignal('clicked()') >= 0)
                restore.clicked.emit()
                wait_for(lambda: bridge.ux.shortcutKeys['spotlight'] == ['Ctrl+K'], 'restore defaults did not apply')
                assert json.loads((root / 'config.json').read_bytes())['keyboard_shortcuts'] == {}
                recording.close()
                QTest.keyClick(window, Qt.Key.Key_F1)
                wait_for(lambda: sheet.property('visible'), 'default shortcut sheet did not reopen')
                assert binding_in(sheet).property('text') == 'Ctrl+K'
                sheet.close()
                find(window, 'settingsPresetLibraryButton').clicked.emit()
                library = find(window, 'settingsPresetLibrary')
                wait_for(lambda: bridge.support.presetLibrary['loaded'], 'preset library did not load')
                assert library.property('visible')
                entries = find(window, 'settingsPresetEntries')
                all_count = entries.property('count')
                library.setProperty('filterIndex', 1)
                expected = sum(row['type'] == 'preparation' for row in bridge.support.presetLibrary['entries'])
                assert 0 < expected <= all_count and entries.property('count') == expected
                library.close()
                with patch('vwa.ui.quick_bridge.ROOT', root):
                    bridge.showQuickGuide()
                    welcome = find(window, 'quickWelcomeGuide')
                    wait_for(lambda: welcome.property('visible'), 'welcome card did not open')
                    scene = control_in(welcome, lambda item: item.property('text') == bridge.text('我要修音')
                                       and item.metaObject().indexOfSignal('clicked()') >= 0)
                    scene.clicked.emit()
                    wait_for(lambda: bridge.route == 'chorus' and not welcome.property('visible'),
                             'welcome scene did not open chorus')
                    QTest.qWait(40)
                    assert json.loads((root / 'config.json').read_text(encoding='utf-8-sig'))['startup_experience']['tour_version'] >= 2
                with patch('vwa.state.workspace_settings.ROOT', root):
                    support = bridge.support
                    support.state.release = {'version': '99.0.0', 'available': True}
                    support.state.update['update_open'] = True
                    support.startupChanged.emit()
                    reminder = find(window, 'quickUpdateReminder')
                    wait_for(lambda: reminder.property('visible'), 'update reminder did not open')
                    find(window, 'updateRemindTomorrow').clicked.emit()
                    wait_for(lambda: not reminder.property('visible'), 'update reminder did not close')
                    config = json.loads((root / 'config.json').read_text(encoding='utf-8-sig'))
                    assert config['startup_experience']['update_reminder']['version'] == '99.0.0'
                    support.state.release = {}
                wait_for(lambda: len(bridge.songs.recent) == 2, 'recent songs did not load')
                assert bridge.songs.switchSong(str(second.resolve())), (bridge._work.kind, bridge._task_work.kind, bridge.songs.recent)
                assert bridge.songs.current['title'] == '清晨练习'
                assert bridge.songs.newSong()
                assert not bridge.songs.current
                if directory and os.environ.get('VWA_52U_SCREENSHOTS'):
                    capture_52u(window, bridge, root, directory)
                exercise_live_translations(engine)
                exercise_design_controls(engine)
                exercise_viewport_strip(engine)
                exercise_text_context_menus(engine, window, bridge, directory)
                print(f'PASS shell navigation and file drawer, {timings["first_frame_seconds"]:.3f}s to first frame')
                if directory and os.environ.get('VWA_TEXT_MENU_SCREENSHOTS'):
                    (directory / 'text-edit-menu.json').write_text(json.dumps({
                        'viewport': [1440, 900], 'reduce_motion': True, 'qt_warnings': len(warnings),
                        'qt_messages': warnings, 'themes': ['dark', 'light'],
                    }, indent=2), encoding='utf-8')
                assert not warnings, '\n'.join(warnings)
            finally:
                modes.close()
                bridge.close()
                window.close()
                engine.deleteLater()
                app.processEvents()
                qInstallMessageHandler(old_handler)


if __name__ == '__main__':
    main()
