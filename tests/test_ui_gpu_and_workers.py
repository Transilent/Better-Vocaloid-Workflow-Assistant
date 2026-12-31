"""Ui gpu and workers regression tests."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import tempfile
from threading import Barrier, Event, Thread
from time import perf_counter
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from PySide6.QtCore import QObject, QThread, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QSignalSpy, QTest

from vwa.app.compute_slot import ComputeResourceSlot
from vwa.formats import project_io, vsqx_adapter as vsqx
from vwa.state.project_state import SongWriteGuard, song_writes, update_project
from vwa.tuning import tuning_workflow
from vwa.tuning.tuning_timeline import load_project
from vwa.ui.quick_audio_focus import AudioFocusCoordinator
from vwa.ui.quick_bridge import QuickBridge
from vwa.ui.quick_song_workspace import QuickSongWorkspace
from vwa.ui.quick_work import WorkerLane


def score_xml(controls='', *, notes=1, prefix=''):
    note = ('<note><t>120</t><dur>90</dur><n>60</n><v>64</v>'
            '<y><![CDATA[あ]]></y><p>a</p><nStyle/></note>')
    source = ('<?xml version="1.0" encoding="UTF-8" standalone="no"?>\r\n'
              '<?before original?><vsq4 xmlns="http://www.yamaha.co.jp/vocaloid/schema/vsq4/" '
              'xmlns:f="urn:foreign"><masterTrack><resolution>480</resolution></masterTrack>'
              '<vsTrack><name>Lead</name><vsPart><t>0</t><playTime>100000</playTime>'
              '<singer><t>0</t><bs>0</bs></singer><!-- preserve --><f:cc>keep</f:cc>'
              f'{controls}{note * notes}</vsPart></vsTrack></vsq4><?after untouched?>\r\n')
    return source.replace('<name>Lead', f'<name>{prefix}Lead').encode('utf-8-sig')


def control(tick, channel='D', value=64):
    return f'<cc><t>{tick}</t><v id="{channel}">{value}</v></cc>'


class ProjectLoadingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        project_io.clear_source_cache()
        self.addCleanup(project_io.clear_source_cache)

    def test_safe_parse_and_lexical_round_trip(self):
        raw = score_xml(''.join(control(i) for i in range(30)), prefix='声')
        data = vsqx.read(raw)
        self.assertEqual(vsqx.encode(data, raw), raw)
        baseline = vsqx.Layout(data).sequence
        changed = project_io.copy_project_data(baseline)
        part = changed['tracks'][0]['parts'][0]
        part['notes'][0]['lyric'] = 'い'
        part['controllers'][0]['events'] = [{'pos': 8, 'value': 65}, {'pos': 35, 'value': 66}]
        written = vsqx.merge_sequence(data, baseline, changed, remove_missing_controls=True)
        vsqx.verify_sequence(written, changed)
        self.assertEqual(vsqx.encode(written, raw), raw.replace(
            ''.join(control(i) for i in range(30)).encode(), (control(8, value=65) + control(35, value=66)).encode(),
        ).replace('CDATA[あ'.encode(), 'CDATA[い'.encode()))
        for invalid in (raw.replace(b'UTF-8', b'Shift-JIS'), raw + b'\x00',
                        raw.decode('utf-8-sig').encode('utf-16'), raw.decode('utf-8-sig').encode('utf-32'),
                        raw.replace(b'<?before', b'<!DOCTYPE vsq4 [<!ENTITY foo "bad">]><?before')):
            with self.assertRaises(ValueError):
                vsqx.read(invalid)
        for limit, bound in (('MAX_BYTES', len(raw) - 1), ('MAX_XML_ELEMENTS', 80), ('MAX_STRUCTURE_DEPTH', 4)):
            with patch.object(vsqx, limit, bound), self.assertRaises(ValueError):
                vsqx.read(raw)
        for limit in ('MAX_TRACKS', 'MAX_GROUPS', 'MAX_NOTES'):
            with patch.object(vsqx, limit, 0), self.assertRaises(ValueError):
                vsqx.Layout(data)
        cancel = Mock(side_effect=[False, False, True])
        with self.assertRaises(InterruptedError):
            vsqx.read(raw, stop_check=cancel)
        with self.assertRaises(InterruptedError):
            vsqx.merge_sequence(data, baseline, changed, stop_check=lambda: True)

    def test_lru_reuses_parse_and_isolates_mutable_results(self):
        first = self.root / '0.vsqx'
        first.write_bytes(score_xml())
        with patch.object(vsqx, 'read', wraps=vsqx.read) as parse:
            source = project_io.read_source(first)
            project_io.inspect_project(first, snapshot=source)
            project_io.context_for_snapshot(source)
            score, layout = source.score.geometry
            score['tracks'][0]['name'] = 'Edited locally'
            layout.native_tracks[0].clear()
            self.assertEqual(project_io.score_layout(project_io.read_project(first), 'vsqx')[0]['tracks'][0]['name'], 'Lead')
            self.assertTrue(project_io.read_source(first).score.geometry[1].native_tracks[0].find('{*}vsPart') is not None)
            parse.assert_called_once()
            before = first.stat().st_mtime_ns
            first.write_bytes(score_xml(prefix='Next '))
            os.utime(first, ns=(before, before + 1_000_000_000))
            self.assertNotEqual(source.sha256, project_io.read_source(first).sha256)
            for i in range(1, 9):
                target = self.root / f'{i}.vsqx'
                target.write_bytes(score_xml())
                project_io.read_source(target)
            project_io.read_source(first)
            self.assertEqual(parse.call_count, 11)
            project_io.clear_source_cache()
            project_io.read_source(first)
            self.assertEqual(parse.call_count, 12)

    def test_concurrent_reads_share_the_parse(self):
        source = self.root / 'concurrent.vsqx'
        source.write_bytes(score_xml(control(0) * 300))
        ready = Barrier(4)

        def read():
            ready.wait(2)
            return project_io.read_source(source)

        with patch.object(vsqx, 'read', wraps=vsqx.read) as parse, ThreadPoolExecutor(max_workers=4) as pool:
            jobs = [pool.submit(read) for _ in range(4)]
            result = [job.result(timeout=5) for job in jobs]
            parse.assert_called_once()
        self.assertEqual(len({item.sha256 for item in result}), 1)
        self.assertEqual(len({id(item.data) for item in result}), 4)

    def test_vpr_rehashes_in_place_rewrite_with_same_timestamp(self):
        source = self.root / 'voice.vpr'

        def write(name):
            with ZipFile(source, 'w') as archive:
                archive.writestr('Project/sequence.json', json.dumps({'tracks': [{'name': name}]}))

        write('A')
        initial = project_io.read_source(source)
        stamp = source.stat()
        initial.data['tracks'][0]['name'] = 'Unsaved'
        self.assertEqual(project_io.read_project(source)['tracks'][0]['name'], 'A')
        write('B')
        os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertEqual(source.stat().st_size, stamp.st_size)
        changed = project_io.read_source(source)
        self.assertNotEqual(changed.sha256, initial.sha256)
        self.assertEqual(changed.data['tracks'][0]['name'], 'B')

    def test_synthetic_dense_vsqx_load_and_merge(self):
        source = self.root / 'dense.vsqx'
        raw = score_xml(''.join(control(i, 'D' if i % 3 == 0 else 'P', i % 60) for i in range(60000)))
        source.write_bytes(raw)
        edits = SimpleNamespace(read=lambda *_: {'exists': True, 'data': None, 'revision': None})
        started = perf_counter()
        project, *_ = load_project(source, '', None, edits, self.root / 'sessions', Event())
        # Generous CI budget catches accidental DOM parsing or quadratic patching.
        self.assertLess(perf_counter() - started, 1.5)
        self.assertEqual(len(project.notes), 1)
        data = project_io.read_project(source)
        original = vsqx.Layout(data).sequence
        changed = project_io.copy_project_data(original)
        changed['tracks'][0]['parts'][0]['controllers'].clear()
        started = perf_counter()
        written = vsqx.merge_sequence(data, original, changed, remove_missing_controls=True)
        self.assertLess(perf_counter() - started, 1.5)
        vsqx.verify_sequence(written, changed)
        self.assertEqual(vsqx.encode(written, raw), score_xml())

    def test_svp_reference_restoration_keeps_original_draft_isolated(self):
        data = {'tracks': [{'mainGroup': {'parameters': {'loudness': {'points': [0, 1]}},
                                          'notes': [{'attributes': {'dur': [1., 2.]}}]}}]}
        baseline = project_io.copy_project_data(data)
        baseline['tracks'][0]['mainGroup']['parameters']['loudness']['points'][1] = 2
        source = project_io.SourceSnapshot(self.root / 'source.svp', 'svp', 'source', 1, data)
        clean = project_io.SourceSnapshot(self.root / 'base.svp', 'svp', 'clean', 1, baseline)
        handoff = {'base': (clean.path, clean.sha256), 'source_sha256': source.sha256, 'note_details': {}}
        with patch.object(tuning_workflow, '_reference_base', return_value=(handoff['base'], {0: ['loudness']})), \
                patch.object(tuning_workflow, 'read_source', return_value=clean):
            restored = tuning_workflow.reference_snapshot(source, {}, handoff)
        group = restored.data['tracks'][0]['mainGroup']
        self.assertEqual(group['parameters']['loudness']['points'], [0, 2])
        group['notes'][0]['attributes']['dur'][1] = 42
        group['parameters']['loudness']['points'][1] = 42
        self.assertEqual(data['tracks'][0]['mainGroup']['notes'][0]['attributes']['dur'], [1., 2.])
        self.assertEqual(baseline['tracks'][0]['mainGroup']['parameters']['loudness']['points'], [0, 2])


class ResourceTests(unittest.TestCase):
    def test_compute_waiter_cancels_without_entering(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
            lock = Path(temporary) / 'infer.lock'
            slot, other = ComputeResourceSlot(lock), ComputeResourceSlot(lock)
            waiting, stop, cancelled = Event(), Event(), Event()

            def contender():
                try:
                    with other.acquire(stop, on_wait=waiting.set):
                        return
                except InterruptedError:
                    cancelled.set()

            with slot.acquire(), slot.acquire():
                thread = Thread(target=contender)
                thread.start()
                try:
                    self.assertTrue(waiting.wait(2))
                finally:
                    stop.set()
                    thread.join(2)
                self.assertTrue(cancelled.is_set())
            with other.acquire():
                self.assertFalse(thread.is_alive())

    def test_exact_internal_stamp_and_external_replacement(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
            job = Path(temporary)
            path = job / 'project.vwa.json'
            update_project(job, {'tuning': {'mode': 'reference'}})
            self.assertTrue(song_writes.internal_change(path, SongWriteGuard.stamp(path)))
            guard = SongWriteGuard()
            sibling = job / 'source.vsqx'
            sibling.write_bytes(score_xml())
            with guard.writing(path):
                path.write_bytes(b'internal')
                self.assertIsNone(guard.internal_change(path, guard.stamp(path)))
                self.assertFalse(guard.internal_change(sibling, guard.stamp(sibling)))
            self.assertTrue(guard.internal_change(path, guard.stamp(path)))
            path.write_bytes(b'next editor change')
            self.assertFalse(guard.internal_change(path, guard.stamp(path)))


class QuickIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def wait_for(self, condition):
        deadline = perf_counter() + 5
        while not condition() and perf_counter() < deadline:
            QTest.qWait(5)
        self.assertTrue(condition())

    def test_worker_has_no_periodic_ticks_and_finishes_on_ui_thread(self):
        lane = WorkerLane(None, 'wave4-test')
        self.addCleanup(lane.close)
        ticks = QSignalSpy(lane._timer.timeout)
        release, entered = Event(), Event()
        progress, finished = [], []

        def work(_stop, send):
            entered.set()
            release.wait(3)
            for i in range(1000):
                send(i)
            return 'done'

        def finish(value, error):
            finished.append((value, error, QThread.currentThread()))

        lane.start('test', work, finish, progress.append)
        self.assertTrue(entered.wait(1))
        QTest.qWait(170)
        self.assertEqual(ticks.count(), 0)
        release.set()
        self.wait_for(lambda: bool(finished))
        self.assertEqual(finished, [('done', None, self.app.thread())])
        self.assertEqual(progress[-1], 999)
        QTest.qWait(170)
        self.assertEqual(ticks.count(), 0)

    def test_lanes_are_independent_and_song_writes_block_switching(self):
        bridge = QuickBridge()
        self.addCleanup(bridge.close)
        release = Event()
        self.addCleanup(release.set)

        def wait(stop, _send):
            while not (release.wait(.01) or stop.is_set()):
                continue

        self.assertTrue(bridge._update_work.start('update-download', wait, Mock()))
        self.assertFalse(bridge.workBusy)
        self.assertTrue(bridge._component_work.start('component', wait, Mock()))
        self.assertTrue(bridge.componentBusy)
        self.assertTrue(bridge._work.start('preparation-inspect', wait, Mock()))
        self.assertTrue(bridge._handoff_work.start('lyrics', wait, Mock()))
        self.assertTrue(bridge._read.start('scan', wait, Mock()))
        self.assertTrue(bridge._log_read.start('preparation-log', wait, Mock()))
        kinds = {item['kind'] for item in bridge.activeOperations}
        self.assertTrue({'update-download', 'component', 'preparation-inspect', 'lyrics', 'scan', 'preparation-log'} <= kinds)
        release.set()
        self.wait_for(lambda: not any(lane.kind for lane in bridge._activities))
        for lane, kind in ((bridge._tuning_work, 'tuning-running'), (bridge._mixdown_work, 'mixdown-export'),
                           (bridge._delivery_work, 'delivery-pack')):
            self.assertTrue(lane.start(kind, wait, Mock()))
            self.assertFalse(QuickSongWorkspace._can_switch(bridge.songs))
            self.wait_for(lambda: not lane.kind)
        self.assertTrue(bridge.songs._can_switch())

    def test_focus_handoff_waits_for_device_release(self):
        focus, calls = AudioFocusCoordinator(), []
        focus.register('mixdown', lambda: calls.append('stop mixdown'))
        focus.register('chorus', lambda: calls.append('stop chorus'))
        focus.register('tuning_review', lambda: calls.append('stop tuning'))

        def stop_probe():
            calls.append('stop probe')
            return False

        focus.register('settings_probe', stop_probe)
        for owner in ('mixdown', 'chorus', 'settings_probe'):
            self.assertTrue(focus.claim(owner, lambda: calls.append(f'start {owner}')))
        self.assertFalse(focus.claim('mixdown', lambda: calls.append('obsolete')))
        self.assertFalse(focus.claim('tuning_review', lambda: calls.append('start tuning')))
        self.assertFalse(focus.owns('settings_probe'))
        focus.release('settings_probe')
        self.assertTrue(focus.owns('tuning_review'))
        self.assertEqual(calls, ['start mixdown', 'stop mixdown', 'start chorus', 'stop chorus',
                                 'start settings_probe', 'stop probe', 'start tuning'])

    def test_cached_page_visibility_follows_selection(self):
        from vwa.ui.quick_app import create_workspace

        engine, window, bridge, _ = create_workspace(self.app, show=True, defer_song_apply=True)
        self.addCleanup(engine.deleteLater)
        self.addCleanup(window.hide)
        self.addCleanup(bridge.close)

        def show(route):
            bridge.state.navigate(route)
            bridge.navigationChanged.emit()
            loader = window.findChild(QObject, 'shellLoader_' + route)
            self.wait_for(lambda: loader.property('item') is not None and loader.property('pageActive'))
            return loader.property('item')

        tuning = show('tuning')
        self.assertIsNone(tuning.findChild(QObject, 'tuningTimelineCanvas'))
        root = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        source = root / 'source.vsqx'
        source.write_bytes(score_xml())
        bridge.tuning.chooseProject(QUrl.fromLocalFile(str(source)))
        self.wait_for(lambda: tuning.findChild(QObject, 'tuningTimelineCanvas') is not None)
        timeline = tuning.findChild(QObject, 'tuningTimelineCanvas')
        self.assertIsNotNone(timeline)
        self.assertTrue(timeline.property('drawingActive'))
        chorus = show('chorus')
        self.assertFalse(timeline.property('drawingActive'))
        self.assertTrue(chorus.property('pageActive'))
        mix = show('audio_mixdown')
        self.assertFalse(chorus.property('pageActive'))
        self.assertFalse(tuning.property('pageActive'))
        self.assertTrue(mix.property('drawingActive'))
        self.assertIs(show('tuning'), tuning)
        self.assertTrue(timeline.property('drawingActive'))

    def test_tuning_watcher_distinguishes_same_path_internal_and_external_writes(self):
        bridge = QuickBridge()
        self.addCleanup(bridge.close)
        root = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        source = root / 'source.vsqx'
        source.write_bytes(score_xml())
        tuning = bridge.tuning
        tuning._display_source = str(source)
        tuning._watch_editor()
        changes = QSignalSpy(tuning.externalChangeChanged)
        with song_writes.writing(source):
            source.write_bytes(score_xml(prefix='Internal '))
            tuning._editor_saved(str(source))
            self.assertFalse(tuning.externalChange)
        tuning._editor_saved(str(source))
        self.assertFalse(tuning.externalChange)
        source.write_bytes(score_xml(prefix='Edited in VOCALOID '))
        self.wait_for(lambda: tuning.externalChange)
        self.assertEqual(changes.count(), 1)


import sys
import threading
import time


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
        from vwa.ui.quick_icon_provider import VwaIconProvider, _render_icon_cached, load_icon_catalog

        _render_icon_cached.cache_clear()
        load_icon_catalog.cache_clear()
        viewbox, paths, fills = load_icon_catalog(str(SRC / 'quick_ui/core/IconPaths.js'))
        self.assertEqual(viewbox, 256)
        self.assertGreaterEqual(len(paths), 120)
        self.assertGreaterEqual(len(fills), 120)
        self.assertNotEqual(paths['palette'], paths['sun'])
        provider = VwaIconProvider(APP)
        out_size = QSize()
        img1 = provider.requestImage('nav_tuning/ff58b4ff', out_size, QSize(36, 36))
        self.assertFalse(img1.isNull())
        self.assertEqual(img1.width(), 36)
        self.assertEqual(img1.height(), 36)
        # Ensure non-transparent pixels were drawn
        arr1 = np.frombuffer(img1.constBits(), dtype=np.uint8).copy()
        self.assertGreater(int(arr1.max()), 0)
        img2 = provider.requestImage('nav_tuning/ff58b4ff', out_size, QSize(36, 36))
        self.assertEqual(img2.width(), 36)
        self.assertGreaterEqual(_render_icon_cached.cache_info().hits, 1)
        # Enriched /active duotone variant increases interior opacity fill cleanly
        img_active = provider.requestImage('nav_tuning/ff58b4ff/active', out_size, QSize(36, 36))
        arr_active = np.frombuffer(img_active.constBits(), dtype=np.uint8).copy()
        self.assertGreater(int(arr_active.sum()), int(arr1.sum()))
        # Spot-check every registered glyph renders non-empty pixels without SVG errors
        for glyph_name in paths:
            rendered = provider.requestImage(f'{glyph_name}/ffffffff', out_size, QSize(24, 24))
            bits = np.frombuffer(rendered.constBits(), dtype=np.uint8)
            self.assertGreater(int(bits.max()), 0, f'Glyph {glyph_name!r} rendered blank')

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
        chorus = (SRC / 'quick_ui/ChorusCanvas.qml').read_text(encoding='utf-8')
        self.assertIn('ChorusGainWaveformItem {', chorus)
        self.assertIn('ChorusGainCurveItem {', chorus)
        self.assertNotIn('for (let x = dynamics.timeInset', chorus)
        pitch = (SRC / 'quick_ui/ChorusPitchLane.qml').read_text(encoding='utf-8')
        self.assertNotIn('transform: Scale', pitch)
        self.assertIn('width: parent.width', pitch)
        self.assertIn('function tx(t) { return lane.timeToPlotX(t) }', pitch)

    def test_qml_gpu_and_idle_preloader_contracts(self):
        self.assertIn('UiGlyph', (SRC / 'quick_ui/UiIcon.qml').read_text(encoding='utf-8'))
        ui_icon = (SRC / 'quick_ui/core/UiGlyph.qml').read_text(encoding='utf-8')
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
        self.assertIn('interval: first ? 1000 : 900', main_qml)
        self.assertIn('Date.now() - lastActivityMs < 1200', main_qml)
        self.assertIn('pages.hasLoadingPage("")', main_qml)
        self.assertIn('prefetchRoutes: window.hardwareEffects', main_qml)
        self.assertIn('? ["results", "tuning", "audio_mixdown", "updates"] : ["results", "updates"]', main_qml)
        self.assertIn('objectName: "shellPagePlaceholder"', main_qml)
        self.assertNotIn('interval: first ? 8000 : 650', main_qml)


if __name__ == '__main__':
    unittest.main()
