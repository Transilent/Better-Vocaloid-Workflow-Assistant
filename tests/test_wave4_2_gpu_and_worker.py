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

    def test_qml_gpu_and_idle_preloader_contracts(self):
        ui_icon = (SRC / 'quick_ui/UiIcon.qml').read_text(encoding='utf-8')
        self.assertIn('image://vwa-icon/', ui_icon)
        self.assertNotIn('Shape.CurveRenderer', ui_icon)

        tuning_page = (SRC / 'quick_ui/TuningPage.qml').read_text(encoding='utf-8')
        self.assertIn('objectName: "tuningExpressionGpuCurve"', tuning_page)

        param_lane = (SRC / 'quick_ui/TuningParameterLane.qml').read_text(encoding='utf-8')
        self.assertIn('objectName: "tuningParameterBeatGrid"', param_lane)
        self.assertNotIn('model: lane.roll.beatMarks', param_lane)

        main_qml = (SRC / 'quick_ui/Main.qml').read_text(encoding='utf-8')
        self.assertIn('interval: first ? 8000 : 650', main_qml)
        self.assertIn('Date.now() - lastActivityMs < 2000', main_qml)


if __name__ == '__main__':
    unittest.main()
