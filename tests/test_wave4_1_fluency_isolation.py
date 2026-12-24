"""Regression tests for fast native loading and independent Quick resources."""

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


if __name__ == '__main__':
    unittest.main()
