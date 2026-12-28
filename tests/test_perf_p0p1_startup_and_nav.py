"""Startup dependency boundaries and offscreen navigation regressions."""
import ast
import builtins
from importlib.util import find_spec
import json
import os
from pathlib import Path
import sys
import tempfile
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
HAS_PYSIDE6 = find_spec('PySide6') is not None


class StartupTests(unittest.TestCase):
    def test_registration_imports(self):
        for name in ('quick_tuning_canvas', 'quick_audio_graphs', 'quick_bridge'):
            tree = ast.parse((ROOT / 'src/vwa/ui' / (name + '.py')).read_text('utf8'))
            for node in tree.body:
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    self.assertNotRegex(ast.unparse(node),
                                        'numpy|quick_gpu_geom|component_operations|task_actions_service')

    def test_accelerator_cache(self):
        from vwa.state.workspace_settings import ShellAccelerator
        state = SimpleNamespace(runtime='cpu', rows=[])
        badge = ShellAccelerator()
        with patch('vwa.state.workspace_settings.load_config', return_value={}) as config, \
                patch('vwa.preparation.ort_webgpu_runtime.status', return_value={}) as status, \
                patch('vwa.app.gpu_backend.describe_shell_accelerator') as describe:
            badge.get(state, None)
            badge.get(state, None)
            config.assert_called_once_with(False)
            status.assert_called_once_with()
            badge.invalidate()
            badge.get(state, SimpleNamespace(settings={'gpu_backend': 'cpu'}))
            self.assertEqual(describe.call_args.args, ('cpu',))
            state.rows = [{'id': 'roformer_onnx', 'status': 'ready'}]
            badge.get(state, None)
            self.assertTrue(describe.call_args.kwargs['webgpu_runtime_ready'])
            self.assertEqual(describe.call_count, 3)

    @unittest.skipUnless(find_spec('scipy'), 'SciPy reference unavailable')
    def test_response(self):
        import numpy as np
        from scipy.signal import iirnotch, sosfreqz
        from vwa.mixdown import mixdown_nodes as eq

        rate = 48000
        grid = np.geomspace(10, 20000, 1024)
        rows = [eq._sos_row(eq.biquad_coefficients(
            dict(type=kind, freq_hz=950, gain_db=6, q=0.8, enabled=True), rate))
            for kind in eq.BAND_TYPES]
        # Add low-pass and notch sections outside the editor's four band types.
        rows.extend(([.25, .5, .25, 1., 0., 0.], np.concatenate(iirnotch(1200, 8, fs=rate))))
        original = builtins.__import__

        def checked(name, *args, **kwargs):
            self.assertNotEqual(name.split('.')[0], 'scipy')
            return original(name, *args, **kwargs)

        for sections in [[row] for row in rows] + [rows]:
            _, response = sosfreqz(sections, worN=grid, fs=rate)
            with patch.object(builtins, '__import__', checked):
                actual = eq._sos_response_db(sections, grid, rate)
            np.testing.assert_allclose(actual, 20 * np.log10(abs(response)), atol=1e-10, rtol=0)


@unittest.skipUnless(HAS_PYSIDE6, 'Qt 6 unavailable')
class NavigationTests(unittest.TestCase):
    def test_lazy_routes(self):
        from PySide6.QtCore import QObject, Qt, QUrl, qInstallMessageHandler
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtTest import QTest

        data_tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(data_tmp.cleanup)
        env_patch = patch.dict(os.environ, {'VWA_DATA_DIR': data_tmp.name})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        import vwa.app.vwa_paths as vwa_paths
        data_root_patch = patch.object(vwa_paths, 'DATA_ROOT', Path(data_tmp.name))
        data_root_patch.start()
        self.addCleanup(data_root_patch.stop)
        from vwa.ui.quick_app import create_workspace

        app = QGuiApplication.instance() or QGuiApplication([])
        warnings = []
        old = qInstallMessageHandler(lambda k, c, msg: warnings.append(msg) if '.qml' in msg else None)
        self.addCleanup(qInstallMessageHandler, old)
        engine, window, bridge, modes = create_workspace(app, root=ROOT, viewport=(1440, 900), scale=100,
                                                       defer_song_apply=True)

        def item(name):
            return window.findChild(QObject, name)

        def wait(condition):
            deadline = monotonic() + 20
            while not condition() and monotonic() < deadline:
                QTest.qWait(15)
            self.assertTrue(condition(), warnings[:4])

        def ready(route):
            loader = item('shellLoader_' + route)
            return loader and loader.property('visible') and loader.property('item')

        try:
            wait(lambda: ready('processing'))
            self.assertNotIn('numpy', sys.modules)
            self.assertIsNone(item('shellSpotlight'))
            self.assertIsNone(item('shellSongPopover'))
            item('shellSongButton').clicked.emit()
            wait(lambda: item('shellSongPopover').property('visible'))
            QTest.keyClick(window, Qt.Key_K, Qt.ControlModifier)
            wait(lambda: item('shellSpotlight') and item('shellSpotlight').property('visible'))
            item('shellSpotlight').close()
            bridge.support.showDiagnostics()
            wait(lambda: item('diagnosticsDialog') and item('diagnosticsDialog').property('visible'))
            item('diagnosticsDialog').close()
            QTest.qWait(150)
            bridge.support.showDiagnostics()
            wait(lambda: item('diagnosticsDialog').property('visible'))
            item('diagnosticsDialog').close()
            bridge.navigate('audio_mixdown', skip_song_apply=True)
            wait(lambda: ready('audio_mixdown'))
            item('mixdownPage').setTab(3)
            wait(lambda: item('mixdownAlignmentRuler') and item('mixdownAlignmentRuler').isVisible())
            QTest.qWait(50)
            self.assertGreater(item('mixdownAlignmentRuler').height(), 0)
            self.assertLessEqual(item('mixdownAlignmentRuler').height(), 40)
            self.assertGreaterEqual(item('laneViewport').height(), 120)
            self.assertNotIn('scipy', sys.modules)
            bridge.navigate('tuning', skip_song_apply=True)
            wait(lambda: ready('tuning'))
            for name in ('tuningTimelineCanvas', 'tuningInlineDistillCard', 'tuningRenderDiffCard',
                         'tuningLyricBatchDialog'):
                self.assertIsNone(item(name))
            board = bridge.tuning.styleBoard
            snapshot = {'entries': [{'type': 'style_recipe', 'id': 'audit', 'version': '1.0.0', 'name': 'Audit'}]}
            with patch.object(bridge.tuning._library, 'snapshot', return_value=snapshot) as refresh:
                item('launcherStyleLibrary').clicked.emit()
                wait(lambda: item('tuningInlineDistillCard') and item('tuningInlineDistillCard').isVisible())
                wait(lambda: board.boardLibrary == snapshot['entries'])
                refresh.assert_called()
            item('tuningCloseInlineDistill').clicked.emit()
            from tests.factories import sample_svp_dict as _sample_svp_dict
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                path = Path(tmp) / 'perf.svp'
                path.write_text(json.dumps(_sample_svp_dict()), 'utf8')
                bridge.tuning.chooseProject(QUrl.fromLocalFile(str(path)))
                wait(lambda: item('tuningTimelineCanvas') and not bridge.tuning.worker.kind)
                for tab in (1, 2, 0):
                    item('tuningTabs').activated.emit(tab)
                    self.assertEqual(item('tuningPage').property('workspaceTab'), tab)
                    if tab == 1:
                        wait(lambda: item('applyPhraseStyle') and item('applyPhraseStyle').isVisible()
                             and item('tuningHostCapabilityCard') and item('tuningHostCapabilityCard').isVisible()
                             and item('tuningHostCapabilityCard').width() > 0)
                        QTest.qWait(30)
                        from PySide6.QtCore import QPointF
                        src = item('phraseSource')
                        btn = item('applyPhraseStyle')
                        host = item('tuningHostCapabilityCard')
                        self.assertGreater(src.width(), 200)
                        self.assertGreater(host.width(), 200)
                        self.assertGreater(btn.mapToScene(QPointF(0, 0)).y(),
                                           src.mapToScene(QPointF(0, 0)).y() + src.height() + 40)
                        self.assertGreater(host.mapToScene(QPointF(0, 0)).x(),
                                           src.mapToScene(QPointF(0, 0)).x() + src.width() - 20)
                    if tab == 2:
                        self.assertTrue(item('tuningRenderDiffCard').isVisible())
                QTest.keyClick(window, Qt.Key_L, Qt.ControlModifier)
                wait(lambda: item('tuningLyricBatchDialog') and item('tuningLyricBatchDialog').isVisible())
                routes = ('chorus', 'updates', 'audio_mixdown', 'tuning', 'processing')
                for route in routes * 5:
                    bridge.navigate(route, skip_song_apply=True)
                    app.processEvents()
                    self.assertLessEqual(sum(bool(ready(key)) for key in routes), 1)
                wait(lambda: ready('processing'))
        finally:
            window.hide()
            modes.close()
            bridge.close()
            engine.deleteLater()
            QTest.qWait(100)
        self.assertFalse(warnings, warnings[:5])


if __name__ == '__main__':
    unittest.main()
