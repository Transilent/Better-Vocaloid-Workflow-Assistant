"""Qt 6 desktop entry for the preparation and management workspaces."""

import argparse
import ctypes
import hashlib
import json
import logging
import os
from pathlib import Path
import sys
import time

from vwa.ui.quick_runtime import acquire_application_lock, configure_quick_runtime


from vwa import APP_ROOT as ROOT
from vwa.app.splash_ipc import close_splash, report_splash, splash_active
from vwa.app.vwa_paths import effective_data_root, strip_extended_prefix

_LOG = logging.getLogger(__name__)
_LAST_CLOSE_HAD_STRAGGLERS = False
_STARTUP_APPEARANCE = None

def _ipc_server_name(root=None) -> str:
    target = effective_data_root(ROOT) if root is None else Path(root)
    normalized = strip_extended_prefix(target.resolve())
    digest = hashlib.sha256(os.path.normcase(normalized).encode('utf-8')).hexdigest()[:16]
    return f'vwa-instance-{digest}'


def _notify_running_instance(root=None) -> bool:
    """Ask the existing desktop instance to restore & raise its window."""
    try:
        from PySide6.QtNetwork import QLocalSocket
    except ImportError:
        return False
    sock = QLocalSocket()
    sock.connectToServer(_ipc_server_name(root))
    if not sock.waitForConnected(800):
        return False
    try:
        sock.write(b'activate\n')
        sock.flush()
        sock.waitForBytesWritten(500)
        return True
    finally:
        sock.disconnectFromServer()


def _probe_existing_instance(data_root):
    """Probe a live peer without leaking a temporary QCoreApplication into GUI startup.

    Corrupted (0-byte/truncated) VWA.lock files can only be reclaimed after this probe
    decides that no live peer exists (see quick_runtime.acquire_application_lock). Creating
    a QCoreApplication for the probe and leaving the singleton alive makes the subsequent
    QGuiApplication construction fail with "Please destroy the QCoreApplication singleton",
    so the temporary singleton is destroyed before returning.
    """
    from PySide6.QtCore import QCoreApplication
    created = QCoreApplication.instance() is None
    app = QCoreApplication([sys.argv[0]]) if created else None
    try:
        return _notify_running_instance(data_root)
    finally:
        if created and app is not None:
            try:
                import shiboken6

                shiboken6.delete(app)
            except (ImportError, RuntimeError, AttributeError):
                pass


def _start_instance_server(window, root=None):
    """Listen on a per-installation local socket so second launches raise the window."""
    try:
        from PySide6.QtNetwork import QLocalServer
    except ImportError:
        return None
    name = _ipc_server_name(root)
    QLocalServer.removeServer(name)
    server = QLocalServer()
    if not server.listen(name):
        return None

    def _on_connection():
        while server.hasPendingConnections():
            client = server.nextPendingConnection()
            if client is None:
                continue
            client.waitForReadyRead(300)
            payload = bytes(client.readAll()).decode('utf-8', errors='ignore').strip()
            client.disconnectFromServer()
            client.deleteLater()
            if 'activate' in payload and window is not None:
                try:
                    from PySide6.QtCore import Qt
                    from PySide6.QtGui import QWindow

                    vis = window.visibility()
                    if vis == QWindow.Visibility.Minimized:
                        window.setWindowStates(window.windowStates() & ~Qt.WindowState.WindowMinimized)
                    elif vis == QWindow.Visibility.Hidden:
                        window.show()
                    window.raise_()
                    window.requestActivate()
                except RuntimeError:
                    pass

    server.newConnection.connect(_on_connection)
    return server


def _startup_probe_path(root=None) -> Path:
    target = effective_data_root(ROOT) if root is None else Path(root)
    return target.resolve() / 'cache/startup-probe.json'


def _current_app_version() -> str:
    try:
        from vwa.app.vwa_io import installation_version_data
        return str(installation_version_data(ROOT).get('version') or '').strip()
    except (OSError, ValueError, TypeError):
        return ''


_GRAPHICS_PROBE_CRASH_WINDOW_SEC = 600
_GRAPHICS_PROBE_CRASH_THRESHOLD = 2


def _begin_graphics_probe(root=None, *, requested_software: bool = False, check_mode: bool = False, appearance=None):
    """Detect repeated pre-first-frame crashes and auto-fallback to software Qt Quick rendering."""
    if appearance is None:
        from vwa.app.vwa_config import load_appearance
        appearance = load_appearance()
    if requested_software or appearance.get('render_backend') == 'software':
        os.environ.pop('VWA_RENDER_FALLBACK', None)
        return True, False
    if appearance.get('render_backend') in ('d3d11', 'opengl'):
        os.environ['QSG_RHI_BACKEND'] = appearance['render_backend']
        _clear_graphics_probe(root)
    if check_mode or os.environ.get('VWA_TESTING') == '1':
        os.environ.pop('VWA_RENDER_FALLBACK', None)
        return False, False
    probe = _startup_probe_path(root)
    cur_version = _current_app_version()
    now = time.time()
    auto_fallback = False
    crash_count = 0
    try:
        if probe.is_file():
            prev = json.loads(probe.read_text(encoding='utf-8-sig'))
            age = now - float(prev.get('ts', 0))
            state = prev.get('state')
            prev_version = str(prev.get('app_version') or '').strip()
            same_version = bool(prev_version) and prev_version == cur_version
            if state == 'fallback_confirmed':
                if same_version:
                    auto_fallback = True
                else:
                    # App upgraded (or legacy unversioned probe): clear sticky fallback and re-probe GPU.
                    _clear_graphics_probe(root)
            elif state == 'starting' and 0 <= age <= _GRAPHICS_PROBE_CRASH_WINDOW_SEC and (
                not prev_version or prev_version == cur_version
            ):
                prior_crashes = int(prev.get('crash_count', 0) or 0)
                crash_count = prior_crashes + 1
                if crash_count >= _GRAPHICS_PROBE_CRASH_THRESHOLD:
                    auto_fallback = True
            elif state == 'fallback_active' and 0 <= age <= _GRAPHICS_PROBE_CRASH_WINDOW_SEC and same_version:
                crash_count = max(_GRAPHICS_PROBE_CRASH_THRESHOLD, int(prev.get('crash_count', 0) or 0))
                auto_fallback = True
    except (OSError, ValueError, TypeError):
        pass
    try:
        probe.parent.mkdir(parents=True, exist_ok=True)
        probe.write_text(json.dumps({
            'state': 'fallback_active' if auto_fallback else 'starting',
            'crash_count': crash_count,
            'app_version': cur_version,
            'pid': os.getpid(),
            'ts': now,
        }), encoding='utf-8')
    except OSError:
        pass
    if auto_fallback:
        os.environ['VWA_RENDER_FALLBACK'] = '1'
    else:
        os.environ.pop('VWA_RENDER_FALLBACK', None)
    return auto_fallback, auto_fallback


def _mark_graphics_probe_ok(root=None, *, auto_fallback: bool = False):
    if auto_fallback:
        probe = _startup_probe_path(root)
        try:
            probe.parent.mkdir(parents=True, exist_ok=True)
            probe.write_text(json.dumps({
                'state': 'fallback_confirmed',
                'app_version': _current_app_version(),
                'pid': os.getpid(),
                'ts': time.time(),
            }), encoding='utf-8')
        except OSError:
            pass
        return
    _clear_graphics_probe(root)


def _clear_graphics_probe(root=None):
    from vwa.ui.quick_runtime import clear_graphics_probe
    clear_graphics_probe(effective_data_root(ROOT) if root is None else root)


def _ensure_fresh_qml_disk_cache(root: Path, qt_version: str) -> None:
    """Purge stale Qt .qmlc bytecode when QML sources or Qt version change (PM-056)."""
    if os.environ.get('VWA_TESTING') == '1':
        return
    try:
        import hashlib
        import shutil

        qml_root = Path(root) / 'src/quick_ui'
        if not qml_root.is_dir():
            return
        cache_base = effective_data_root(root) / 'cache'
        qmlcache_dir = cache_base / 'qmlcache'
        if not qmlcache_dir.is_dir():
            return
        digest = hashlib.sha256(f'{qt_version}\n'.encode('utf-8'))
        for qml_file in sorted(qml_root.rglob('*.qml')):
            st = qml_file.stat()
            rel = qml_file.relative_to(qml_root).as_posix()
            digest.update(f'{rel}:{st.st_size}:{st.st_mtime_ns}\n'.encode('utf-8'))
        fingerprint = digest.hexdigest()[:24]
        stamp_path = cache_base / 'vwa-qmlcache-stamp.txt'
        previous = stamp_path.read_text(encoding='utf-8').strip() if stamp_path.is_file() else ''
        if previous != fingerprint:
            shutil.rmtree(qmlcache_dir, ignore_errors=True)
            cache_base.mkdir(parents=True, exist_ok=True)
            stamp_path.write_text(fingerprint, encoding='utf-8')
    except (OSError, ImportError, RuntimeError):
        pass


def _system_reduce_motion():
    if os.name != 'nt':
        return False
    animation = ctypes.c_int()
    ok = ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(animation), 0)
    return bool(ok and not animation.value)


def apply_ui_font(app):
    from PySide6.QtGui import QFont, QFontDatabase

    family = 'Microsoft YaHei UI'
    if os.name == 'nt' and app.platformName() == 'offscreen' and not QFontDatabase.hasFamily(family):
        # The FreeType offscreen platform does not discover the UI face in this collection.
        directory = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Fonts'
        for filename in ('msyh.ttc', 'msyhbd.ttc'):
            font_file = directory / filename
            if font_file.is_file():
                QFontDatabase.addApplicationFont(str(font_file))
    font = QFont(family)
    font.setStyleHint(QFont.StyleHint.SansSerif)
    app.setFont(font)


def _install_catalog_translator(app):
    """Let Qt's qsTr use the same catalog as controller.text."""
    from PySide6.QtCore import QTranslator
    from vwa.app.i18n import catalog, current_language

    if hasattr(app, '_vwa_catalog_translator'):
        return

    class CatalogTranslator(QTranslator):
        def isEmpty(self):
            return False

        def translate(self, context, sourceText, disambiguation=None, n=-1):
            return catalog(current_language()).get(sourceText)

    translator = CatalogTranslator(app)
    app.installTranslator(translator)
    app._vwa_catalog_translator = translator


def create_workspace(app, *, root=ROOT, show=True, viewport=None, scale=None, defer_song_apply=False,
                     appearance=None, splash=False):
    """Construct the same window for interactive launch, smoke and native QA."""
    from PySide6.QtCore import QSize, Qt, QUrl
    from PySide6.QtGui import QIcon
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuickControls2 import QQuickStyle

    from vwa.app.vwa_config import load_appearance
    from vwa.app.i18n import set_language, tr
    from vwa.ui.quick_bridge import QuickBridge
    from vwa.ui.quick_tuning_canvas import register_tuning_painters
    from vwa.ui.quick_audio_graphs import register_audio_graphs
    from vwa.ui.quick_icon_provider import VwaIconProvider
    from vwa.ui.quick_window_modes import WindowModes

    if appearance is None:
        appearance = load_appearance()
    set_language(appearance['ui_language'])
    _install_catalog_translator(app)
    if QQuickStyle.name() != 'VwaControls':
        QQuickStyle.setStyle('VwaControls')
    apply_ui_font(app)
    assets = root / 'assets'
    for name in ('app.ico', 'app.png', 'moonlight-background.png'):
        if not (assets / name).is_file():
            raise FileNotFoundError(f'Missing Quick asset: {assets / name}')
    # Legacy in-place upgrades start Python via an extended Windows path.
    # Qt resolves relative JS imports against the URL, where "?" becomes %3F.
    # Keep native paths for Python I/O and convert only Qt resource paths.
    qt_assets = strip_extended_prefix(assets)
    qt_ui = strip_extended_prefix(root / 'src/quick_ui')
    app.setWindowIcon(QIcon(strip_extended_prefix(assets / 'app.ico')))
    register_tuning_painters()
    register_audio_graphs()
    engine = QQmlApplicationEngine()
    engine.addImageProvider('vwa-icon', VwaIconProvider(root))
    engine.addImportPath(qt_ui)
    if splash:
        report_splash(58, tr('正在读取配置与工程索引'))
    controller = QuickBridge(appearance)
    try:
        ui_state = None
        if os.environ.get('VWA_TESTING') != '1':
            from vwa.state.ui_state import VALID_RESTORE_ROUTES, load_ui_state
            ui_state = load_ui_state(effective_data_root(root))
            raw_route = ui_state.get('last_page')
            route = raw_route if isinstance(raw_route, str) and raw_route in VALID_RESTORE_ROUTES else 'processing'
            controller.restore_shell('processing' if controller.isStageTool(route) else route,
                                     defer_song_apply=defer_song_apply)
        engine.rootContext().setContextProperty('quickTranslation', controller)
        display = app.primaryScreen().availableGeometry()
        initial = viewport or (max(1, min(1440, display.width() - 42)),
                               max(1, min(900, display.height() - 54)))
        restored_geo = None
        if show and viewport is None and ui_state is not None:
            from vwa.state.ui_state import clamp_window_geometry
            screens = [
                (s.availableGeometry().x(), s.availableGeometry().y(),
                 s.availableGeometry().width(), s.availableGeometry().height())
                for s in app.screens()
            ]
            restored_geo = clamp_window_geometry(ui_state.get('window'), screens)
            if restored_geo is not None:
                initial = (restored_geo['width'], restored_geo['height'])
        hardware_effects = (
            os.environ.get('VWA_RENDER_FALLBACK') != '1'
            and os.environ.get('QSG_RHI_BACKEND', '').lower() != 'software'
            and os.environ.get('QT_QUICK_BACKEND', '').lower() != 'software'
            and str((appearance or {}).get('render_backend') or '').lower() != 'software'
        )
        wait_for_page = show and splash and report_splash(80, tr('正在加载工作区'))
        engine.setInitialProperties({
            'controller': controller,
            'assets': QUrl.fromLocalFile(qt_assets + '/'),
            'initialWidth': initial[0],
            'initialHeight': initial[1],
            'initialScale': (scale or 0) / 100,
            'initialReducedMotion': _system_reduce_motion(),
            'systemDark': app.styleHints().colorScheme() == Qt.ColorScheme.Dark,
            'hardwareEffects': hardware_effects,
            'showWindow': show and not wait_for_page,
            'waitForPage': wait_for_page,
            'maximizeOnReveal': bool(restored_geo and restored_geo.get('maximized')),
        })
        engine.load(QUrl.fromLocalFile(qt_ui + '/Main.qml'))
        if not engine.rootObjects():
            raise RuntimeError('Quick workspace could not load quick_ui/Main.qml.')
        window = engine.rootObjects()[0]
        if hardware_effects and hasattr(window, 'sceneGraphInitialized'):
            def _sync_rhi_hardware_effects():
                try:
                    from PySide6.QtQuick import QSGRendererInterface
                    iface = window.rendererInterface()
                    if iface is not None and iface.graphicsApi() == QSGRendererInterface.GraphicsApi.Software:
                        window.setProperty('hardwareEffects', False)
                except (ImportError, RuntimeError, AttributeError):
                    pass
            try:
                window.sceneGraphInitialized.connect(_sync_rhi_hardware_effects, Qt.ConnectionType.QueuedConnection)
            except (RuntimeError, TypeError):
                pass
        if restored_geo is not None:
            try:
                window.setPosition(restored_geo['x'], restored_geo['y'])
                if restored_geo.get('maximized') and not wait_for_page:
                    window.showMaximized()
            except RuntimeError:
                pass
        modes = WindowModes(app, window, QSize(*initial), restored=restored_geo is not None,
                            fixture_viewport=viewport is not None) if show else None
        return engine, window, controller, modes
    except BaseException:
        controller.close()
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--quick-runtime', type=Path)
    parser.add_argument('--software', action='store_true')
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--smoke-test', action='store_true')
    parser.add_argument('--desktop', action='store_true', help=argparse.SUPPRESS)
    options = parser.parse_args(argv)
    from vwa.app.operation_diagnostics import close_journal
    from vwa.app.process_control import terminate_all_managed_jobs

    check_mode = options.check or options.smoke_test
    guard, exit_code = None, None
    owns_probe = False
    auto_fallback = False
    global _LAST_CLOSE_HAD_STRAGGLERS, _STARTUP_APPEARANCE
    _LAST_CLOSE_HAD_STRAGGLERS = False
    _STARTUP_APPEARANCE = None
    try:
        data_root = effective_data_root(ROOT)
        os.environ['QML_DISK_CACHE_PATH'] = str(data_root / 'cache/qmlcache')
        runtime = configure_quick_runtime(ROOT, options.quick_runtime, software=options.software)
        if not options.check:
            def _probe_live_instance():
                try:
                    return _probe_existing_instance(data_root)
                except Exception as exc:
                    _LOG.debug('Existing VWA instance probe failed: %s', exc)
                    return False

            try:
                guard = acquire_application_lock(data_root, is_live_peer=_probe_live_instance)
            except TypeError:
                guard = acquire_application_lock(data_root)
            if guard is None:
                from PySide6.QtCore import QCoreApplication

                ipc_app = QCoreApplication.instance()
                if ipc_app is None:
                    ipc_app = QCoreApplication([sys.argv[0]])
                activated = _notify_running_instance(data_root)
                print('助手已在运行，已唤醒已有窗口。' if activated else '助手已在运行，请使用已打开的窗口。', flush=True)
                if not activated and options.desktop and os.name == 'nt' and os.environ.get('VWA_TESTING') != '1':
                    try:
                        ctypes.windll.user32.MessageBoxW(
                            0,
                            'VWA 已在运行，但无法自动唤醒已有窗口。\n请先检查任务栏或任务管理器中的 VWA 进程后重试。',
                            'VWA',
                            0x00000040,
                        )
                    except (OSError, AttributeError):
                        pass
                return 2
        owns_probe = not check_mode and os.environ.get('VWA_TESTING') != '1'
        from vwa.app.vwa_config import load_appearance
        appearance = load_appearance()
        use_software, auto_fallback = _begin_graphics_probe(
            data_root, requested_software=options.software, check_mode=check_mode,
            appearance=appearance,
        )
        if use_software:
            os.environ['QT_QUICK_BACKEND'] = 'software'
        if owns_probe:
            report_splash(35, '正在初始化软件渲染引擎' if use_software else '正在初始化界面引擎')
        _STARTUP_APPEARANCE = appearance
        try:
            exit_code = _run_workspace(options, runtime, check_mode, auto_fallback, owns_probe)
        finally:
            _STARTUP_APPEARANCE = None
        return exit_code
    finally:
        try:
            terminate_all_managed_jobs()
            data_root = effective_data_root(ROOT)
            if owns_probe and exit_code == 0:
                _mark_graphics_probe_ok(data_root, auto_fallback=auto_fallback)
            if guard is not None:
                guard.unlock()
        finally:
            close_journal(effective_data_root(ROOT))
        if (_LAST_CLOSE_HAD_STRAGGLERS and not check_mode
                and os.environ.get('VWA_TESTING') != '1'):
            try:
                if sys.stdout is not None:
                    sys.stdout.flush()
                if sys.stderr is not None:
                    sys.stderr.flush()
            except OSError:
                pass
            os._exit(int(exit_code or 0))


def _run_workspace(options, runtime, check_mode, auto_fallback, owns_probe):
    from PySide6.QtCore import QObject, QCoreApplication, QEvent, QTimer, QtMsgType, qInstallMessageHandler, qVersion
    from PySide6.QtGui import QGuiApplication

    from vwa.app.operation_diagnostics import journal_for

    appearance = _STARTUP_APPEARANCE

    data_root = effective_data_root(ROOT)
    journal = journal_for(data_root)
    app = QGuiApplication([sys.argv[0]])
    app.setApplicationName('VWA')
    _ensure_fresh_qml_disk_cache(ROOT, qVersion())
    warnings = []
    qt_raw_count = 0
    previous_exception_hook = sys.excepthook

    def message_handler(kind, _context, message):
        nonlocal qt_raw_count
        level = {QtMsgType.QtWarningMsg: 'warning', QtMsgType.QtCriticalMsg: 'critical',
                 QtMsgType.QtFatalMsg: 'fatal'}.get(kind)
        if level:
            if check_mode:
                warnings.append(message)
            else:
                journal.event('qt_warning', kind='qt', code='qt', level=level)
        if sys.stderr is not None and (check_mode or level == 'fatal' or (level and qt_raw_count < 30)):
            qt_raw_count += 1
            print(message, file=sys.stderr, flush=True)

    def exception_hook(error_type, error, traceback):
        journal.problem('qt', error, code='callback')
        previous_exception_hook(error_type, error, traceback)

    engine = window = controller = modes = ipc_server = taskbar = None
    exit_code = None
    qInstallMessageHandler(message_handler)
    if not check_mode:
        sys.excepthook = exception_hook
        journal.event('session_start', kind='startup')
    try:
        splash = owns_probe and not check_mode and splash_active() and app.platformName() != 'offscreen'
        engine, window, controller, modes = create_workspace(app, show=not options.check, splash=splash,
                                                             defer_song_apply=not check_mode,
                                                             appearance=appearance)
        if not check_mode:
            ipc_server = _start_instance_server(window, data_root)
            first_frame = False

            def started():
                nonlocal first_frame
                if first_frame or (splash and not window.property('showWindow')):
                    return
                first_frame = True
                window.frameSwapped.disconnect(started)
                if splash:
                    from vwa.app.i18n import tr
                    report_splash(100, tr('工作区已就绪'))
                    close_splash()
                if owns_probe:
                    _mark_graphics_probe_ok(data_root, auto_fallback=auto_fallback)
                QTimer.singleShot(0, controller.apply_restored_song)

            from PySide6.QtCore import Qt
            window.frameSwapped.connect(started, Qt.ConnectionType.QueuedConnection)
            if app.platformName() == 'offscreen':
                QTimer.singleShot(3000, started)
            if auto_fallback:
                journal.event('qt_warning', kind='startup', code='device', level='warning')
            if os.environ.get('VWA_TESTING') != '1':
                try:
                    from vwa.ui.win_taskbar import TaskbarProgress
                    taskbar = TaskbarProgress(int(window.winId()))
                    taskbar.bind(controller)
                    if modes is not None:
                        modes.attach_taskbar(taskbar)
                except (RuntimeError, ValueError, TypeError):
                    taskbar = None
        print(f'VWA Quick · Qt {qVersion()} · {runtime}', flush=True)
        if options.check:
            # Read the live shell so merged routes and full-stage tools are checked once.
            stage = window.findChild(QObject, 'shellPages')
            loaders = [item for item in stage.childItems() if item.objectName().startswith('shellLoader_')]
            if not loaders:
                raise RuntimeError('Quick workspace has no page loaders.')
            for loader in loaders:
                route = loader.property('route')
                controller.state.navigate(route)
                controller.navigationChanged.emit()
                # PageLoader is asynchronous: wait for the target component to be
                # incubated instead of assuming the old synchronous setSource result.
                deadline = time.monotonic() + 8.0
                while time.monotonic() < deadline and loader.property('item') is None:
                    app.processEvents()
                    time.sleep(0.01)
                app.processEvents()
                if loader.property('item') is None:
                    raise RuntimeError(f'Quick workspace could not load route: {route}')
            if warnings:
                raise RuntimeError('Quick runtime or QML check reported warnings:\n' + '\n'.join(warnings[:12]))
            print(f'Quick runtime, assets, {len(loaders)} workspaces are ready.', flush=True)
            return 0
        if options.smoke_test:
            controller.navigate('components')
            deadline = QTimer()
            deadline.setSingleShot(True)
            deadline.timeout.connect(lambda: app.exit(3))
            deadline.start(12000)
            smoke_finished = False
            smoke_refreshed = False

            def complete_smoke():
                nonlocal smoke_finished
                if smoke_finished or not smoke_refreshed or controller.loading:
                    return
                smoke_finished = True
                deadline.stop()
                if warnings or controller.notice or controller.componentModel.rowCount() < 1:
                    app.exit(3)
                    return
                print(f'Quick GUI ready; {controller.componentModel.rowCount()} component rows loaded.', flush=True)
                app.quit()

            def start_smoke_refresh():
                nonlocal smoke_refreshed
                smoke_refreshed = True
                controller.refresh()
                QTimer.singleShot(150, complete_smoke)

            # Loading follows the catalog lane, which can finish after the
            # initial 150 ms check without changing global activity.
            controller.componentWorkChanged.connect(complete_smoke)
            QTimer.singleShot(120, start_smoke_refresh)
        else:
            QTimer.singleShot(320, controller.refresh)
            QTimer.singleShot(1200, controller.begin_optional_startup)
        exit_code = app.exec()
        return exit_code
    finally:
        if not check_mode and window is not None and os.environ.get('VWA_TESTING') != '1':
            try:
                from PySide6.QtGui import QWindow
                from vwa.ui.quick_window_modes import normal_window_geometry
                maximized = window.visibility() == QWindow.Visibility.Maximized
                geo = normal_window_geometry(window)
                controller.save_window_state(
                    {
                        'window': {
                            'x': int(geo['x']),
                            'y': int(geo['y']),
                            'width': int(geo['width']),
                            'height': int(geo['height']),
                            'maximized': bool(maximized),
                        },
                        'last_page': str(window.property('workPage') or 'processing'),
                    }
                )
            except (OSError, RuntimeError, ValueError, TypeError):
                pass
        if taskbar is not None:
            taskbar.close()
        if ipc_server is not None:
            ipc_server.close()
        if modes is not None:
            modes.close()
        if controller is not None:
            global _LAST_CLOSE_HAD_STRAGGLERS
            _LAST_CLOSE_HAD_STRAGGLERS = bool(controller.close())
        if engine is not None:
            engine.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        sys.excepthook = previous_exception_hook
        qInstallMessageHandler(None)
        if not check_mode and exit_code is not None:
            journal.event('session_end', kind='startup', state='succeeded' if not exit_code else 'failed',
                          exit_code=exit_code & 0xffffffff)
