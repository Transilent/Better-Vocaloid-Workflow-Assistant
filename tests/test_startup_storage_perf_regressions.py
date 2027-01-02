"""Wave 2 startup and storage contracts exercised with the real Qt host."""
from contextlib import ExitStack
import builtins
import json
import math
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
from threading import Event, current_thread, main_thread
from time import monotonic, time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QGuiApplication, QWindow
from PySide6.QtTest import QTest

from vwa import APP_ROOT
from vwa.app import common, component_operations, launch, updater, vwa_config, vwa_io, vwa_paths
from vwa.chorus.chorus_score_match import preparation_score_candidates
from vwa.preparation.preparation_queue import PrepQueueStore
from vwa.state import task_contract, task_index, task_store, ui_state
from vwa.state.preset_store import PresetStore
from vwa.tuning import tuning_timeline
from vwa.ui import quick_app, quick_work
from vwa.ui.quick_window_modes import WindowModes
from vwa.ui.win_taskbar import TaskbarProgress


from tests.qt_harness import visual_items


class StorageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=APP_ROOT, ignore_cleanup_errors=True)
        self.root = Path(self.enterContext(tmp))
        self.enterContext(patch.object(common, 'ROOT', self.root))
        self.enterContext(patch.object(task_store, 'ROOT', self.root))

    def make_job(self, relative):
        job = self.root / relative
        job.mkdir(parents=True)
        (job / 'request.json').write_text('{"source_title":"Example"}', encoding='utf-8')
        return job

    def test_config_cache_and_locked_migration(self):
        path = self.root / 'config.json'
        path.write_text('{"schema_version":4,"theme":"dark"}', encoding='utf-8')
        with patch.object(Path, 'read_text', autospec=True, side_effect=Path.read_text) as read:
            cfg, _ = vwa_config.load_validated_config(self.root)
            cfg['general']['theme'] = 'system'
            self.assertEqual(vwa_config.load_validated_config(self.root)[0]['theme'], 'dark')
            read.assert_called_once()
            vwa_config.save_config_changes({'theme': 'light'}, self.root)
            self.assertEqual(vwa_config.load_validated_config(self.root)[0]['theme'], 'light')
            self.assertEqual(read.call_count, 2)
        path.write_text('{"schema_version":3,"theme":"system"}', encoding='utf-8')
        with patch.object(vwa_config.legacy_reader, 'read_config',
                          wraps=vwa_config.legacy_reader.read_config) as legacy:
            self.assertEqual(vwa_config.load_validated_config(self.root, persist_migration=True)[0]['schema_version'], 4)
            self.assertEqual(legacy.call_args.args[1]['schema_version'], 3)
            self.assertEqual(legacy.call_count, 1)
        self.assertTrue((self.root / 'config.json.lock').is_file())
        self.assertTrue((self.root / 'config.json.v3.bak').is_file())

    def test_version_ui_and_queue_caches(self):
        version = self.root / 'version.json'
        version.write_text('{"version":"4.0"}', encoding='utf-8')
        with patch.object(updater, 'ROOT', self.root), \
                patch.object(Path, 'read_text', autospec=True, side_effect=Path.read_text) as read:
            self.assertEqual(updater.current_version(), updater.current_version())
            read.assert_called_once()
            version.write_text('{"version":"4.0.1"}', encoding='utf-8')
            self.assertEqual(updater.current_version(), '4.0.1')
        ui_state.save_ui_state({'window': {'width': 1200}}, self.root)
        ui_state.load_ui_state(self.root)['window']['width'] = 1
        self.assertEqual(ui_state.load_ui_state(self.root)['window']['width'], 1200)
        ui_state.save_ui_state({'window': {'width': 1060}}, self.root)
        self.assertEqual(ui_state.load_ui_state(self.root)['window']['width'], 1060)
        queue = PrepQueueStore(self.root)
        saved = queue.enqueue(self.root / 'v.wav', options={'voices': ['lead']})
        queue.list_items()[0]['options']['voices'].append('backing')
        self.assertEqual(PrepQueueStore(self.root).list_items()[0]['options']['voices'], ['lead'])
        self.assertTrue(queue.remove(saved['id']))
        self.assertEqual(queue.list_items(), [])

    def test_windows_path_primitives(self):
        for tag in (0x9000001A, 0x80000017, 0xA0000003, 0xA000000C, None):
            info = SimpleNamespace(st_mode=stat.S_IFREG, st_reparse_tag=tag, st_file_attributes=0x400)
            self.assertEqual(vwa_paths.is_link_reparse(info), tag not in (0x9000001A, 0x80000017))
        self.assertTrue(vwa_paths.is_link_reparse(SimpleNamespace(st_mode=stat.S_IFLNK)))
        for flags in (0x1000, 0x40000, 0x400000):
            self.assertTrue(vwa_paths.is_cloud_placeholder(SimpleNamespace(st_file_attributes=flags)))
        self.assertFalse(vwa_paths.is_cloud_placeholder(SimpleNamespace(st_file_attributes=0x400)))
        self.assertTrue(vwa_paths.is_drive_root('D:/'))
        self.assertTrue(vwa_paths.is_windows_system_dir('C:/Users'))
        self.assertFalse(vwa_paths.is_windows_system_dir('C:/Users/producer/Songs'))
        # Wave U1 (I-3): 'appdata' substring no longer misclassified as OS system dir.
        self.assertFalse(vwa_paths.is_windows_system_dir('D:/Projects/AppData/Songs'))
        self.assertTrue(vwa_paths.is_windows_system_dir('C:/Windows/System32'))
        self.assertTrue(vwa_paths.is_unc_path(r'\\?\UNC\server\share'))
        for value in ('', 'C:foo', r'\\.\C:\folder', r'\\?\GLOBALROOT\Device'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                vwa_paths.app_path(value)

    @unittest.skipUnless(os.name == 'nt', 'Windows legacy root spelling')
    def test_unsafe_root_skipped_and_removable_without_resolve(self):
        # Wave U1 (I-3): valid UNC/SMB share is allowed; malformed UNC, drive roots, system & internal dirs rejected.
        self.assertEqual(common.validate_job_root(r'\\host\share'), Path(r'\\host\share'))
        for value in ('C:/', 'D:/', 'C:/Windows/System32', r'\\host', r'\\.\C:\folder', self.root, self.root / 'tools'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                common.validate_job_root(value)
        vwa_config.save_config_changes({'output_directory': 'C:/', 'registered_job_roots': ['c:\\']}, self.root)
        with patch.object(common, '_scan_job_root', wraps=common._scan_job_root) as scan:
            common.job_directories()
            self.assertEqual(scan.call_count, 1)
            self.assertEqual(scan.call_args.args[0], self.root / 'jobs')
        active = next(row for row in common.registered_job_roots() if row['isActive'])
        self.assertTrue(active['unsafe'] and active['removable'] and active['warningText'])
        with patch.object(Path, 'resolve', side_effect=AssertionError('unexpected resolution')):
            self.assertTrue(common.unregister_job_root('C:\\'))
        self.assertEqual(common.output_directory(), self.root / 'jobs')

    def test_single_task_and_last_song_do_not_register_parent(self):
        self.make_job('already-a-job')
        job = self.make_job('already-a-job/single')
        self.make_job('already-a-job/sibling')
        with self.assertRaises(ValueError):
            common.validate_job_root(job)
        self.assertEqual(common.register_job_folder(job)['kind'], 'job')
        common.remember_job(job)
        self.assertEqual(common.load_config(False)['registered_job_roots'], [])
        self.assertEqual(common.job_directories(), [job])
        with patch.object(task_store, 'job_directories', side_effect=AssertionError('full scan')):
            self.assertEqual(task_store.record(job)['path'], job)
        vwa_config.save_config_changes({'registered_jobs': []}, self.root)
        self.assertEqual(common.job_directories(), [job])

    def test_scan_isolates_unreadable_entry_and_obeys_budget(self):
        job = self.make_job('jobs/song')
        unreadable = MagicMock()
        unreadable.name = 'unreadable'
        unreadable.stat.side_effect = PermissionError('access denied')
        with os.scandir(job.parent) as entries:
            song = next(entries)
        scan = MagicMock()
        scan.__enter__.side_effect = lambda: iter((unreadable, song))
        with patch.object(common.os, 'scandir', return_value=scan):
            self.assertEqual(common.job_directories(), [job])
            self.assertEqual(common.job_directories(max_entries_per_root=1), [])
            self.assertEqual(common.job_directories(check=lambda: True), [])

    def test_index_next_action_read_only_and_lock_contention(self):
        job = self.make_job('jobs/song')
        with patch.object(task_contract, 'handoff', return_value='audio_ready') as handoff:
            self.assertEqual(task_store.records()[0]['next_action'], 'audio_ready')
            self.assertEqual(task_store.records()[0]['next_action'], 'audio_ready')
            handoff.assert_called_once()
            (job / 'artifacts.json').write_text('{}', encoding='utf-8')
            task_store.records()
            self.assertEqual(handoff.call_count, 2)
        self.assertEqual(task_index.INDEX_SCHEMA_VERSION, 2)
        self.assertEqual(task_store.list_cached_rows()[0]['path'], job)
        original_connect = sqlite3.connect
        conns = []

        def tracked_connect(*args, **kwargs):
            conn = original_connect(*args, **kwargs)
            conns.append(conn)
            return conn

        with patch.object(sqlite3, 'connect', side_effect=tracked_connect) as connect, \
                patch.object(task_index, '_connect', side_effect=AssertionError('ran DDL')):
            entries, healthy = task_index.load_cached_entries(self.root)
            self.assertTrue(healthy)
            self.assertEqual(entries[task_index.path_key(job)]['row']['next_action'], 'audio_ready')
            self.assertFalse(str(connect.call_args.args[0]).endswith('?mode=ro'))
            self.assertFalse(bool(connect.call_args.kwargs.get('uri', False)))
            self.assertTrue(len(conns) == 1)
        with patch.object(sqlite3, 'connect', side_effect=sqlite3.OperationalError('database is locked')), \
                patch.object(task_index, '_purge_sqlite_files') as purge:
            self.assertEqual(task_index.load_cached_entries(self.root), ({}, False))
            self.assertFalse(task_index.sync_entries(self.root, entries))
            purge.assert_not_called()
            self.assertTrue(task_index.index_path(self.root).is_file())

    def test_corrupt_references_are_isolated_and_score_list_does_not_hash(self):
        bad = self.make_job('jobs/bad')
        good = self.make_job('jobs/good')
        (bad / 'artifacts.json').write_text('broken', encoding='utf-8')
        midi = good / 'voices.mid'
        midi.write_bytes(b'score')
        task_contract.register(good, [{'path': midi, 'role': 'midi'}], 'midi')
        with self.assertLogs(task_contract.__name__, level='WARNING'):
            references = task_contract.protected_references([bad, good])
        self.assertIn((bad, bad, 'unreadable_task'), references)
        self.assertIn((midi, good, 'midi'), references)
        with patch.object(task_contract, 'file_hash', side_effect=AssertionError('hash during listing')):
            self.assertEqual([row['path'] for row in preparation_score_candidates()], [str(midi)])

    def test_atomic_json_fsync_timeout_and_stale_temps(self):
        target = self.root / 'state.json'
        with patch.object(os, 'fsync', wraps=os.fsync) as sync:
            vwa_io.atomic_json(target, {'version': 1})
        sync.assert_called_once()
        with self.assertRaises(ValueError):
            vwa_io.atomic_json(target, {'invalid': math.nan})
        self.assertEqual(json.loads(target.read_text(encoding='utf-8')), {'version': 1})
        self.assertEqual(list(self.root.glob('*.tmp')), [])
        stale, fresh, other = (self.root / name for name in ('state.json.abcdefgh.tmp', 'state.json.01234567.tmp', 'user.tmp'))
        for path in (stale, fresh, other):
            path.touch()
        for path in (stale, other):
            os.utime(path, (time() - 4000,) * 2)
        vwa_io.cleanup_stale_temp_files([self.root])
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists() and other.exists())
        # Wave U1 (I-5): same-thread nested exclusive_sidecar re-enters without deadlocking;
        # cross-thread contention still respects timeout and raises SidecarBusy.
        import threading
        with vwa_io.exclusive_sidecar(self.root / 'run.lock'):
            with vwa_io.exclusive_sidecar(self.root / 'run.lock', blocking=True, timeout=0.05):
                self.assertTrue(vwa_io.locked(self.root))
            contend_error = []
            start = monotonic()
            def contend():
                try:
                    with vwa_io.exclusive_sidecar(self.root / 'run.lock', blocking=True, timeout=0.05):
                        contend_error.append(AssertionError('acquired a held lock'))
                except Exception as exc:
                    contend_error.append(exc)
            worker = threading.Thread(target=contend)
            worker.start()
            worker.join(timeout=2.0)
            self.assertEqual(len(contend_error), 1)
            self.assertIsInstance(contend_error[0], vwa_io.SidecarBusy)
            self.assertLess(monotonic() - start, 0.5)
            self.assertTrue(vwa_io.locked(self.root))
        with patch.object(builtins, 'open', side_effect=PermissionError('read-only')):
            self.assertFalse(vwa_io.locked(self.root))

    def test_desktop_closes_log_and_restores_standard_streams(self):
        streams = sys.stdout, sys.stderr
        seen = []

        def start():
            seen.append(sys.stderr)
            self.assertFalse(sys.stderr.closed)
            return 0

        with (patch.object(launch, 'ROOT', self.root),
              patch.object(sys, 'argv', ['launch.py', '--desktop']),
              patch.object(sys, 'pycache_prefix', sys.pycache_prefix),
              patch.dict(os.environ),
              patch.object(launch, 'main', side_effect=start),
              patch('vwa.app.crash_dump.enable_crash_capture'),
              self.assertRaises(SystemExit) as caught):
            launch.run()
        self.assertEqual(caught.exception.code, 0)
        self.assertTrue(seen[0].closed)
        self.assertEqual((sys.stdout, sys.stderr), streams)

    def test_preset_cache_loads_only_requested_documents(self):
        library = PresetStore(self.root)
        library.index_path.write_bytes(b'[]')
        rows = [{'type': 'preparation'}, {'type': 'style_recipe'}]
        doc = SimpleNamespace(document={'type': 'preparation', 'id': 'fixture', 'version': '1', 'payload': {'nested': []}},
                              entry={'type': 'preparation'})
        with patch('vwa.state.preset_store._decode_index', return_value=rows) as decode, \
                patch.object(library, '_builtin_records', return_value=()), \
                patch.object(library, '_load_record', return_value=doc) as load:
            library.snapshot(payload_type='preparation')['payloads']['fixture', '1']['nested'].append('changed')
            self.assertEqual(library.snapshot(payload_type='preparation')['payloads']['fixture', '1']['nested'], [])
            decode.assert_called_once()
            load.assert_called_once_with(rows[0])
            library.index_path.write_bytes(b'[ ]')
            library.snapshot(payload_type='preparation')
            self.assertEqual(decode.call_count, 2)

    def test_standalone_tuning_load_uses_legacy_session_when_present(self):
        source = str(self.root / 'melody.ustx')
        current = self.root / 'cache/tuning-sessions'
        legacy = self.root / 'jobs/tuning-sessions'
        project = SimpleNamespace(project={'path': source}, sha256='fixture')
        edits = MagicMock()
        edits.read.return_value = {'exists': True}
        with (patch.object(tuning_timeline.ProjectNotes, 'load', return_value=project),
              patch.object(tuning_timeline, 'verify_input'),
              patch.object(tuning_timeline.engine, 'digest', return_value='key'),
              patch.object(tuning_timeline.workflow, 'read_session',
                           return_value={'input_sha256': 'fixture', 'source': source, 'job': None}),
              patch.object(tuning_timeline, 'session_candidate', return_value=('saved result', ''))):
            args = (source, '', None, edits, current, Event())
            self.assertEqual(tuning_timeline.load_project(*args, legacy_sessions=legacy)[3],
                             current / 'key/session.json')
            prior = legacy / 'key/session.json'
            prior.parent.mkdir(parents=True)
            prior.touch()
            result = tuning_timeline.load_project(*args, legacy_sessions=legacy)
            self.assertEqual(result[3:5], (prior, 'saved result'))


class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def test_launcher_cache_contract(self):
        launcher = (APP_ROOT / 'tools/windows/Launcher.cs').read_text(encoding='utf-8')
        batch = (APP_ROOT / 'tools/portable/Start-Quick.bat').read_text(encoding='utf-8')
        shim = (APP_ROOT / 'src/vwa/app/launch.py').read_text(encoding='utf-8')
        for source in (launcher, batch, shim):
            self.assertIn('PYTHONPYCACHEPREFIX', source)
            self.assertNotIn('PYTHONDONTWRITEBYTECODE', source)
        self.assertIn('diagnostic ? "-B -u " : "-u "', launcher)
        self.assertIn('JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE', launcher)
        launch_lines = [line.strip() for line in batch.splitlines()
                        if '%VWA_PYTHON%' in line and 'launch.py' in line]
        self.assertEqual(len(launch_lines), 1)
        self.assertNotIn(' -B ', launch_lines[0])
        self.assertIn('-X "pycache_prefix=%PYTHONPYCACHEPREFIX%"', launch_lines[0])
        for line in batch.splitlines():
            if ' -B ' in line:
                self.assertIn(' -c ', line)
                self.assertNotIn('launch.py', line)
        self.assertNotIn('sys.dont_write_bytecode', shim)

    def test_catalog_indexes_once_and_auto_selects_runtime(self):
        class CountedEntries(list):
            passes = 0

            def __iter__(self):
                self.passes += 1
                return super().__iter__()

        entries = CountedEntries([{'file': 'dependencies/ffmpeg/ffmpeg.exe', 'bytes': 1}])
        reader = component_operations
        with patch.object(reader, 'dependency_manifest', return_value={'entries': entries}), \
                patch.object(reader, '_directory_bytes', side_effect=AssertionError('startup size crawl')), \
                patch.object(reader.optional_components, 'status',
                             return_value={'ready': True, 'installed_runtimes': ['cuda']}) as status, \
                patch.object(reader.optional_components, 'manifest', return_value={
                    'weights': [], 'shared_wheels': [], 'torch_wheels': {'cuda': {'bytes': 42}},
                }):
            rows = reader.catalog(runtime='auto')
            self.assertEqual(next(row for row in rows if row['id'] == 'roformer')['health']['target_runtime'], 'cuda')
            status.assert_called_once()
            self.assertEqual(entries.passes, 1)

    def test_scipy_is_loaded_on_main_thread_before_dsp_worker(self):
        imported, seen = [], []
        original = builtins.__import__

        def trace(name, *args, **kwargs):
            if name == 'scipy.signal':
                imported.append(current_thread())
                return SimpleNamespace(signal=object())
            return original(name, *args, **kwargs)

        lane = quick_work.WorkerLane(None, 'test-dsp', needs_scipy=True)
        self.addCleanup(lane.close)
        with patch.object(quick_work, '_scipy_checked', False), patch.object(builtins, '__import__', trace):
            self.assertEqual(imported, [])
            lane.start('dsp', lambda _stop, _send: seen.extend(imported), lambda *_: None)
            lane._job.future.result(timeout=1)
            quick_work.ensure_scipy_loaded()
        self.assertEqual(imported, [main_thread()])
        self.assertEqual(seen, [main_thread()])

    def test_parallel_shutdown_sets_every_stop_and_does_not_emit(self):
        release = Event()
        lanes = [quick_work.WorkerLane(None, f'test-worker-{index}') for index in range(3)]
        jobs, changes = [], []
        try:
            for lane in lanes:
                entered = Event()

                def work(_stop, _send, started=entered):
                    started.set()
                    release.wait()

                lane.start('work', work, lambda *_: None)
                self.assertTrue(entered.wait(1))
                jobs.append(lane._job)
                lane.changed.connect(lambda: changes.append('changed'))
                lane.activityChanged.connect(lambda: changes.append('activity'))
            for lane in lanes:
                lane.begin_close()
            self.assertTrue(all(job.stop.is_set() for job in jobs))
            start = monotonic()
            quick_work.wait_for_lanes(lanes, timeout=0.08)
            self.assertLess(monotonic() - start, 0.35)
            self.assertEqual(changes, [])
            self.assertTrue(all(not job.future.done() for job in jobs))
        finally:
            release.set()
            for lane in lanes:
                lane.close()
            for job in jobs:
                job.future.result(timeout=1)

    def test_preference_flush_timeout_preserves_pending_writes(self):
        release = Event()
        writes = []

        def save(changes):
            release.wait()
            writes.append(changes)

        deferred = quick_work.DeferredPreferenceWrites(None, save, self.fail)
        try:
            deferred.schedule({'theme': 'light'})
            start = monotonic()
            self.assertFalse(deferred.flush(timeout=0.05))
            self.assertLess(monotonic() - start, 0.5)
            deferred.schedule({'material': 'glass'})
            deferred.begin_close()
        finally:
            release.set()
            deferred.close()
        self.assertEqual(writes, [{'theme': 'light'}, {'material': 'glass'}])

    def test_taskbar_deduplicates_identical_com_updates(self):
        progress = TaskbarProgress(enabled=False)
        with (patch.object(progress, '_set_state') as state,
              patch.object(progress, '_set_value') as value):
            progress.sync_operations([{'done': 1, 'total': 3}])
            progress.sync_operations([{'done': 1, 'total': 3}])
        state.assert_called_once()
        value.assert_called_once_with(1, 3)

    def test_quick_guard_precedes_probe_and_preserves_primary_probe(self):
        calls = []
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, ExitStack() as stack:
            root = Path(tmp)
            stack.enter_context(patch.object(quick_app, 'ROOT', root))
            stack.enter_context(patch.dict(os.environ, {'VWA_TESTING': '0'}))
            stack.enter_context(patch.object(quick_app, 'configure_quick_runtime'))
            guard = SimpleNamespace(unlock=lambda: calls.append('unlock'))
            acquire = stack.enter_context(patch.object(quick_app, 'acquire_application_lock',
                                                        side_effect=lambda _root: calls.append('lock') or guard))
            marker = root / 'cache/startup-probe.json'

            def probe(_root, **_options):
                calls.append('probe')
                marker.parent.mkdir()
                marker.touch()
                return False, False

            stack.enter_context(patch.object(quick_app, '_begin_graphics_probe', side_effect=probe))
            stack.enter_context(patch.object(quick_app, '_run_workspace',
                                             side_effect=lambda *_: calls.append('gui') or 0))
            stack.enter_context(patch('vwa.app.operation_diagnostics.close_journal',
                                      side_effect=lambda _root: calls.append('journal')))
            self.assertEqual(quick_app.main([]), 0)
            self.assertEqual(calls, ['lock', 'probe', 'gui', 'unlock', 'journal'])
            self.assertFalse(marker.exists())
            marker.write_text('primary', encoding='utf-8')
            acquire.side_effect = None
            acquire.return_value = None
            stack.enter_context(patch.object(quick_app, '_notify_running_instance', return_value=True))
            calls.clear()
            self.assertEqual(quick_app.main([]), 2)
            self.assertEqual(marker.read_text(encoding='utf-8'), 'primary')
            self.assertEqual(calls, ['journal'])

    @unittest.skipUnless(os.name == 'nt', 'Windows extended-length paths')
    def test_legacy_migrator_extended_root_loads_qml_and_assets(self):
        # beta.4 launches the staging directory using its native filesystem path.
        root = Path(vwa_paths.native_path(APP_ROOT))
        engine, window, bridge, modes = quick_app.create_workspace(self.app, root=root, show=False)
        try:
            assets = window.property('assets')
            self.assertTrue(assets.isLocalFile())
            self.assertEqual(Path(assets.toLocalFile()), Path(vwa_paths.strip_extended_prefix(root)) / 'assets')
            self.assertNotIn('%3F', assets.toString())
        finally:
            if modes is not None:
                modes.close()
            bridge.close()
            window.close()
            engine.deleteLater()
            self.app.processEvents()

    def test_software_backend_disables_hardware_effects(self):
        from vwa.app.vwa_config import load_appearance
        appearance = {**load_appearance(), 'render_backend': 'software'}
        engine, window, bridge, modes = quick_app.create_workspace(
            self.app, show=False, appearance=appearance,
        )
        try:
            self.assertFalse(bool(window.property('hardwareEffects')))
        finally:
            if modes is not None:
                modes.close()
            bridge.close()
            window.close()
            engine.deleteLater()
            self.app.processEvents()

    def test_zero_byte_lock_file_recovers_on_startup(self):
        from vwa.ui.quick_runtime import acquire_application_lock

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            lock_path = root / 'cache/VWA.lock'
            lock_path.parent.mkdir(parents=True)
            lock_path.write_bytes(b'')
            guard = acquire_application_lock(root, is_live_peer=lambda: quick_app._probe_existing_instance(root))
            self.assertIsNotNone(guard)
            guard.unlock()

    def test_zero_byte_lock_probe_cleanup_does_not_leak_qcoreapplication(self):
        # Regression: quick_app's corrupted-lock probe used to create a QCoreApplication and
        # leave it alive; _run_workspace then failed with "Please destroy the QCoreApplication
        # singleton before creating a new QGuiApplication instance", crashing the first launch
        # after a power loss corrupted cache/VWA.lock. The probe must destroy its temporary app.
        import subprocess
        runtime = os.environ.get('VWA_TEST_QT6_ROOT') or ''
        paths = [str(APP_ROOT / 'src'), str(APP_ROOT)] + ([runtime] if runtime else [])
        env = {key: value for key, value in os.environ.items() if key != 'PYTHONPATH'}
        env.update(QT_QPA_PLATFORM='offscreen',
                   QT_QPA_FONTDIR=str(Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts'),
                   PYTHONUTF8='1')
        # The embedded app interpreter ignores PYTHONPATH, so the child must inject sys.path itself.
        code = (
            f'import sys; sys.path[:0] = {paths!r}; '
            'import tempfile; from pathlib import Path; '
            'from PySide6.QtCore import QCoreApplication; '
            'from vwa.ui import quick_app; '
            'from vwa.ui.quick_runtime import acquire_application_lock; '
            'tmp = Path(tempfile.mkdtemp()); (tmp / "cache").mkdir(parents=True); '
            '(tmp / "cache/VWA.lock").write_bytes(b""); '
            'guard = acquire_application_lock(tmp, is_live_peer=lambda: quick_app._probe_existing_instance(tmp)); '
            'print("GUARD_OK" if guard is not None else "GUARD_NONE"); '
            'print("SINGLETON_NONE" if QCoreApplication.instance() is None else "SINGLETON_LEFT"); '
            'guard.unlock() if guard is not None else None'
        )
        result = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True,
                                env=env, cwd=str(APP_ROOT), timeout=180)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('GUARD_OK', result.stdout)
        self.assertIn('SINGLETON_NONE', result.stdout)

    @unittest.skipUnless(os.name == 'nt', 'Windows legacy root presentation')
    def test_shell_mount_is_lazy_and_settings_warns_about_unsafe_root(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, patch.object(common, 'ROOT', Path(tmp)):
            vwa_config.save_config_changes({'output_directory': 'C:/'}, common.ROOT)
            engine, window, bridge, modes = quick_app.create_workspace(self.app, viewport=(1100, 680))
            try:
                self.assertIsNone(bridge.loaded_panel('support'))
                self.assertEqual(bridge.shellUpdateBanner, {})
                bridge.openSettingsTab('storage')
                deadline = monotonic() + 5
                names = []
                while monotonic() < deadline:
                    QTest.qWait(30)
                    names = [item.objectName() for item in visual_items(window.contentItem())]
                    if 'unsafeJobRootWarning' in names:
                        break
                support = bridge.loaded_panel('support')
                self.assertTrue(any(row['unsafe'] and row['isActive'] for row in support.registeredJobRoots))
                self.assertIn('unsafeJobRootWarning', names)
                self.assertIn('unsafeJobRootAction', names)
            finally:
                modes.close()
                bridge.close()
                window.close()
                engine.deleteLater()
                self.app.processEvents()

    def test_restored_geometry_survives_first_fit(self):
        window = QWindow()
        window.setFlags(Qt.WindowType.FramelessWindowHint)
        area = self.app.primaryScreen().availableGeometry()
        size = QSize(min(700, area.width()), min(500, area.height()))
        window.resize(size)
        window.setPosition(area.topLeft())
        window.show()
        modes = WindowModes(self.app, window, QSize(1440, 900), restored=True)
        try:
            modes.fit_normal_window()
            self.assertEqual(window.size(), size)
        finally:
            modes.close()
            window.close()


if __name__ == '__main__':
    unittest.main()
