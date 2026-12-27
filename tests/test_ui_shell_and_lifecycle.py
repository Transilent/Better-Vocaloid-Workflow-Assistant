"""Ui shell and lifecycle regression tests."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

APP = Path(__file__).resolve().parents[1]
SRC = APP / 'src'
for entry in (SRC, APP, APP / 'tests'):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

os.environ.setdefault('VWA_TESTING', '1')
os.environ.setdefault('BVWA_TESTING', '1')
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

if 'PySide6' not in sys.modules:
    from vwa.ui.quick_runtime import configure_quick_runtime

    for candidate in (
        os.environ.get('VWA_TEST_QT6_ROOT', ''),
        str(APP / 'runtime/qt6'),
        str(APP.parent / 'preview/vwa/runtime/qt6'),
    ):
        if candidate and Path(candidate).is_dir():
            configure_quick_runtime(APP, candidate, software=True)
            break

from PySide6.QtCore import QCoreApplication, QObject  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402

from vwa.app import common, vwa_config  # noqa: E402
from vwa.chorus.chorus_project import ChorusProject, Recording  # noqa: E402
from vwa.state import project_state, task_contract, task_index, task_store, ui_state  # noqa: E402
from vwa.ui.quick_ux_hub import QuickUxHub  # noqa: E402


def _ensure_qt():
    return QGuiApplication.instance() or QCoreApplication.instance() or QGuiApplication([sys.argv[0]])


def _write_pcm16_wav(path: Path, frames: int = 4800, rate: int = 48000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), 'wb') as stream:
        stream.setnchannels(2)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes(b'\x00\x00\x01\x00' * frames)
    return path


class Wave2PersistenceAndPathsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_qt()

    def test_project_state_backups_recovery_corrupt_and_future_readonly(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='w2-proj-', ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / 'jobs/song-alpha'
            for title in ('v1', 'v2', 'v3', 'v4'):
                project_state.update_project(job, {'title': title})

            proj_file = job / project_state.PROJECT_FILE
            bak1 = job / (project_state.PROJECT_FILE + '.bak-1')
            bak2 = job / (project_state.PROJECT_FILE + '.bak-2')
            bak3 = job / (project_state.PROJECT_FILE + '.bak-3')
            self.assertTrue(proj_file.is_file() and bak1.is_file() and bak2.is_file())
            self.assertFalse(bak3.exists())
            self.assertEqual(json.loads(proj_file.read_text(encoding='utf-8'))['title'], 'v4')
            self.assertEqual(json.loads(bak1.read_text(encoding='utf-8'))['title'], 'v3')
            self.assertEqual(json.loads(bak2.read_text(encoding='utf-8'))['title'], 'v2')

            # Corrupt primary -> auto-fallback to .bak-1 and preserve .corrupt-* artifact.
            proj_file.write_text('{truncated', encoding='utf-8')
            recovered = project_state.read_project(job)
            self.assertEqual(recovered['title'], 'v3')
            self.assertEqual(project_state.consume_project_recovery(job), 'bak-1')
            corrupt_files = list(job.glob(project_state.PROJECT_FILE + '.corrupt-*'))
            self.assertEqual(len(corrupt_files), 1)
            self.assertEqual(corrupt_files[0].read_text(encoding='utf-8'), '{truncated')

            # Delete .bak-1 and corrupt primary again -> falls back to .bak-2.
            bak1.unlink()
            proj_file.write_text('{"schema_version": "bad"}', encoding='utf-8')
            recovered2 = project_state.read_project(job)
            self.assertEqual(recovered2['title'], 'v2')
            self.assertEqual(project_state.consume_project_recovery(job), 'bak-2')

            # Future schema read-only protection.
            future_doc = {'schema_version': project_state.SCHEMA_VERSION + 7, 'title': 'Future Song'}
            future_raw = json.dumps(future_doc, indent=2)
            proj_file.write_text(future_raw, encoding='utf-8')
            with self.assertRaises(ValueError):
                project_state.read_project(job)
            ro_doc = project_state.read_project(job, allow_future_readonly=True)
            self.assertTrue(ro_doc['future_readonly'])
            self.assertEqual(ro_doc['title'], 'Future Song')
            self.assertEqual(ro_doc['schema_version'], project_state.SCHEMA_VERSION + 7)
            with self.assertRaises(ValueError):
                project_state.update_project(job, {'title': 'Overwrite Attempt'})
            self.assertEqual(proj_file.read_text(encoding='utf-8'), future_raw)

    def test_config_backups_corrupt_quarantine_and_obsolete_cleanup(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='w2-cfg-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            cfg_file = root / 'config.json'
            vwa_config.save_config_changes({'theme': 'dark'}, root)
            vwa_config.save_config_changes({'theme': 'light'}, root)
            vwa_config.save_config_changes({'theme': 'system'}, root)
            self.assertTrue((root / 'config.json.bak-1').is_file())
            self.assertTrue((root / 'config.json.bak-2').is_file())

            cfg_file.write_text('{broken-json', encoding='utf-8')
            loaded, warnings = vwa_config.load_validated_config(root)
            self.assertEqual(loaded['theme'], 'light')
            self.assertTrue(any('config_recovered_from_bak-1' in w for w in warnings))
            self.assertTrue(list(root.glob('config.json.corrupt-*')))

            # Stale signalsmith_8khz + ghfast cleanup (while preserving unrelated legacy values).
            v4_stale = {
                'schema_version': vwa_config.CONFIG_SCHEMA_VERSION,
                'chorus_pitch_engine': 'signalsmith_8khz',
                'hardware': {'chorus_pitch_engine': 'signalsmith_8khz'},
                'network_storage': {'preferred_mirror': 'ghfast'},
            }
            cfg_file.write_text(json.dumps(v4_stale), encoding='utf-8')
            cleaned, _ = vwa_config.load_validated_config(root, persist_migration=True)
            self.assertNotIn('chorus_pitch_engine', cleaned)
            self.assertNotIn('chorus_pitch_engine', cleaned['hardware'])
            self.assertEqual(cleaned['download_source'], 'mirror')
            persisted = json.loads(cfg_file.read_text(encoding='utf-8'))
            self.assertNotIn('chorus_pitch_engine', persisted)
            self.assertNotIn('chorus_pitch_engine', persisted['hardware'])

            # Check UI state backups & corrupt recovery as well.
            ui_state.save_ui_state({'last_page': 'tuning'}, root)
            ui_state.save_ui_state({'last_page': 'chorus'}, root)
            ui_file = root / ui_state.UI_STATE_REL
            self.assertTrue((root / 'cache/ui-state.json.bak-1').is_file())
            ui_file.write_text('{corrupt-ui', encoding='utf-8')
            ui_state._UI_STATE_CACHE.invalidate(root)
            self.assertEqual(ui_state.load_last_route(root), 'tuning')
            self.assertTrue(list((root / 'cache').glob('ui-state.json.corrupt-*')))

            # Verify templates cleaned up.
            example_cfg = json.loads((APP / 'packaging/config.example.json').read_text(encoding='utf-8'))
            self.assertNotIn('chorus_pitch_engine', example_cfg.get('hardware', {}))
            self.assertEqual(example_cfg['hardware']['alignment_engine'], 'tifa')
            self.assertIs(example_cfg['updates']['auto_download'], True)
            features = json.loads((APP / 'components/runtime-features.json').read_text(encoding='utf-8'))
            self.assertNotIn('core_repair_archive', features)

    def test_ux_hub_select_audio_output_device_persists_through_hardware_schema(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='w2-uxdev-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            vwa_config.save_config_changes({'audio_output_device': 'Old-Speaker'}, root)
            toasts = []

            class _BridgeStub(QObject):
                def pushToast(self, msg, _lvl='info'):
                    toasts.append(msg)

            bridge = _BridgeStub()
            hub = QuickUxHub(bridge, root=root)
            self.assertEqual(hub.selectedAudioOutputDevice, 'Old-Speaker')

            hub.selectAudioOutputDevice('Studio-DAC-USB')
            self.assertEqual(hub.selectedAudioOutputDevice, 'Studio-DAC-USB')
            reloaded, _ = vwa_config.load_validated_config(root=root, persist_migration=False)
            self.assertEqual(reloaded['audio_output_device'], 'Studio-DAC-USB')
            self.assertEqual(reloaded['hardware']['audio_device_id'], 'Studio-DAC-USB')

            fresh_hub = QuickUxHub(bridge, root=root)
            self.assertEqual(fresh_hub.selectedAudioOutputDevice, 'Studio-DAC-USB')
            fresh_hub.selectAudioOutputDevice('')
            reloaded_default, _ = vwa_config.load_validated_config(root=root, persist_migration=False)
            self.assertEqual(reloaded_default['audio_output_device'], '')
            self.assertEqual(reloaded_default['hardware']['audio_device_id'], 'auto')

    def test_layout_roots_jobs_prefix_and_vwachorus_directory_rename(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='w2-layout-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            # Test both velopack_portable and velopack_installed modes in isolated subprocesses.
            for mode in ('velopack_portable', 'velopack_installed'):
                install = root / mode / 'current'
                install.mkdir(parents=True)
                (install.parent / 'Update.exe').write_bytes(b'upd')
                if mode == 'velopack_portable':
                    (install.parent / '.portable').write_text('', encoding='utf-8')
                local_app = root / f'{mode}-localapp'
                user_home = root / f'{mode}-home'
                local_app.mkdir(parents=True, exist_ok=True)
                user_home.mkdir(parents=True, exist_ok=True)
                probe = f"import os, sys\nfrom pathlib import Path\nsys.path.insert(0, {str(SRC)!r})\n" + r"""
import vwa
from vwa.app.vwa_paths import app_path, saved_path

roots = vwa.resolve_layout_roots(Path(os.environ['TEST_APP_ROOT']))
expected_mode = os.environ['EXPECTED_MODE']
assert roots.mode == expected_mode, (roots.mode, expected_mode)

vwa.DEFAULT_JOBS_ROOT = roots.default_jobs_root
vwa.DATA_ROOT = roots.data_root
vwa.COMPONENTS_ROOT = roots.components_root
from vwa.app import vwa_paths
vwa_paths.DEFAULT_JOBS_ROOT = roots.default_jobs_root
vwa_paths.DATA_ROOT = roots.data_root
vwa_paths.COMPONENTS_ROOT = roots.components_root
vwa_paths.ROOT = roots.app_root

song_audio = roots.default_jobs_root / 'song-42' / 'audio' / 'vocals.wav'
assert vwa_paths.saved_path(song_audio) == '@jobs/song-42/audio/vocals.wav'
assert vwa_paths.app_path('@jobs/song-42/audio/vocals.wav') == song_audio.resolve()
assert vwa_paths.app_path('@/jobs/song-42/audio/vocals.wav') == song_audio.resolve()
try:
    vwa_paths.app_path('@jobs/../escape.wav')
    raise AssertionError('traversal accepted')
except ValueError:
    pass
print('PATHS_OK')
"""
                env = {
                    'PATH': os.environ.get('PATH', ''),
                    'SYSTEMROOT': os.environ.get('SYSTEMROOT', ''),
                    'PYTHONUTF8': '1',
                    'PYTHONDONTWRITEBYTECODE': '1',
                    'LOCALAPPDATA': str(local_app),
                    'USERPROFILE': str(user_home),
                    'TEST_APP_ROOT': str(install),
                    'EXPECTED_MODE': mode,
                }
                res = subprocess.run([sys.executable, '-B', '-c', probe], capture_output=True, text=True, env=env, check=True)
                self.assertIn('PATHS_OK', res.stdout)

            # .vwachorus directory rename portability + backups.
            jobs_root = root / 'jobs_root'
            job_wav = _write_pcm16_wav(jobs_root / 'shared-song/audio/backing.wav')
            dir_a = root / 'chorus-folder-a'
            local_wav = _write_pcm16_wav(dir_a / 'stems/lead.wav')
            with patch('vwa.chorus.chorus_project.DEFAULT_JOBS_ROOT', jobs_root):
                from vwa.app import vwa_paths
                with patch.object(vwa_paths, 'DEFAULT_JOBS_ROOT', jobs_root):
                    rec_local = Recording.read(local_wav, 'vocal', identity='lead')
                    rec_job = Recording.read(job_wav, 'backing', identity='bg')
                    project = ChorusProject('Portable Song', 'proj-1', 48000, (rec_local, rec_job))
                    saved_file = project.save(dir_a / 'song.vwachorus')
                    raw_doc = json.loads(saved_file.read_text(encoding='utf-8'))
                    self.assertEqual(raw_doc['tracks'][0]['path'], 'stems/lead.wav')
                    self.assertEqual(raw_doc['tracks'][1]['path'], '@jobs/shared-song/audio/backing.wav')

                    # Save a second time to create .bak-1.
                    project2 = ChorusProject('Portable Song v2', 'proj-1', 48000, (rec_local, rec_job))
                    project2.save(saved_file)
                    self.assertTrue((dir_a / 'song.vwachorus.bak-1').is_file())

                    # Rename parent directory and verify open succeeds transparently.
                    dir_b = root / 'chorus-folder-renamed'
                    dir_a.rename(dir_b)
                    reopened = ChorusProject.open(dir_b / 'song.vwachorus')
                    self.assertEqual(reopened.title, 'Portable Song v2')
                    self.assertEqual(Path(reopened.tracks[0].path).resolve(), (dir_b / 'stems/lead.wav').resolve())
                    self.assertEqual(Path(reopened.tracks[1].path).resolve(), job_wav.resolve())

                    # Corrupt primary after rename -> fallback to .bak-1 and keep .corrupt-*.
                    renamed_file = dir_b / 'song.vwachorus'
                    renamed_file.write_text('{bad-chorus', encoding='utf-8')
                    recovered = ChorusProject.open(renamed_file)
                    self.assertEqual(recovered.title, 'Portable Song')
                    self.assertTrue(list(dir_b.glob('song.vwachorus.corrupt-*')))

    def test_task_store_hot_refresh_query_only_and_case_insensitive_keys(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='w2-task-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            job = root / 'jobs/SongOne'
            job.mkdir(parents=True)
            (job / 'request.json').write_text('{"source_title":"SongOne"}', encoding='utf-8')

            with patch.object(common, 'ROOT', root), patch.object(task_store, 'ROOT', root):
                with patch.object(task_contract, 'handoff', return_value='audio_ready') as handoff:
                    first = task_store.records()
                    self.assertEqual(len(first), 1)
                    self.assertEqual(handoff.call_count, 1)

                with (
                    patch.object(task_contract, 'handoff', side_effect=AssertionError('handoff called on hot refresh')),
                    patch.object(common, 'job_directories', return_value=[job]),
                    patch.object(Path, 'resolve', side_effect=AssertionError('resolve called on hot refresh')),
                ):
                    second = task_store.records()
                    self.assertEqual(len(second), 1)

                # Test query_only enforcement instead of ?mode=ro.
                conns = []
                real_connect = sqlite3.connect

                def capture_conn(*args, **kwargs):
                    conn = real_connect(*args, **kwargs)
                    conns.append(conn)
                    return conn

                with patch.object(sqlite3, 'connect', side_effect=capture_conn) as connect:
                    entries, healthy = task_index.load_cached_entries(root)
                    self.assertTrue(healthy)
                    self.assertFalse(str(connect.call_args.args[0]).endswith('?mode=ro'))
                    self.assertFalse(bool(connect.call_args.kwargs.get('uri', False)))
                # Open readonly check directly on PRAGMA query_only connection.
                with real_connect(str(task_index.index_path(root)), timeout=0.05) as ro_conn:
                    ro_conn.execute('PRAGMA query_only = ON')
                    with self.assertRaises(sqlite3.OperationalError):
                        ro_conn.execute("INSERT INTO meta(key, value) VALUES('x', 'y')")

                # Case-insensitive keys must not duplicate rows on Windows / NOCASE schema.
                upper_key = str(job).upper()
                lower_key = str(job).lower()
                sample = {
                    upper_key: {
                        'stamps': {'request.json': [10, 20]},
                        'row': {'title': 'Song Upper', 'request': {}, 'status': {}, 'modified': 100.0},
                    },
                    lower_key: {
                        'stamps': {'request.json': [10, 20]},
                        'row': {'title': 'Song Lower', 'request': {}, 'status': {}, 'modified': 200.0},
                    },
                }
                self.assertTrue(task_index.sync_entries(root, sample))
                with real_connect(str(task_index.index_path(root)), timeout=0.05) as check_conn:
                    count = check_conn.execute('SELECT COUNT(*) FROM tasks').fetchone()[0]
                self.assertEqual(count, 1)


import ctypes


import threading
import time
from types import SimpleNamespace


from PySide6.QtCore import QCoreApplication, QObject, QTimer  # noqa: E402


from vwa.app import compute_worker, process_control, vwa_io  # noqa: E402
from vwa.ui import quick_bridge, quick_tuning, quick_work  # noqa: E402


def _pid_alive(pid: int) -> bool:
    if os.name != 'nt' or not pid:
        return False
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x1000, False, int(pid))
    if not handle:
        return False
    code = ctypes.c_ulong()
    try:
        if not kernel.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code)):
            return False
        return code.value == 259
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


class Wave2ShutdownAndJobsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_qt()

    def test_worker_lane_daemon_exits_quickly_on_uninterruptible_sleep(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='w2-lane-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            probe_script = root / 'probe_lane.py'
            probe_script.write_text(
                f"import os, sys, threading, time\n"
                f"from pathlib import Path\n"
                f"APP = Path({str(APP)!r})\n"
                f"sys.path[:0] = [str(APP / 'src'), str(APP)]\n"
                f"from vwa.ui.quick_runtime import configure_quick_runtime\n"
                f"qt_root = os.environ.get('VWA_TEST_QT6_ROOT') or str(APP / 'runtime/qt6')\n"
                f"if not Path(qt_root).is_dir():\n"
                f"    cand = APP.parent / 'preview/vwa/runtime/qt6'\n"
                f"    if cand.is_dir(): qt_root = str(cand)\n"
                f"configure_quick_runtime(APP, qt_root, software=True)\n"
                f"from PySide6.QtCore import QCoreApplication, QObject\n"
                f"from vwa.ui.quick_work import WorkerLane\n"
                f"app = QCoreApplication([sys.argv[0]])\n"
                f"owner = QObject()\n"
                f"lane = WorkerLane(owner, 'probe-uninterruptible')\n"
                f"started = threading.Event()\n"
                f"def work(_stop, _send):\n"
                f"    started.set()\n"
                f"    time.sleep(8.0)\n"
                f"lane.start('sleep', work, lambda _v, _e: None)\n"
                f"assert started.wait(3.0)\n"
                f"print('STARTED', flush=True)\n"
                f"lane.close(1.0)\n"
                f"assert lane.has_straggler\n"
                f"print('CLOSED', flush=True)\n",
                encoding='utf-8',
            )
            env = {
                **os.environ,
                'QT_QPA_PLATFORM': 'offscreen',
                'PYTHONUTF8': '1',
                'PYTHONDONTWRITEBYTECODE': '1',
            }
            if not env.get('VWA_TEST_QT6_ROOT'):
                for candidate in (APP / 'runtime/qt6', APP.parent / 'preview/vwa/runtime/qt6'):
                    if candidate.is_dir():
                        env['VWA_TEST_QT6_ROOT'] = str(candidate)
                        break
            proc = subprocess.Popen(
                [sys.executable, '-B', '-u', str(probe_script)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding='utf-8',
                errors='replace',
                env=env,
            )
            close_started = None
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    if line.strip() == 'STARTED':
                        close_started = time.monotonic()
                        break
                self.assertIsNotNone(close_started, proc.stderr.read() if proc.stderr else 'never started')
                exit_code = proc.wait(timeout=3.5)
                elapsed = time.monotonic() - close_started
            finally:
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    if stream is not None:
                        stream.close()
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2.0)
            self.assertEqual(exit_code, 0)
            self.assertLessEqual(elapsed, 2.5, f'Process hung past deadline ({elapsed:.2f}s)')

    def test_compute_worker_close_timeout_kills_and_unblocks_locked_call(self):
        client = compute_worker.ComputeWorkerClient()
        proc = subprocess.Popen(
            [
                sys.executable, '-B', '-c',
                "import sys, time; sys.stdout.buffer.write(b'RDY'); sys.stdout.buffer.flush(); time.sleep(60)",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        process_control.assign_process_job(proc)
        try:
            assert proc.stdout is not None
            self.assertEqual(proc.stdout.read(3), b'RDY')
            client._proc = proc

            # Concurrent call() holds client._lock waiting on unresponsive binary child stdout.
            errors = []
            entered_lock = threading.Event()
            original_read_frame = compute_worker._read_frame

            def tracked_read_frame(stream):
                entered_lock.set()
                return original_read_frame(stream)

            call_done = threading.Event()

            def run_call():
                try:
                    with patch.object(compute_worker, '_read_frame', side_effect=tracked_read_frame):
                        client.call('ping', {})
                except Exception as exc:
                    errors.append(exc)
                finally:
                    call_done.set()

            worker = threading.Thread(target=run_call, daemon=True)
            worker.start()
            self.assertTrue(entered_lock.wait(2.0))
            time.sleep(0.05)

            started = time.monotonic()
            # Force TimeoutExpired during close() while child ignores stdin.
            with patch.object(proc, 'wait', side_effect=[subprocess.TimeoutExpired('py', 0.5), 0]):
                client.close()
            elapsed = time.monotonic() - started
            self.assertTrue(call_done.wait(2.0), 'Blocked call() deadlocked on self._lock')
            self.assertLess(elapsed, 2.5)
            self.assertIsNotNone(proc.poll())
            self.assertTrue(errors)
        finally:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2.0)

    def test_quick_bridge_single_shared_deadline_and_tuning_timers_stopped(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='w2-bridge-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            (root / 'jobs').mkdir(parents=True, exist_ok=True)
            (root / 'config.json').write_text('{"schema_version":4}', encoding='utf-8')
            parent_obj = QObject()
            lanes = [quick_work.WorkerLane(parent_obj, f'sleep-lane-{idx}') for idx in range(3)]
            started_events = [threading.Event() for _ in lanes]
            for idx, lane in enumerate(lanes):
                ev = started_events[idx]
                lane.start('sleep', lambda _s, _p, ev=ev: (ev.set(), time.sleep(5.0)), lambda _v, _e: None)
            for ev in started_events:
                self.assertTrue(ev.wait(2.0))

            class _Panel(QObject):
                def __init__(self, lane, parent=None):
                    super().__init__(parent)
                    self.worker = lane

                def close(self, timeout=2.5):
                    self.worker.close(timeout=timeout)

            fake_panels = {
                name: _Panel(lanes[idx], parent_obj)
                for idx, name in enumerate(('tuning', 'converter', 'delivery'))
            }

            fake_bridge = SimpleNamespace(
                _closed=False,
                _warm_cancel=threading.Event(),
                stopSeparationAudition=lambda: None,
                _audition_player=SimpleNamespace(cleanup=lambda: None),
                _navigation_work=SimpleNamespace(close=lambda timeout: None),
                _task_safety_timer=QTimer(),
                _route_refresh_timer=QTimer(),
                _operation_timer=QTimer(),
                audio_focus=SimpleNamespace(close=lambda: None),
                piano_tone=SimpleNamespace(stop=lambda: None),
                _preparation_writes=SimpleNamespace(
                    begin_close=lambda: None, wait_closed=lambda _t=0: None, has_straggler=False,
                ),
                _songs=SimpleNamespace(close=lambda timeout=2.5: None),
                _recovery=SimpleNamespace(close=lambda: None),
                findChildren=lambda cls: lanes if cls is quick_work.WorkerLane else [],
                loaded_panel=lambda name: fake_panels.get(name),
            )
            t0 = time.monotonic()
            had_stragglers = quick_bridge.QuickBridge.close(fake_bridge, timeout=1.2)
            elapsed = time.monotonic() - t0
            self.assertTrue(fake_bridge._warm_cancel.is_set())
            self.assertTrue(had_stragglers)
            self.assertLessEqual(elapsed, 3.0, f'Expected single shared deadline (~1.2s), got {elapsed:.2f}s')

            # Verify QuickTuning.close stops its timers and respects timeout parameter.
            tuning = quick_tuning.QuickTuning(parent_obj, quick_work.WorkerLane(parent_obj, 'qt-tuning-main'), root=root)
            tuning._review_audio_timer.start()
            tuning._viewport_settle.start()
            tuning._selection_notify.start()
            tuning.close(timeout=0.5)
            self.assertFalse(tuning._review_audio_timer.isActive())
            self.assertFalse(tuning._viewport_settle.isActive())
            self.assertFalse(tuning._selection_notify.isActive())

    @unittest.skipUnless(os.name == 'nt', 'Win32 Job Object is Windows-only')
    def test_assign_process_job_and_terminate_all_managed_jobs_kills_tree(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='w2-job-', ignore_cleanup_errors=True) as tmp:
            pid_file = Path(tmp) / 'grandchild.pid'
            launcher = Path(tmp) / 'spawn_tree.py'
            launcher.write_text(
                "import subprocess, sys, time\n"
                "from pathlib import Path\n"
                "child = subprocess.Popen([sys.executable, '-B', '-c', 'import time; time.sleep(60)'], "
                "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
                "Path(sys.argv[1]).write_text(str(child.pid), encoding='utf-8')\n"
                "time.sleep(60)\n",
                encoding='utf-8',
            )
            proc = subprocess.Popen(
                [sys.executable, '-B', str(launcher), str(pid_file)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
            try:
                self.assertTrue(process_control.assign_process_job(proc))
                for _ in range(150):
                    if pid_file.is_file() and pid_file.read_text(encoding='utf-8').strip():
                        break
                    time.sleep(0.02)
                self.assertTrue(pid_file.is_file(), 'Grandchild PID was never created')
                grandchild_pid = int(pid_file.read_text(encoding='utf-8').strip())
                self.assertTrue(_pid_alive(grandchild_pid))

                process_control.terminate_all_managed_jobs()
                proc.wait(timeout=3.0)
                for _ in range(80):
                    if not _pid_alive(grandchild_pid):
                        break
                    time.sleep(0.02)
                self.assertIsNotNone(proc.poll())
                self.assertFalse(_pid_alive(grandchild_pid))
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2.0)

    def test_cleanup_stale_temp_files_accepts_stop_is_set_callable(self):
        with tempfile.TemporaryDirectory(dir=APP / 'work', prefix='w2-tmpclean-', ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            stale = root / 'state.json.deadbeef.tmp'
            stale.touch()
            old_ts = time.time() - 7200
            os.utime(stale, (old_ts, old_ts))
            stop = threading.Event()
            stop.set()
            vwa_io.cleanup_stale_temp_files((root,), check=stop.is_set)
            self.assertTrue(stale.exists(), 'Set stop callable must short-circuit cleanup cleanly')
            stop.clear()
            vwa_io.cleanup_stale_temp_files((root,), check=stop.is_set)
            self.assertFalse(stale.exists())


import ast


from PySide6.QtCore import QCoreApplication, QSize, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QWindow
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtTest import QTest

from vwa import APP_ROOT
from vwa.ui import quick_window_modes as qwm
from vwa.ui.quick_bridge import QuickBridge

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
        exit_dialogs_qml = (APP_ROOT / 'src/quick_ui/ShellExitDialogs.qml').read_text(encoding='utf-8')
        self.assertIn('property bool allowClose: false', main_qml)
        self.assertIn('property bool closingAnimRunning: false', main_qml)
        self.assertIn('Qt.platform.os !== "windows"', main_qml)
        self.assertIn('controller.cancelPendingExit()', exit_dialogs_qml)


if __name__ == '__main__':
    unittest.main()
