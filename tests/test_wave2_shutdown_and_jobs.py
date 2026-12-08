"""Wave 2 Sub-Package 2.1 regression suite: daemon shutdown, deadlines, and job objects."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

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

from PySide6.QtCore import QCoreApplication, QObject, QTimer  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402

from vwa.app import compute_worker, process_control, vwa_io  # noqa: E402
from vwa.ui import quick_bridge, quick_tuning, quick_work  # noqa: E402


def _ensure_qt():
    return QGuiApplication.instance() or QCoreApplication.instance() or QGuiApplication([sys.argv[0]])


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


if __name__ == '__main__':
    unittest.main(verbosity=2)
