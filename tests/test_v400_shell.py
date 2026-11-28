"""Offscreen coverage of the Phase 3 navigation and docked artifact list."""

import json
import os
from pathlib import Path
import tempfile
from time import monotonic, perf_counter
from unittest.mock import patch

from PySide6.QtCore import QObject, Qt, QtMsgType, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest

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
        mix.touch()
        update_project(song, {'title': '月光下的歌', 'preparation': {'stems': {'instrumental': str(mix)}}})
        second = root / 'jobs' / 'morning'
        update_project(second, {'title': '清晨练习'})
        save_ui_state({'last_song_id': 'moon', 'last_song_path': str(song)}, root)

        with (
            patch.object(quick_song_workspace, 'ROOT', root),
            patch.object(quick_song_workspace, 'job_directories', return_value=(song, second)),
            patch.object(quick_song_workspace, 'remember_job'),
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
                assert all(bridge.loaded_panel(name) is None for name in ('tuning', 'mixdown', 'chorus', 'converter', 'video'))
                top = find(window, 'shellTopBar')
                sidebar = find(window, 'shellSidebar')
                stage = find(window, 'workspaceStage')
                drawer = find(window, 'shellArtifactLoader')
                prep = find(window, 'shellLoader_processing').property('item')
                assert prep is not None and top.height() == 44 and sidebar.width() == 168
                assert not find(window, 'shellActivityButton').isVisible()
                settings = find(window, 'shellNav_updates')
                assert settings.property('glyph') == '⚙' and settings.property('text') == '设置'
                assert bridge.ux.inspectDropUrls([str(mix)])['defaultTarget'] == 'prep_audio'
                assert bridge.ux.inspectDropUrls(['source.vwastyle'])['targets'][0]['id'] == 'style_import'

                def snapshot(name, stage_width):
                    QTest.qWait(175)
                    shot = window.grabWindow()
                    assert (shot.width(), shot.height()) == (1440, 900)
                    assert (stage.x(), stage.width(), stage.height()) == (0, stage_width, 856)
                    if directory:
                        assert shot.save(str(directory / (name + '.png')))

                for theme in ('dark', 'light'):
                    bridge.support.state.values['theme'] = theme
                    bridge.support.settingsChanged.emit()
                    window.setProperty('drawerRequested', False)
                    snapshot(theme + '-default', 1272)
                    find(window, 'shellDrawerButton').clicked.emit()
                    wait_for(lambda: drawer.width() == 300, 'drawer width')
                    assert drawer.x() == 972 and drawer.height() == 856
                    wait_for(lambda: bridge.songs.files, 'fixture artifacts unavailable')
                    assert bridge.songs.files[0]['files'][0]['name'] == '伴奏.wav'
                    snapshot(theme + '-drawer', 972)
                    find(window, 'shellConvertButton').clicked.emit()
                    assert window.property('stageTool') == 'project_convert'
                    assert not drawer.isVisible()
                    assert not prep.isVisible()
                    assert find(window, 'shellToolBack').isVisible()
                    snapshot(theme + '-convert', 1272)
                    QTest.keyClick(window, Qt.Key.Key_Escape)
                    wait_for(lambda: not window.property('stageTool'), 'Escape did not return to the work page')
                    assert find(window, 'shellLoader_processing').property('item') is prep
                    assert prep.isVisible()
                    find(window, 'shellModelsButton').clicked.emit()
                    assert window.property('stageTool') == 'components'
                    snapshot(theme + '-models', 1272)
                    find(window, 'shellNav_processing').clicked.emit()
                    assert prep.isVisible() and not window.property('stageTool')

                find(window, 'shellSongButton').clicked.emit()
                wait_for(lambda: len(bridge.songs.recent) == 2, 'recent songs did not load')
                assert bridge.songs.switchSong(str(second.resolve())), (bridge._work.kind, bridge._task_work.kind, bridge.songs.recent)
                assert bridge.songs.current['title'] == '清晨练习'
                assert bridge.songs.newSong()
                assert not bridge.songs.current
                print(f'PASS shell navigation and file drawer, {timings["first_frame_seconds"]:.3f}s to first frame')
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
