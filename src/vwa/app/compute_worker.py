"""Resident GIL-isolated compute subprocess for heavy score/curve work.

Runs pure-Python / NumPy score parsing, studio curve synthesis, and preset/index
scans in a dedicated child Python process so Qt Quick's GUI thread never stalls
waiting on Python's GIL.
"""
from __future__ import annotations

import atexit
import logging
import os
from pathlib import Path
import pickle
import struct
import subprocess
import sys
import threading
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

from vwa import APP_ROOT

_HEADER = struct.Struct('<I')
_MAX_FRAME_BYTES = 128 * 1024 * 1024
_CURVE_MAGIC = b'VWAC1'


def pack_curves_f32(curves: dict[str, list[np.ndarray]]) -> bytes:
    """Serialize named lists of (N, 2) float32 curve segments into compact binary bytes."""
    import numpy as np
    parts = [_CURVE_MAGIC, struct.pack('<I', len(curves))]
    for name, rows in curves.items():
        name_b = name.encode('utf-8')
        parts.append(struct.pack('<HI', len(name_b), len(rows)))
        parts.append(name_b)
        for arr in rows:
            a = np.ascontiguousarray(arr, dtype=np.float32)
            if a.ndim != 2 or a.shape[1] != 2:
                a = a.reshape(-1, 2)
            parts.append(struct.pack('<I', len(a)))
            if len(a):
                parts.append(a.tobytes())
    return b''.join(parts)


def unpack_curves_f32(raw: bytes | memoryview) -> dict[str, list[np.ndarray]]:
    """Deserialize compact binary curve bytes created by pack_curves_f32()."""
    import numpy as np
    mv = memoryview(raw)
    if len(mv) < len(_CURVE_MAGIC) + 4 or bytes(mv[:len(_CURVE_MAGIC)]) != _CURVE_MAGIC:
        raise ValueError('Invalid binary curve header')
    pos = len(_CURVE_MAGIC)
    (count,) = struct.unpack_from('<I', mv, pos)
    pos += 4
    result: dict[str, list[np.ndarray]] = {}
    for _ in range(count):
        name_len, row_count = struct.unpack_from('<HI', mv, pos)
        pos += 6
        name = bytes(mv[pos:pos + name_len]).decode('utf-8')
        pos += name_len
        rows = []
        for _ in range(row_count):
            (n_pts,) = struct.unpack_from('<I', mv, pos)
            pos += 4
            n_bytes = n_pts * 8
            if n_pts:
                arr = np.frombuffer(mv[pos:pos + n_bytes], dtype=np.float32).reshape(n_pts, 2).copy()
                pos += n_bytes
            else:
                arr = np.empty((0, 2), dtype=np.float32)
            rows.append(arr)
        result[name] = rows
    return result


def _write_frame(stream, obj) -> None:
    payload = pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL)
    if len(payload) > _MAX_FRAME_BYTES:
        raise ValueError(f'Compute worker payload exceeds limit ({len(payload)} bytes)')
    stream.write(_HEADER.pack(len(payload)))
    stream.write(payload)
    stream.flush()


def _read_exact(stream, size: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < size:
        chunk = stream.read(size - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def _read_frame(stream):
    header = _read_exact(stream, _HEADER.size)
    if header is None:
        return None
    (length,) = _HEADER.unpack(header)
    if length > _MAX_FRAME_BYTES:
        raise ValueError(f'Compute worker frame too large ({length} bytes)')
    payload = _read_exact(stream, length)
    if payload is None:
        return None
    return pickle.loads(payload)


# ---------------------------------------------------------------------------
# Child-process handlers (allowlisted operations only)
# ---------------------------------------------------------------------------

_WORKER_MATERIAL_CACHE: dict[tuple, tuple] = {}
_WORKER_BASE_CACHE: dict[tuple, tuple] = {}


def _handle_ping(payload: dict) -> dict:
    return {'ok': True, 'pid': os.getpid(), 'echo': payload.get('echo')}


def _handle_studio_curves(payload: dict) -> dict:
    from vwa.tuning import tuning_workflow as workflow
    from vwa.tuning.tuning_timeline import ProjectNotes

    path = payload['path']
    expected_sha = payload['sha256']
    content_key = (
        path,
        expected_sha,
        payload['options_key'],
        payload['amounts_key'],
        payload['gestures_key'],
        payload['handoff_key'],
    )
    cached = _WORKER_MATERIAL_CACHE.get(content_key)
    if cached is None:
        options = payload.get('options')
        handoff = payload.get('handoff') or {}
        amounts = payload.get('amounts') or {}
        gestures = payload.get('gestures') or []
        base_key = path, expected_sha, bool((options or {}).get('allow_curve_edits', True))
        base = _WORKER_BASE_CACHE.get(base_key)
        if base is None:
            snapshot = workflow.read_source(path)
            if snapshot.sha256 != expected_sha:
                return {'stale': True}
            proj = ProjectNotes.load(path, expected_sha256=expected_sha, snapshot=snapshot,
                                     allow_curve_edits=base_key[-1])
            if len(_WORKER_BASE_CACHE) >= 3:
                _WORKER_BASE_CACHE.pop(next(iter(_WORKER_BASE_CACHE)))
            _WORKER_BASE_CACHE[base_key] = snapshot, proj
        else:
            snapshot, proj = base
        sty = {}
        baseline = snapshot
        output = snapshot.data
        score_base = [snapshot.data]
        if options and (options.get('expression_mode') == 'preserve'
                        or (options.get('expression_mode') == 'reference' and options.get('reference_sources'))):
            try:
                baseline = workflow.reference_snapshot(snapshot, options, handoff)
                score_base[0] = baseline.data
                output, _report = workflow.apply_snapshot(
                    baseline, options, cache=handoff.get('cache'),
                    handoff=handoff, identity_snapshot=snapshot,
                    score_editor=proj.score_editor if baseline is snapshot else None,
                    observe_score=lambda data: score_base.__setitem__(0, data),
                    observe_style=lambda data: sty.update(proj.pitch_layer.curve_sources(data)),
                )
            except ValueError:
                baseline = snapshot
        output = workflow.blend_studio_expression(
            score_base[0], output, snapshot.format, workflow.studio_blend_amounts(options, amounts))
        output = workflow.paint_studio_expression(output, snapshot.format, gestures)
        if len(_WORKER_MATERIAL_CACHE) >= 3:
            _WORKER_MATERIAL_CACHE.pop(next(iter(_WORKER_MATERIAL_CACHE)))
        cached = (snapshot.format, output, sty, proj)
        _WORKER_MATERIAL_CACHE[content_key] = cached

    source_format, output, sty, proj = cached
    track_index = payload.get('track_index')
    focused = payload.get('focused') or []
    first = float(payload['first'])
    last = float(payload['last'])
    note_patches = payload.get('note_patches') or {}
    expression = workflow.studio_expression(output, source_format, track_index)
    plot = proj.pitch_layer.plot(focused, first, last, sty, note_patches,
                                (payload.get('options') or {}).get('note_edits'))
    return {
        'stale': False,
        'plot': plot,
        'style': sty,
        'expression': expression,
    }


def _handle_preset_scan(payload: dict) -> dict:
    from vwa.state.preset_store import PresetStore

    store = PresetStore(Path(payload['directory']))
    payload_type = payload.get('payload_type')
    return store.snapshot(payload_type=payload_type) if payload_type else store.snapshot()


_HANDLERS = {
    'ping': _handle_ping,
    'studio_curves': _handle_studio_curves,
    'preset_scan': _handle_preset_scan,
}


def _worker_main() -> int:
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    while True:
        try:
            req = _read_frame(stdin)
        except Exception as exc:
            _write_frame(stdout, {'ok': False, 'error': type(exc).__name__, 'message': str(exc)})
            continue
        if req is None:
            return 0
        task = req.get('task')
        if task == 'shutdown':
            _write_frame(stdout, {'ok': True})
            return 0
        handler = _HANDLERS.get(task)
        if handler is None:
            _write_frame(stdout, {'ok': False, 'error': 'ValueError', 'message': f'Unknown task: {task}'})
            continue
        try:
            data = handler(req.get('payload') or {})
            _write_frame(stdout, {'ok': True, 'data': data})
        except Exception as exc:
            _write_frame(stdout, {'ok': False, 'error': type(exc).__name__, 'message': str(exc)})


# ---------------------------------------------------------------------------
# Parent-side resident worker client
# ---------------------------------------------------------------------------

class ComputeWorkerClient:
    """Thread-safe lazy resident subprocess pool (1 worker, crash-resilient, cancellable)."""

    def __init__(self, *, app_root: Path = APP_ROOT):
        self._app_root = Path(app_root)
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._closed = False

    def _spawn_locked(self) -> subprocess.Popen:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self._kill_locked()
        src_dir = str(self._app_root / 'src')
        root_dir = str(self._app_root)
        env = os.environ.copy()
        env['PYTHONUTF8'] = '1'
        env['VWA_COMPUTE_WORKER'] = '1'
        from vwa import DATA_ROOT
        pycache = DATA_ROOT / 'cache' / 'pycache'
        cmd = [sys.executable, '-u']
        if env.get('PYTHONPYCACHEPREFIX'):
            pass
        elif pycache.is_dir():
            env['PYTHONPYCACHEPREFIX'] = str(pycache)
        else:
            cmd.append('-B')
        bootstrap = (
            f"import sys; sys.path[:0]=[{src_dir!r}, {root_dir!r}]; "
            "from vwa.app.compute_worker import _worker_main; raise SystemExit(_worker_main())"
        )
        cmd.extend(['-c', bootstrap])
        creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            creationflags=creationflags,
        )
        from vwa.app.process_control import assign_process_job
        assign_process_job(proc)
        self._proc = proc
        return self._proc

    def _kill_locked(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.poll() is None:
            try:
                from vwa.app.process_control import terminate_tree
                terminate_tree(proc)
            except (OSError, ValueError, subprocess.SubprocessError):
                try:
                    proc.kill()
                except OSError:
                    pass
        for pipe in (proc.stdin, proc.stdout):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass
        if proc.poll() is None:
            try:
                proc.wait(timeout=0.5)
            except (OSError, subprocess.SubprocessError):
                try:
                    proc.kill()
                except OSError:
                    pass

    @property
    def is_running(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None

    def call(self, task: str, payload: dict | None = None, *,
             stop_event: threading.Event | None = None, timeout: float = 45.0):
        """Execute an allowlisted compute task in the resident child process."""
        if self._closed:
            raise RuntimeError('Compute worker is closed')
        if stop_event is not None and stop_event.is_set():
            raise InterruptedError('Compute cancelled')

        with self._lock:
            if self._closed:
                raise RuntimeError('Compute worker is closed')
            proc = self._spawn_locked()
            result_box: list = []
            error_box: list[BaseException] = []

            def _exchange():
                try:
                    _write_frame(proc.stdin, {'task': task, 'payload': payload or {}})
                    resp = _read_frame(proc.stdout)
                    result_box.append(resp)
                except Exception as exc:
                    error_box.append(exc)

            io_thread = threading.Thread(target=_exchange, name='vwa-compute-rpc', daemon=True)
            io_thread.start()
            deadline = time.monotonic() + max(0.5, float(timeout))
            while io_thread.is_alive():
                io_thread.join(timeout=0.05)
                if self._closed or (stop_event is not None and stop_event.is_set()):
                    self._kill_locked()
                    io_thread.join(timeout=0.3)
                    raise InterruptedError('Compute cancelled')
                if time.monotonic() > deadline:
                    self._kill_locked()
                    io_thread.join(timeout=0.3)
                    raise TimeoutError(f'Compute worker timed out on task {task!r}')

            if error_box:
                self._kill_locked()
                raise RuntimeError(f'Compute worker transport error: {error_box[0]}') from error_box[0]
            resp = result_box[0] if result_box else None
            if resp is None:
                self._kill_locked()
                raise RuntimeError('Compute worker exited unexpectedly')
            if not resp.get('ok'):
                err_name = resp.get('error', 'RuntimeError')
                msg = resp.get('message', 'Compute worker failure')
                if err_name == 'ValueError':
                    raise ValueError(msg)
                if err_name == 'FileNotFoundError':
                    raise FileNotFoundError(msg)
                if err_name == 'InterruptedError':
                    raise InterruptedError(msg)
                raise RuntimeError(f'{err_name}: {msg}')
            return resp.get('data')

    def close(self) -> None:
        self._closed = True
        proc = self._proc
        if self._lock.acquire(blocking=False):
            try:
                proc = self._proc
                if proc is not None and proc.poll() is None:
                    try:
                        _write_frame(proc.stdin, {'task': 'shutdown'})
                        proc.wait(timeout=0.5)
                    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                        logging.getLogger(__name__).debug('compute worker graceful shutdown skipped', exc_info=True)
                self._kill_locked()
            finally:
                self._lock.release()
            return
        # Another thread holds _lock (likely blocked inside call()); kill the child
        # process tree without waiting on _lock so call() unblocks immediately.
        if proc is not None and proc.poll() is None:
            try:
                from vwa.app.process_control import terminate_tree
                terminate_tree(proc)
            except (OSError, ValueError, subprocess.SubprocessError):
                try:
                    proc.kill()
                except OSError:
                    pass
        with self._lock:
            self._kill_locked()


_GLOBAL_LOCK = threading.Lock()
_GLOBAL_WORKER: ComputeWorkerClient | None = None


def compute_worker_enabled() -> bool:
    return (
        os.environ.get('VWA_DISABLE_COMPUTE_WORKER') != '1'
        and os.environ.get('VWA_COMPUTE_WORKER') != '1'
        and bool(sys.executable)
    )


def get_compute_worker() -> ComputeWorkerClient:
    global _GLOBAL_WORKER
    with _GLOBAL_LOCK:
        if _GLOBAL_WORKER is None or _GLOBAL_WORKER._closed:
            _GLOBAL_WORKER = ComputeWorkerClient()
        return _GLOBAL_WORKER


def shutdown_compute_worker() -> None:
    global _GLOBAL_WORKER
    with _GLOBAL_LOCK:
        worker, _GLOBAL_WORKER = _GLOBAL_WORKER, None
    if worker is not None:
        worker.close()


atexit.register(shutdown_compute_worker)


if __name__ == '__main__':
    raise SystemExit(_worker_main())
