"""A cancellable worker lane that delivers only the latest progress to Qt."""

from concurrent.futures import Future, TimeoutError, wait
from dataclasses import dataclass
import logging
from pathlib import Path
import queue
from threading import Event, Lock, Thread, current_thread
from time import monotonic
from uuid import uuid4

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot
from vwa.app.operation_diagnostics import bind, clock_text, describe, failure_fields, meter, phase, unbind
from vwa.app.i18n import tr

SHUTDOWN_TIMEOUT = 2.5
_LOG = logging.getLogger(__name__)
_SCIPY_LOCK = Lock()
_scipy_checked = False


def ensure_scipy_loaded():
    """Load SciPy's native dependencies safely before a DSP worker reaches them."""
    global _scipy_checked
    if _scipy_checked:
        return
    with _SCIPY_LOCK:
        if _scipy_checked:
            return
        try:
            import scipy.signal  # noqa: F401
        except ImportError:
            _LOG.debug('SciPy is unavailable', exc_info=True)
        _scipy_checked = True


class _DaemonSerialExecutor:
    """Lightweight serial executor backed by a single daemon thread.

    Avoids concurrent.futures.ThreadPoolExecutor's atexit _python_exit join so
    stalled C calls or sockets cannot hold pythonw.exe open past shutdown.
    """

    def __init__(self, *, thread_name_prefix: str = 'vwa-worker'):
        self._queue: queue.SimpleQueue = queue.SimpleQueue()
        self._lock = Lock()
        self._shutdown = False
        self._thread_name = thread_name_prefix
        self._thread: Thread | None = None

    def _ensure_thread_locked(self) -> None:
        if self._thread is None:
            self._thread = Thread(target=self._run, name=self._thread_name, daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            future, fn, args, kwargs = item
            if not future.set_running_or_notify_cancel():
                continue
            try:
                result = fn(*args, **kwargs)
            except Exception as exc:
                future.set_exception(exc)
            else:
                future.set_result(result)

    def submit(self, fn, /, *args, **kwargs) -> Future:
        with self._lock:
            if self._shutdown:
                raise RuntimeError('cannot schedule new futures after shutdown')
            future: Future = Future()
            self._ensure_thread_locked()
            self._queue.put((future, fn, args, kwargs))
            return future

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        with self._lock:
            already = self._shutdown
            self._shutdown = True
            thread = self._thread
        if cancel_futures:
            while True:
                try:
                    item = self._queue.get_nowait()
                except queue.Empty:
                    break
                if item is not None:
                    item[0].cancel()
        if not already and thread is not None:
            self._queue.put(None)
        if wait and thread is not None and thread is not current_thread():
            thread.join()

    def is_alive(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive())


def wait_for_lanes(lanes, timeout=SHUTDOWN_TIMEOUT):
    lanes = tuple(lanes)
    futures = [future for lane in lanes if (future := lane.closing_future) is not None and not future.done()]
    if futures:
        wait(futures, timeout=max(0, timeout))
    for lane in lanes:
        lane.wait_closed(0)


def prepared_import_identity(plan):
    """Snapshot the reviewed file identities without reading or writing project data."""
    project, files = plan
    if not files:
        return None
    try:
        stamps = tuple((info.st_size, info.st_mtime_ns, info.st_dev, info.st_ino)
                       for info in (Path(path).stat() for path, _, _ in files))
    except OSError:
        return None
    return project, files, stamps


class DeferredPreferenceWrites:
    """Coalesce preference edits and serialize writes outside the event loop."""

    def __init__(self, parent, save, report_error, *, delay_ms=250):
        self._save = save
        self._report_error = report_error
        self._executor = _DaemonSerialExecutor(thread_name_prefix='vwa-preferences')
        self._timer = QTimer(parent)
        self._timer.setSingleShot(True)
        self._timer.setInterval(delay_ms)
        self._timer.timeout.connect(self._write)
        self._pending = {}
        self._in_flight = None
        self._closing = None
        self._closing_tracked = None
        self._closed = False

    def schedule(self, changes):
        if self._closed:
            return
        self._pending.update(changes)
        self._timer.start()

    def _collect(self, timeout=None):
        if self._in_flight is not None:
            future, changes = self._in_flight
            if timeout is not None and not future.done():
                wait((future,), timeout=max(0, timeout))
                if not future.done():
                    return False
            self._in_flight = None
            try:
                future.result()
            except (OSError, ValueError, TypeError) as error:
                self._pending = {**changes, **self._pending}
                self._report_error(error)
                return False
        return True

    def _submit(self):
        if self._pending:
            changes, self._pending = self._pending, {}
            self._in_flight = self._executor.submit(self._save, changes), changes

    def _write(self):
        if self._in_flight is not None and not self._in_flight[0].done():
            self._timer.start()
            return
        if self._collect():
            self._submit()
            if self._in_flight is not None:
                self._timer.start()

    def flush(self, timeout=None):
        self._timer.stop()
        deadline = monotonic() + timeout if timeout is not None else None
        if not self._collect(timeout) and self._in_flight is not None:
            self._timer.start()
            return False
        self._submit()
        ok = self._collect(deadline - monotonic() if deadline is not None else None)
        if self._in_flight is not None:
            self._timer.start()
        return ok

    def begin_close(self):
        if self._closed:
            return
        self._closed = True
        self._timer.stop()
        previous, self._in_flight = self._in_flight, None
        pending, self._pending = self._pending, {}

        def finish():
            changes = pending
            if previous is not None:
                future, attempted = previous
                try:
                    future.result()
                except (OSError, ValueError, TypeError):
                    changes = {**attempted, **pending}
            if changes:
                self._save(changes)

        if previous is not None or pending:
            self._closing = self._executor.submit(finish)
            self._closing_tracked = self._closing
        self._executor.shutdown(wait=False)

    @property
    def has_straggler(self) -> bool:
        return self._closing_tracked is not None and not self._closing_tracked.done()

    def wait_closed(self, timeout=SHUTDOWN_TIMEOUT):
        if self._closing is not None:
            try:
                self._closing.result(timeout=max(0, timeout))
            except TimeoutError:
                _LOG.warning('Preference writes are still in progress during shutdown')
            except (OSError, ValueError, TypeError):
                _LOG.warning('Could not persist preferences during shutdown', exc_info=True)
            finally:
                self._closing = None

    def close(self, timeout=SHUTDOWN_TIMEOUT):
        self.begin_close()
        self.wait_closed(timeout)


@dataclass
class _Job:
    kind: str
    stop: Event
    pause: Event
    finish: object
    progress: object
    future: object = None
    latest: object = None
    progress_pending: bool = False
    operation: dict = None
    started: float = 0.
    stage_started: float = 0.
    last_progress: float = 0.
    last_event: float = 0.
    last_signal: float = 0.
    detail: str = ''
    signature: tuple = ()
    stage: str = ''
    measure: dict = None
    public: dict = None
    outcome: object = None
    supports_pause: bool = False


def _activity(value, kind):
    if isinstance(value, str):
        return value, '', {}
    if not isinstance(value, dict):
        return '', '', {}
    stage = phase(value.get('phase') or value.get('current') or value.get('stage'))
    text = value.get('message') or value.get('detail') or ''
    if type(value.get('media_seconds')) is int and 0 <= value['media_seconds'] <= 10**7:
        text = tr('{0} · 已处理到 {1}', tr(text), clock_text(value['media_seconds']))
    unit = value.get('unit')
    if unit not in ('bytes', 'items', 'media', 'fraction'):
        unit = 'items'
    if kind == 'preparation':
        progress = value.get('stage_progress') or {}
        ratio = meter(progress.get('done'), progress.get('total'), progress.get('unit', 'items'))
    elif 'fraction' in value and value.get('phase') in ('mix', 'render'):
        ratio = meter(value.get('fraction'), 1, 'fraction')
    else:
        ratio = meter(value.get('done'), value.get('total'), unit)
    if type(value.get('media_seconds')) is int and 0 <= value['media_seconds'] <= 10**7:
        ratio['media_seconds'] = value['media_seconds']
    return str(text)[:420], stage, ratio


class WorkerLane(QObject):
    changed = Signal()
    activityChanged = Signal()
    _wake = Signal(object, bool)

    def __init__(self, parent, name, *, journal=None, namespace='', poll_ms=120, needs_scipy=False):
        super().__init__(parent)
        self._executor = _DaemonSerialExecutor(thread_name_prefix=name)
        self._lock = Lock()
        self._job = None
        self._closing_tracked = None
        self._closed = False
        self._needs_scipy = needs_scipy
        self.completing_failure = False
        self._journal = journal
        self._namespace = namespace
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(max(100, min(150, poll_ms)))
        self._timer.timeout.connect(self._tick)
        self._wake.connect(self._on_wake, Qt.ConnectionType.QueuedConnection)

    @property
    def kind(self):
        return self._job.kind if self._job is not None else ''

    @property
    def is_closed(self):
        return self._closed

    @property
    def activity(self):
        job = self._job
        if job is None:
            return {}
        now = monotonic()
        return {**job.operation, **job.public, **job.measure, 'detail': job.detail, 'phase': job.stage,
                'elapsed': int(now - job.started), 'stageElapsed': int(now - job.stage_started),
                'quiet': int(now - job.last_progress),
                'cancelling': job.stop.is_set(), 'pausing': job.pause.is_set() and not job.stop.is_set(),
                'canPause': bool(job.supports_pause),
                'label': describe(job.operation['kind'])[0]}

    def start(self, kind, work, finish, progress=None, *, label='', route='', facts=None, outcome=None, supports_pause=False):
        if self._closed or self._job is not None:
            return False
        # Load SciPy on the main thread strictly on-demand when a DSP lane first
        # starts: importing scipy.linalg._fblas on a background thread on Windows
        # can deadlock the OS DLL loader lock against Qt/OpenBLAS threads.
        # Reading a tuning score and its draft is independent of audio DSP.
        if (self._needs_scipy and kind != 'tuning-loading') or kind == 'preparation':
            ensure_scipy_loaded()
        observed_kind = self._namespace + kind
        stamp = monotonic()
        operation = {'id': uuid4().hex[:12], 'kind': observed_kind,
                     'route': route or describe(observed_kind)[1]}
        job = _Job(kind, Event(), Event(), finish, progress, operation=operation, started=stamp,
                   stage_started=stamp, last_progress=stamp, last_event=stamp, detail=label, measure={}, public=dict(facts or {}),
                   outcome=outcome, supports_pause=bool(supports_pause))
        if self._journal is not None:
            self._journal.event('started', operation=operation, **job.public)

        def send(value):
            with self._lock:
                if self._closed:
                    return
                job.latest = value
                if job.progress_pending:
                    return
                job.progress_pending = True
                self._wake.emit(job, False)

        def completed(_future):
            with self._lock:
                if not self._closed:
                    self._wake.emit(job, True)

        def run():
            token = bind(self._journal, operation)
            try:
                if job.supports_pause:
                    return work(job.stop, send, job.pause)
                return work(job.stop, send)
            finally:
                unbind(token)

        job.future = self._executor.submit(run)
        self._job = job
        job.future.add_done_callback(completed)
        self.changed.emit()
        self.activityChanged.emit()
        return True

    def pause(self):
        job = self._job
        if job is not None and job.supports_pause and not job.stop.is_set() and not job.pause.is_set():
            job.pause.set()
            if self._journal is not None:
                self._journal.event('pause_requested', operation=job.operation, elapsed=self.activity['elapsed'],
                                    phase=job.stage, **job.measure)
            self.activityChanged.emit()

    def cancel(self):
        job = self._job
        if job is not None and not job.stop.is_set():
            job.stop.set()
            if self._journal is not None:
                self._journal.event('cancel_requested', operation=job.operation, elapsed=self.activity['elapsed'],
                                    phase=job.stage, **job.measure)
            self.activityChanged.emit()

    def _observe(self, job, value):
        detail, stage, measure = _activity(value, job.kind)
        if not detail and not stage and not measure:
            return
        if detail:
            job.detail = detail
        if stage:
            job.stage = stage
        changed = (detail, job.stage, measure)
        if changed != job.signature:
            now = monotonic()
            phase_changed = (job.stage, measure.get('unit'), measure.get('total')) != (
                job.signature[1] if job.signature else '', job.measure.get('unit'), job.measure.get('total'))
            if phase_changed:
                job.stage_started = now
            job.last_progress, job.signature, job.measure = now, changed, measure
            if phase_changed or now - job.last_signal >= .25:
                job.last_signal = now
                self.activityChanged.emit()
            if self._journal is not None and (phase_changed or now - job.last_event >= 15):
                job.last_event = now
                self._journal.event('progress', operation=job.operation, phase=job.stage,
                                    elapsed=int(now - job.started), **job.measure)

    def _record_end(self, job, state, error=None, *, raw='', code=''):
        if self._journal is None:
            return
        evidence = failure_fields(error, raw=raw, code=code) if state == 'failed' else {}
        if state == 'cancelled':
            evidence = {'code': 'cancelled'}
        self._journal.event('finished', operation=job.operation, state=state, phase=job.stage, **job.public,
                            elapsed=int(monotonic() - job.started),
                            since_progress=int(monotonic() - job.last_progress), **job.measure, **evidence)

    @Slot(object, bool)
    def _on_wake(self, job, finished):
        if self._closed or job is not self._job:
            return
        if finished or job.future.done():
            self._tick()
        elif not self._timer.isActive():
            self._timer.start()

    def _tick(self):
        job = self._job
        if self._closed or job is None:
            return
        finished = job.future.done()
        with self._lock:
            latest, job.latest = job.latest, None
            job.progress_pending = False
        if latest is not None:
            self._observe(job, latest)
            if job.progress is not None:
                try:
                    job.progress(latest)
                except Exception as error:
                    if self._journal is not None:
                        self._journal.event('failure', operation=job.operation, phase=job.stage,
                                            state='failed', **failure_fields(error, code='callback'))
        if not finished:
            return
        self._job = None
        self._timer.stop()
        value, error = None, None
        try:
            value = job.future.result()
        except Exception as exc:
            error = exc
        try:
            self.completing_failure = error is not None
            job.finish(value, error)
            if isinstance(error, InterruptedError):
                from vwa.app.vwa_io import PausedError
                self._record_end(job, 'paused' if isinstance(error, PausedError) else 'cancelled')
            elif error is not None:
                self._record_end(job, 'failed', error)
            elif job.outcome is not None:
                state, raw = job.outcome(value)
                self._record_end(job, state, raw=raw if isinstance(raw, str) else '',
                                 error=raw if isinstance(raw, BaseException) else None)
            else:
                self._record_end(job, 'succeeded')
        except Exception as callback_error:
            self._record_end(job, 'failed', callback_error, code='callback')
        finally:
            self.completing_failure = False
            self.changed.emit()
            self.activityChanged.emit()

    def begin_close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._timer.stop()
        if self._job is not None:
            self._job.stop.set()
            self._closing_tracked = self._job.future
        self._executor.shutdown(wait=False, cancel_futures=True)

    @property
    def closing_future(self):
        return self._job.future if self._closed and self._job is not None else None

    @property
    def has_straggler(self) -> bool:
        return self._closing_tracked is not None and not self._closing_tracked.done()

    def wait_closed(self, timeout=SHUTDOWN_TIMEOUT):
        job = self._job if self._closed else None
        if job is not None:
            if not job.future.done() and timeout > 0:
                wait((job.future,), timeout=timeout)
            self._record_end(job, 'interrupted')
            self._job = None

    def close(self, timeout=SHUTDOWN_TIMEOUT):
        if not self._closed:
            self.begin_close()
            self.wait_closed(timeout)
