"""Wave 4.2 regression tests: GPU curve/graph rendering, orjson, icon provider, compute worker."""
from __future__ import annotations

import math
import os
from pathlib import Path
import sys
import threading
import time
import unittest

import numpy as np

APP = Path(__file__).resolve().parents[1]
SRC = APP / 'src'
for p in (str(SRC), str(APP)):
    if p not in sys.path:
        sys.path.insert(0, p)


class FastJsonAndBinaryCodecTests(unittest.TestCase):
    def test_fast_json_roundtrip_bom_and_nan_rejection(self):
        from vwa.app.vwa_io import fast_json_dumps_bytes, fast_json_loads

        payload = {'name': '调音测试', 'notes': [60, 62, 64], 'nested': {'ok': True, 'val': 1.25}}
        compact = fast_json_dumps_bytes(payload, indent=False)
        pretty = fast_json_dumps_bytes(payload, indent=True, sort_keys=True)
        self.assertEqual(fast_json_loads(compact), payload)
        self.assertEqual(fast_json_loads(b'\xef\xbb\xbf' + pretty), payload)
        with self.assertRaises((TypeError, ValueError)):
            fast_json_dumps_bytes({'bad': float('nan')})

    def test_binary_f32_curve_codec_roundtrip(self):
        from vwa.app.compute_worker import pack_curves_f32, unpack_curves_f32

        a = np.column_stack([np.linspace(0.0, 10.0, 500, dtype=np.float32),
                             np.sin(np.linspace(0.0, 10.0, 500, dtype=np.float32))])
        b = np.empty((0, 2), dtype=np.float32)
        blob = pack_curves_f32({'pitch': [a], 'empty': [b]})
        decoded = unpack_curves_f32(blob)
        self.assertEqual(set(decoded.keys()), {'pitch', 'empty'})
        np.testing.assert_allclose(decoded['pitch'][0], a, rtol=0, atol=1e-6)
        self.assertEqual(decoded['empty'][0].shape, (0, 2))
        with self.assertRaises(ValueError):
            unpack_curves_f32(b'BAD!')


class ComputeWorkerSubprocessTests(unittest.TestCase):
    def test_resident_worker_ping_crash_recovery_and_cancel(self):
        from vwa.app.compute_worker import ComputeWorkerClient

        worker = ComputeWorkerClient(app_root=APP)
        try:
            res = worker.call('ping', {'echo': 'wave4.2'})
            self.assertTrue(res['ok'])
            self.assertEqual(res['echo'], 'wave4.2')
            first_pid = res['pid']
            self.assertNotEqual(first_pid, os.getpid())
            # Reuse same resident process on second call
            res2 = worker.call('ping', {'echo': 'warm'})
            self.assertEqual(res2['pid'], first_pid)
            # Simulate unexpected crash -> automatic respawn on next call
            with worker._lock:
                worker._kill_locked()
            res3 = worker.call('ping', {'echo': 'recovered'})
            self.assertTrue(res3['ok'])
            self.assertNotEqual(res3['pid'], first_pid)
            # Pre-set stop_event raises InterruptedError immediately
            stop = threading.Event()
            stop.set()
            with self.assertRaises(InterruptedError):
                worker.call('ping', {'echo': 'skip'}, stop_event=stop)
        finally:
            worker.close()
        self.assertFalse(worker.is_running)


class GpuGeometryAndQtQuickTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtGui import QGuiApplication

        cls.app = QGuiApplication.instance() or QGuiApplication(['test_wave4_2'])

    def test_decimation_preserves_envelope_and_aa_ribbon_format(self):
        from vwa.ui.quick_gpu_geom import (
            RectBatch,
            VERTEX_BYTES,
            color_rgba,
            decimate_screen_curve,
            extrude_aa_ribbon,
            extrude_area_fill,
            extrude_nodes,
            split_curve_points,
        )

        self.assertEqual(VERTEX_BYTES, 12)
        # Split handles None and NaN gaps cleanly
        segs = split_curve_points([[0.0, 1.0], [1.0, 2.0], None, [2.0, float('nan')], [3.0, 4.0], [4.0, 5.0]])
        self.assertEqual(len(segs), 2)
        self.assertEqual(len(segs[0][0]), 2)
        self.assertEqual(len(segs[1][0]), 2)

        # Decimation bounds 100k points while preserving sharp peak spikes
        n = 100_000
        sx = np.linspace(0.0, 1920.0, n, dtype=np.float32)
        sy = np.full(n, 100.0, dtype=np.float32)
        sy[33_333] = 5.0
        sy[66_666] = 295.0
        dx, dy = decimate_screen_curve(sx, sy, 1000)
        self.assertLessEqual(len(dx), 2500)
        self.assertAlmostEqual(float(dy.min()), 5.0, places=3)
        self.assertAlmostEqual(float(dy.max()), 295.0, places=3)

        # Analytical AA ribbon emits 18 verts per non-degenerate segment with outer edge alpha == 0
        rgba = color_rgba('#58b4ff')
        verts = extrude_aa_ribbon(dx, dy, 2.0, rgba, feather=0.9)
        self.assertGreater(len(verts), 18 * 500)
        self.assertEqual(len(verts) % 18, 0)
        self.assertTrue(np.all(verts['a'][0::18] == 0))
        self.assertTrue(np.all(verts['a'][6::18] == rgba[3]))
        self.assertTrue(np.all(verts['a'][17::18] == 0))

        # Dashed ribbon produces fewer segments than solid on a smooth wave
        wx = np.linspace(0.0, 400.0, 200, dtype=np.float32)
        wy = np.float32(100.0) + np.sin(wx * np.float32(0.05)) * np.float32(40.0)
        solid_w = extrude_aa_ribbon(wx, wy, 1.5, rgba)
        self.assertEqual(len(solid_w), (len(wx) - 1) * 18)
        dashed = extrude_aa_ribbon(wx, wy, 1.5, rgba, dash=(6.0, 4.0))
        self.assertGreater(len(dashed), 0)
        self.assertLess(len(dashed), len(solid_w))

        # Fill, nodes, rects
        fill = extrude_area_fill(dx[:50], dy[:50], 150.0, color_rgba('#58b4ff', 0.14))
        self.assertEqual(len(fill), 49 * 6)
        nodes = extrude_nodes(dx[:10], dy[:10], 3.0, rgba)
        self.assertEqual(len(nodes), 10 * 24)
        rb = RectBatch()
        rb.add(10, 20, 30, 40, rgba)
        rb.add(0, 0, 0, 10, rgba)  # empty ignored
        self.assertEqual(len(rb.build()), 6)

    def test_gpu_curve_and_audio_items_are_scenegraph_qquickitems_and_fast(self):
        from PySide6.QtCore import QObject
        from PySide6.QtQuick import QQuickItem, QQuickPaintedItem
        from vwa.ui.quick_audio_graphs import (
            ChorusWaveformItem,
            EqResponseItem,
            MixdownWaveformItem,
            PitchTimeGridItem,
        )
        from vwa.ui.quick_gpu_geom import split_curve_points
        from vwa.ui.quick_tuning_canvas import TuningCurvePaintItem

        for cls in (TuningCurvePaintItem, ChorusWaveformItem, MixdownWaveformItem, PitchTimeGridItem, EqResponseItem):
            self.assertTrue(issubclass(cls, QQuickItem))
            self.assertFalse(issubclass(cls, QQuickPaintedItem), f'{cls.__name__} must not be QQuickPaintedItem')

        # Benchmark 50,000-point dense pitch curve via zero-copy curveSource
        xs = np.linspace(0.0, 240.0, 50_000, dtype=np.float32)
        ys = np.float32(60.0) + np.sin(xs * np.float32(4.0)) * np.float32(2.0)
        segs = split_curve_points((xs, ys))

        class _FakeSource(QObject):
            def gpu_curve_layers(self, channel, style):
                return [
                    {'beats': [(float(t), 2 if t % 4 == 0 else 1) for t in range(0, 240)], 'color': '#444444'},
                    {'baseline': 60.0, 'color': '#555555'},
                    {'rows': [{'_segments': segs}], 'color': '#58b4ff', 'width': 2.0, 'fillOpacity': 0.14, 'fillBaseline': 60.0},
                ]

        item = TuningCurvePaintItem()
        item.setWidth(1920)
        item.setHeight(600)
        src = _FakeSource()
        item.curveSource = src
        item.curveChannel = 'roll_base'
        item.curveRevision = 1
        # Center pitch 60.0 at sy = 300.0 with y_scale = -24.0 -> y_origin = 300 + 60*24 = 1740.0
        item.projection = [10.0, 15.0, 0.0, 1920.0, 1740.0, -24.0]
        item._refresh_from_source()
        t0 = time.perf_counter()
        chunks = item._build_gpu_chunks(1.0)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        total_verts = sum(len(c) for c in chunks)
        self.assertGreater(total_verts, 10_000)
        self.assertLess(elapsed_ms, 25.0, f'GPU vertex build too slow: {elapsed_ms:.2f} ms')

    def test_dense_curves_split_at_triangle_boundaries_and_shrink(self):
        from vwa.ui.quick_gpu_geom import VERTEX_DTYPE, make_vertex_color_node, upload_triangle_batches
        nodes = [make_vertex_color_node()]
        dense = np.zeros(144_003, dtype=VERTEX_DTYPE)
        dense['x'] = np.arange(len(dense))
        upload_triangle_batches(nodes, [dense[:33], dense[33:]])
        self.assertGreater(len(nodes), 1)
        offset = 0
        for node in nodes:
            geom = node.geometry()
            count = geom.vertexCount()
            self.assertLess(count, 65536)
            self.assertEqual(count % 3, 0)
            from ctypes import string_at
            data = string_at(int(geom.vertexData()), count * VERTEX_DTYPE.itemsize)
            self.assertEqual(data, dense[offset:offset + count].tobytes())
            offset += count
        self.assertEqual(offset, len(dense))
        upload_triangle_batches(nodes, [])
        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0].childCount(), 0)
        self.assertEqual(nodes[0].geometry().vertexCount(), 0)

    def test_icon_provider_renders_and_caches_icons(self):
        from PySide6.QtCore import QSize
        from vwa.ui.quick_icon_provider import VwaIconProvider, _render_icon_cached

        _render_icon_cached.cache_clear()
        provider = VwaIconProvider(APP)
        out_size = QSize()
        img1 = provider.requestImage('nav_tuning/ff58b4ff', out_size, QSize(36, 36))
        self.assertFalse(img1.isNull())
        self.assertEqual(img1.width(), 36)
        self.assertEqual(img1.height(), 36)
        # Ensure non-transparent pixels were drawn
        arr = np.frombuffer(img1.constBits(), dtype=np.uint8)
        self.assertGreater(int(arr.max()), 0)
        img2 = provider.requestImage('nav_tuning/ff58b4ff', out_size, QSize(36, 36))
        self.assertEqual(img2.width(), 36)
        self.assertGreaterEqual(_render_icon_cached.cache_info().hits, 1)

    def test_spectrum_log_frequency_db_projection_and_invalid_inputs(self):
        from vwa.ui.quick_audio_graphs import MixdownSpectrumItem

        item = MixdownSpectrumItem()
        item.setWidth(600)
        item.setHeight(192)
        item.spectrum = {'freqs': np.array([10, 20, 200, 2000, 20000, 40000]),
                         'after': np.array([-20, -96, -48, 0, 12, -10])}
        xs, ys = item._screen_curve('after')
        np.testing.assert_allclose(xs, [0, 200, 400, 600], atol=1e-4)
        np.testing.assert_allclose(ys, [192, 96, 0, 0], atol=1e-4)
        chunks = item._build_chunks(2.)
        self.assertEqual(len(chunks), 2)
        fill = chunks[1]
        self.assertGreater(len(fill), 0)
        self.assertGreaterEqual(float(fill['x'].min()), 0)
        self.assertLessEqual(float(fill['x'].max()), 600)
        self.assertGreaterEqual(float(fill['y'].min()), 0)
        self.assertLessEqual(float(fill['y'].max()), 192)
        item.minFreq, item.maxFreq, item.floorDb = 100., 10000., -80.
        item.spectrum = {'freqs': [100, 1000, 10000], 'before': [-80, -40, 0]}
        np.testing.assert_allclose(item._screen_curve('before'), [[0, 300, 600], [192, 96, 0]], atol=1e-4)
        for source in ({}, {'freqs': [100], 'after': [0]},
                       {'freqs': [100, 1000], 'after': [-80, -90]},
                       {'freqs': [float('nan'), 0, float('inf'), 100], 'after': [0, 0, 0, float('nan')]}):
            item.spectrum = source
            self.assertEqual(item._build_chunks(1.), [])
        item.spectrum = {'freqs': [100, 1000, 10000], 'after': [-40, float('inf'), -10]}
        self.assertTrue(all(np.isfinite(c['x']).all() and np.isfinite(c['y']).all()
                            for c in item._build_chunks(1.)))
        for attr, value in (('floorDb', 0.), ('floorDb', float('nan')), ('minFreq', -1.)):
            setattr(item, attr, value)
            self.assertEqual(item._build_chunks(1.), [])

    def test_gain_waveform_timing_and_curve_projection(self):
        from PySide6.QtGui import QColor
        from vwa.ui.quick_audio_graphs import ChorusGainCurveItem, ChorusGainWaveformItem

        wave = ChorusGainWaveformItem()
        wave.setWidth(8)
        wave.setHeight(100)
        wave.viewport = [0., 4.]
        wave.ink = QColor('#ffffff')
        wave.source = {'peaks': [.1, -.2, float('nan'), .4], 'duration': 4, 'offset': 0,
                       'timing': [{'start': 1, 'end': 3, 'points': [], 'shift': 1}]}
        xs, top, bottom = wave._sample_bars()
        np.testing.assert_allclose(xs, [0, 2, 4, 6])
        np.testing.assert_allclose(top, 53 - np.array([.1, .1, .2, .4]) * 32, atol=1e-5)
        np.testing.assert_allclose(top + bottom, 106, atol=1e-5)
        wave.source = {'peaks': [.1, .2, .3, .4], 'duration': 4, 'offset': 0,
                       'timing': [{'start': 0, 'end': 4, 'points': [[0, 0], [4, 2]]}]}
        np.testing.assert_allclose(wave._sample_bars()[1], 53 - np.array([.1, .1, .2, .2]) * 32, atol=1e-5)
        curve = ChorusGainCurveItem()
        curve.setWidth(400)
        curve.setHeight(100)
        curve.viewport = [10., 4.]
        curve.ink, curve.strokeInk = QColor('#ff0000'), QColor('#00ff00')
        curve.source = {'rows': [{'start': 10, 'end': 14, 'gain': 18, 'points': []}],
                        'stroke': [{'time': 10, 'db': 0}, {'time': 12, 'db': -18}]}
        curves = list(curve._screen_curves())
        self.assertEqual(len(curves), 2)
        np.testing.assert_allclose(curves[0][0], [0, 400])
        np.testing.assert_allclose(curves[0][1], [100 * (.53 - 18 / 44)] * 2, atol=1e-5)
        np.testing.assert_allclose(curves[1][1], [53, 100 * (.53 + 18 / 44)], atol=1e-5)
        self.assertEqual(curves[1][2], QColor('#00ff00'))
        for item in (wave, curve):
            chunks = item._build_chunks(1.)
            self.assertTrue(chunks)
            self.assertTrue(all(np.isfinite(c['x']).all() and np.isfinite(c['y']).all() for c in chunks))
            item.source = {}
            item.viewport = [0., 0.]
            self.assertEqual(item._build_chunks(1.), [])
        curve.viewport = [0., 1.]
        curve.source = {'rows': [{'points': [[0, 0], [.2, 1], None, [.4, float('nan')], [.6, 2], [1, 3]]}]}
        self.assertEqual(len(list(curve._screen_curves())), 2)
        curve.source = {'stroke': [{'time': t, 'db': 0} for t in [0., 2., -1., 1.]]}
        np.testing.assert_allclose(next(curve._screen_curves())[0], [0, 800, -400, 400])

    def test_new_audio_items_upload_hardware_geometry_and_paint_software(self):
        from unittest.mock import patch
        from PySide6.QtGui import QColor
        from PySide6.QtQuick import QQuickItem, QSGGeometryNode, QSGRendererInterface
        from vwa.ui.quick_audio_graphs import ChorusGainCurveItem, ChorusGainWaveformItem, MixdownSpectrumItem

        class ImageNode:
            def setOwnsTexture(self, _owns): pass
            def setTexture(self, _texture): pass
            def setRect(self, _rect): pass

        class Window:
            api = QSGRendererInterface.GraphicsApi.Software
            image = None
            def rendererInterface(self): return self
            def graphicsApi(self): return self.api
            def effectiveDevicePixelRatio(self): return 2.
            def createImageNode(self): return ImageNode()
            def createTextureFromImage(self, image):
                self.image = image.copy()
                return object()

        spectrum = MixdownSpectrumItem()
        spectrum.spectrum = {'freqs': [20, 200, 2000, 20000], 'before': [-80, -40, -10, -30],
                             'after': [-70, -30, -20, -40]}
        waveform = ChorusGainWaveformItem()
        waveform.source = {'peaks': [.2, .5, .1, .8], 'duration': 4, 'offset': 0, 'timing': []}
        curve = ChorusGainCurveItem()
        curve.source = {'rows': [{'points': [[0, 0], [2, 18], [4, -18]]}]}
        for item in (spectrum, waveform, curve):
            item.setWidth(400)
            item.setHeight(100)
            item.viewport = [0., 4.]
            item.ink = QColor('#ffffff')
            window = Window()
            with patch.object(QQuickItem, 'window', return_value=window):
                node = item.updatePaintNode(None, None)
                self.assertIsInstance(node, ImageNode)
                self.assertEqual(window.image.width(), 800)
                pixels = np.frombuffer(window.image.constBits(), dtype=np.uint8).reshape(-1, 4)
                self.assertGreater(int(pixels[:, 3].max()), 0)
                window.api = QSGRendererInterface.GraphicsApi.OpenGL
                node = item.updatePaintNode(None, None)
                self.assertIsInstance(node, QSGGeometryNode)
                self.assertGreater(node.geometry().vertexCount(), 0)
                self.assertIs(item.updatePaintNode(node, None), node)

    def test_new_audio_items_render_in_an_offscreen_qml_view(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QColor
        from PySide6.QtQml import QQmlComponent
        from PySide6.QtQuick import QQuickView
        from vwa.ui.quick_audio_graphs import register_audio_graphs

        register_audio_graphs()
        view = QQuickView()
        view.setColor(QColor('transparent'))
        component = QQmlComponent(view.engine())
        component.setData(b'''
            import QtQuick
            import Vwa.Audio 1.0
            Item {
                width: 600; height: 100
                MixdownSpectrumItem {
                    width: 200; height: 100
                    spectrum: ({freqs: [20, 200, 2000, 20000], after: [-70, -30, -20, -50]})
                }
                ChorusGainWaveformItem {
                    x: 200; width: 200; height: 100; ink: "#ffffff"
                    viewport: [0, 4]
                    source: ({peaks: [.2, .5, .1, .8], duration: 4, offset: 0, timing: []})
                }
                ChorusGainCurveItem {
                    x: 400; width: 200; height: 100; ink: "#ff0000"; strokeInk: "#00ff00"
                    viewport: [0, 4]
                    source: ({rows: [{points: [[0, 0], [2, 18], [4, -18]]}],
                        stroke: [{time: 0, db: -8}, {time: 4, db: 8}]})
                }
            }
        ''', QUrl())
        self.assertFalse(component.isError(), '\n'.join(error.toString() for error in component.errors()))
        root = component.create()
        self.assertIsNotNone(root, '\n'.join(error.toString() for error in component.errors()))
        try:
            view.setContent(QUrl(), component, root)
            view.show()
            self.app.processEvents()
            image = view.grabWindow()
            self.assertFalse(image.isNull())
            for column in range(3):
                region = image.copy(column * image.width() // 3, 0, image.width() // 3, image.height())
                pixels = np.frombuffer(region.constBits(), dtype=np.uint8).reshape(-1, 4)
                self.assertGreater(int(pixels[:, 3].max()), 0)
        finally:
            view.close()
            self.app.processEvents()

    def test_p1b_qml_uses_gpu_graphs_and_viewport_bounded_pitch_canvas(self):
        eq = (SRC / 'quick_ui/MixdownEq.qml').read_text(encoding='utf-8')
        self.assertIn('MixdownSpectrumItem {', eq)
        self.assertIn('objectName: "mixdownEqSpectrum"', eq)
        self.assertNotIn('spectrumCanvas', eq)
        self.assertNotIn('function drawSpectrum', eq)
        chorus = (SRC / 'quick_ui/ChorusPage.qml').read_text(encoding='utf-8')
        self.assertIn('ChorusGainWaveformItem {', chorus)
        self.assertIn('ChorusGainCurveItem {', chorus)
        self.assertNotIn('for (let x = dynamics.timeInset', chorus)
        pitch = (SRC / 'quick_ui/ChorusPitchLane.qml').read_text(encoding='utf-8')
        self.assertNotIn('transform: Scale', pitch)
        self.assertIn('width: parent.width', pitch)
        self.assertIn('function tx(t) { return lane.timeToPlotX(t) }', pitch)

    def test_qml_gpu_and_idle_preloader_contracts(self):
        ui_icon = (SRC / 'quick_ui/UiIcon.qml').read_text(encoding='utf-8')
        self.assertIn('image://vwa-icon/', ui_icon)
        self.assertNotIn('Shape.CurveRenderer', ui_icon)

        arrangement = (SRC / 'quick_ui/TuningArrangement.qml').read_text(encoding='utf-8')
        self.assertIn('objectName: "tuningExpressionGpuCurve"', arrangement)

        param_lane = (SRC / 'quick_ui/TuningParameterLane.qml').read_text(encoding='utf-8')
        self.assertIn('objectName: "tuningParameterBeatGrid"', param_lane)
        self.assertNotIn('model: lane.roll.beatMarks', param_lane)

        main_qml = (SRC / 'quick_ui/Main.qml').read_text(encoding='utf-8')
        # Wave 4.1.0 UX: idle prefetch waits for startup & user activity to settle,
        # skips while any page loader is actively incubating, and keeps an async loader.
        self.assertIn('interval: first ? 3000 : 1200', main_qml)
        self.assertIn('Date.now() - lastActivityMs < 2000', main_qml)
        self.assertIn('pages.hasLoadingPage("")', main_qml)
        self.assertIn('prefetchRoutes: ["results", "updates"]', main_qml)
        self.assertIn('objectName: "shellPagePlaceholder"', main_qml)
        self.assertNotIn('interval: first ? 8000 : 650', main_qml)


if __name__ == '__main__':
    unittest.main()
