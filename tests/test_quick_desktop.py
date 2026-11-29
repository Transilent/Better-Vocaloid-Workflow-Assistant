"""Load every current Quick page and exercise shell-owned controls offscreen."""
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep

from PySide6.QtCore import QMetaObject, QObject, QtMsgType, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication

from vwa.app.i18n import current_language, tr
from vwa.app.vwa_config import save_appearance
from vwa.ui.quick_app import create_workspace


def exercise(width, language):
    viewport, scale = {1440: ((1440, 900), 100), 1920: ((1920, 1080), 125)}[width]
    save_appearance({'ui_language': language, 'reduce_motion': True})
    app = QGuiApplication([])
    warnings = []
    qInstallMessageHandler(lambda kind, _ctx, msg: warnings.append(msg)
                           if kind in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg) else None)
    engine, window, owner, modes = create_workspace(app, viewport=viewport, scale=scale)

    def named(name):
        item = window.findChild(QObject, name)
        assert item is not None, name
        return item

    try:
        assert current_language() == language
        if language != 'zh-CN':
            owner.navigate('publishing')
            app.processEvents()
            assert named('deliveryReadReference').property('text') == tr('读取本家资料') != '读取本家资料'
            owner.navigate('audio_mixdown')
            app.processEvents()
            assert named('mixdownExport').property('text') == tr('导出混音 WAV') != '导出混音 WAV'
            print('PASS visible delivery and mixer labels:', language, flush=True)
            return
        routes = ('processing', 'tuning', 'chorus', 'audio_mixdown', 'video_mixdown',
                  'project_convert', 'results', 'updates', 'components')
        for route in routes:
            owner.navigate(route)
            app.processEvents()
            loader = named('shellLoader_' + route)
            page = loader.property('item')
            assert loader.property('visible') and page is not None and page.width() > 0 and page.height() > 0, route
        owner.navigate('publishing')
        app.processEvents()
        assert named('deliveryPage').isVisible() and window.findChild(QObject, 'shellLoader_publishing') is None
        assert (window.width(), window.height()) == viewport
        for index, tab in enumerate(('general', 'hardware', 'storage', 'about')):
            owner.openSettingsTab(tab)
            app.processEvents()
            assert owner.route == 'updates' and owner.settingsTab == tab
            assert named('settingsTabs').property('currentIndex') == index
        print(f'PASS {width} at {scale}%: all page loaders, shared Delivery route and four settings tabs', flush=True)
        if scale == 100:
            completed = []
            assert owner._work.start('test-close', lambda stop, _send: stop.wait(3),
                                     lambda stopped, error: completed.append((stopped, error)))
            dialog = named('activeTaskExitDialog')
            for name in ('activeTaskKeepRunning', 'activeTaskCancelAndExit'):
                assert not window.close()
                app.processEvents()
                assert dialog.property('visible') and window.isVisible()
                button = named(name)
                assert button.property('visible') and button.property('enabled')
                assert QMetaObject.invokeMethod(button, 'click'), name
                app.processEvents()
            deadline = monotonic() + 4
            while window.isVisible() and monotonic() < deadline:
                app.processEvents()
                sleep(.01)
            assert completed == [(True, None)] and not window.isVisible()
            print('PASS active task exit keeps running or cancels and closes', flush=True)
    finally:
        modes.close()
        owner.close()
        assert not warnings, warnings


if __name__ == '__main__':
    if len(sys.argv) == 3:
        exercise(int(sys.argv[1]), sys.argv[2])
    else:
        # Qt's embedded Windows runtime owns one workspace lifecycle per process.
        test = Path(__file__).resolve()
        bootstrap = test.with_name('qt6_bootstrap.py')
        for width, language in ((1440, 'zh-CN'), (1920, 'zh-CN'), (1440, 'en'), (1440, 'ja')):
            subprocess.run([sys.executable, '-B', str(bootstrap), str(test), str(width), language],
                           check=True, timeout=35)
