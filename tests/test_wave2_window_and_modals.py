"""Wave 2B-2 regression suite: Win32 frameless host, modal dialog races, QML animations, and async startup."""

from __future__ import annotations

import ast
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('VWA_TESTING', '1')

from PySide6.QtCore import QCoreApplication, QSize, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QWindow
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtTest import QTest

from vwa import APP_ROOT
from vwa.ui import quick_window_modes as qwm
from vwa.ui.quick_bridge import QuickBridge
from vwa.ui.quick_ux_hub import QuickUxHub
from vwa.ui.win_taskbar import TaskbarProgress, taskbar_created_message_id


def _ensure_app() -> QGuiApplication:
    app = QGuiApplication.instance()
    if app is None:
        app = QGuiApplication([sys.argv[0]])
    return app


class Win32FramelessMathTests(unittest.TestCase):
    def test_maximized_inset_scales_with_dpi_and_autohide_edges(self):
        # 100% DPI: frame=4, padded=4 -> 8px each side
        self.assertEqual(qwm.compute_maximized_inset(4, 4, 4), (8, 8, 8, 8))
        # 125% DPI: frame=5, padded=5 -> 10px each side
        self.assertEqual(qwm.compute_maximized_inset(5, 5, 5), (10, 10, 10, 10))
        # 150% DPI: frame=6, padded=6 -> 12px each side, plus bottom auto-hide taskbar
        self.assertEqual(
            qwm.compute_maximized_inset(6, 6, 6, autohide_edge=qwm.ABE_BOTTOM),
            (12, 12, 12, 14),
        )
        self.assertEqual(
            qwm.compute_maximized_inset(6, 6, 6, autohide_edge=qwm.ABE_LEFT),
            (14, 12, 12, 12),
        )
        self.assertEqual(
            qwm.compute_maximized_inset(6, 6, 6, autohide_edge=qwm.ABE_TOP),
            (12, 14, 12, 12),
        )
        self.assertEqual(
            qwm.compute_maximized_inset(6, 6, 6, autohide_edge=qwm.ABE_RIGHT),
            (12, 12, 14, 12),
        )

    def test_classify_resize_hit_eight_directions_and_client_passthrough(self):
        left, top, right, bottom = 100, 100, 1100, 700
        # 100% DPI (border=6, corner=10)
        self.assertEqual(qwm.classify_resize_hit(102, 102, left, top, right, bottom, dpi=96), qwm.HTTOPLEFT)
        self.assertEqual(qwm.classify_resize_hit(1098, 102, left, top, right, bottom, dpi=96), qwm.HTTOPRIGHT)
        self.assertEqual(qwm.classify_resize_hit(102, 698, left, top, right, bottom, dpi=96), qwm.HTBOTTOMLEFT)
        self.assertEqual(qwm.classify_resize_hit(1098, 698, left, top, right, bottom, dpi=96), qwm.HTBOTTOMRIGHT)
        self.assertEqual(qwm.classify_resize_hit(102, 400, left, top, right, bottom, dpi=96), qwm.HTLEFT)
        self.assertEqual(qwm.classify_resize_hit(1098, 400, left, top, right, bottom, dpi=96), qwm.HTRIGHT)
        self.assertEqual(qwm.classify_resize_hit(500, 102, left, top, right, bottom, dpi=96), qwm.HTTOP)
        self.assertEqual(qwm.classify_resize_hit(500, 698, left, top, right, bottom, dpi=96), qwm.HTBOTTOM)
        # Interior & titlebar buttons return 0 so Qt dispatches them normally
        self.assertEqual(qwm.classify_resize_hit(500, 120, left, top, right, bottom, dpi=96), 0)
        self.assertEqual(qwm.classify_resize_hit(500, 400, left, top, right, bottom, dpi=96), 0)
        # 150% DPI scales border to 9px: x=107 is still HTLEFT
        self.assertEqual(qwm.classify_resize_hit(107, 400, left, top, right, bottom, dpi=144), qwm.HTLEFT)
        self.assertEqual(qwm.classify_resize_hit(120, 400, left, top, right, bottom, dpi=144), 0)

    def test_window_modes_suppresses_fit_during_size_move(self):
        app = _ensure_app()
        window = QWindow()
        window.setFlags(window.flags() | Qt.WindowType.FramelessWindowHint)
        window.resize(1200, 760)
        modes = qwm.WindowModes(app, window, QSize(1200, 760), restored=True)
        self.addCleanup(modes.close)

        class _FakeFilter:
            in_size_move = True

            def detach(self):
                pass

        modes.native_filter = _FakeFilter()
        with patch.object(window, 'resize') as mock_resize:
            modes.fit_normal_window()
            mock_resize.assert_not_called()

    def test_taskbar_rebind_safe_when_disabled_or_testing(self):
        msg_id = taskbar_created_message_id()
        self.assertIsInstance(msg_id, int)
        tb = TaskbarProgress(hwnd=0, enabled=False)
        self.assertFalse(tb.rebind())
        tb.close()
        self.assertFalse(tb.rebind(12345))


class ModalAndAsyncStartupTests(unittest.TestCase):
    def setUp(self):
        self.app = _ensure_app()

    def test_cancel_pending_exit_clears_sticky_exit_flag(self):
        bridge = QuickBridge({'ui_language': 'zh-CN', 'theme': 'dark'})
        self.addCleanup(bridge.close)
        close_emits = []
        bridge.closeReady.connect(lambda: close_emits.append(True))

        bridge._exit_when_idle = True
        bridge.cancelPendingExit()
        self.assertFalse(bridge._exit_when_idle)

        # Emitting operation activity when idle must NOT fire closeReady after cancelPendingExit.
        bridge._refresh_activity()
        self.assertEqual(close_emits, [])

    def test_dml_adapter_choices_and_ux_hub_getters_do_not_block_main_thread(self):
        bridge = QuickBridge({'ui_language': 'zh-CN', 'theme': 'dark'})
        self.addCleanup(bridge.close)
        with patch('vwa.state.task_actions_service.dml_adapter_choices', return_value=[
            {'label': '自动选择', 'value': 'auto'},
            {'label': 'GPU 0', 'value': 0},
        ]) as mock_dml:
            initial = bridge.dmlAdapterChoices
            self.assertEqual(initial[0]['value'], 'auto')
            # Wait briefly for background lane to deliver full choices.
            for _ in range(30):
                self.app.processEvents()
                if len(bridge.dmlAdapterChoices) >= 2:
                    break
                QTest.qWait(20)
            self.assertGreaterEqual(len(bridge.dmlAdapterChoices), 2)
            mock_dml.assert_called_once()

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            hub = QuickUxHub(bridge, root=Path(tmp))
            with patch('vwa.mixdown.audio_device_recovery.list_wasapi_devices', return_value=[
                {'index': 0, 'name': 'Speakers', 'is_default': True},
            ]) as mock_wasapi:
                devices = hub.audioOutputDevices
                self.assertEqual(devices[0]['index'], -1)
                # Under VWA_TESTING=1, getter does not synchronously enumerate WASAPI.
                mock_wasapi.assert_not_called()
                hub.refreshAudioDevices()
                for _ in range(30):
                    self.app.processEvents()
                    if len(hub.audioOutputDevices) >= 2:
                        break
                    QTest.qWait(20)
                self.assertEqual(len(hub.audioOutputDevices), 2)
                self.assertEqual(hub.audioOutputDevices[1]['name'], 'Speakers')
            recent = hub.recentItems
            self.assertEqual(recent, [])

    def test_no_eager_top_level_numpy_in_piano_tone_or_soxr_in_chorus_pitch(self):
        piano_tree = ast.parse((APP_ROOT / 'src/vwa/ui/quick_piano_tone.py').read_text(encoding='utf-8'))
        piano_top_imports = {
            alias.name.split('.')[0]
            for node in piano_tree.body
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        self.assertNotIn('numpy', piano_top_imports)

        dsp_tree = ast.parse((APP_ROOT / 'src/vwa/chorus/chorus_pitch_dsp.py').read_text(encoding='utf-8'))
        dsp_top_imports = {
            alias.name.split('.')[0]
            for node in dsp_tree.body
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        self.assertNotIn('soxr', dsp_top_imports)

        quick_app_src = (APP_ROOT / 'src/vwa/ui/quick_app.py').read_text(encoding='utf-8')
        self.assertNotIn('ensure_scipy_loaded', quick_app_src)

    def test_ui_dialog_open_after_closed_and_qml_modal_hygiene(self):
        engine = QQmlEngine()
        engine.addImportPath(str(APP_ROOT / 'src/quick_ui'))
        comp = QQmlComponent(engine)
        comp.setData(
            b"""
            import QtQuick
            import QtQuick.Controls
            import VwaTheme
            ApplicationWindow {
                id: win
                width: 400; height: 300; visible: false
                property int fired: 0
                UiDialog {
                    id: dlg
                    theme: VwaTheme
                }
                function trigger() {
                    dlg.openAfterClosed(() => { win.fired += 1 })
                }
            }
            """,
            QUrl.fromLocalFile(str(APP_ROOT / 'src/quick_ui/_inline_modal_test.qml')),
        )
        self.assertEqual(comp.status(), QQmlComponent.Status.Ready, comp.errorString())
        win = comp.create()
        self.assertIsNotNone(win)
        try:
            win.trigger()
            for _ in range(10):
                QCoreApplication.processEvents()
                if win.property('fired') == 1:
                    break
                QTest.qWait(10)
            self.assertEqual(win.property('fired'), 1)
        finally:
            win.deleteLater()
            QCoreApplication.processEvents()

        # Verify Main.qml defines independent allowClose / closingAnimRunning & disables Windows resize grips.
        main_qml = (APP_ROOT / 'src/quick_ui/Main.qml').read_text(encoding='utf-8')
        self.assertIn('property bool allowClose: false', main_qml)
        self.assertIn('property bool closingAnimRunning: false', main_qml)
        self.assertIn('Qt.platform.os !== "windows"', main_qml)
        self.assertIn('controller.cancelPendingExit()', main_qml)


if __name__ == '__main__':
    unittest.main()
