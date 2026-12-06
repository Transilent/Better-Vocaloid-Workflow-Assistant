"""One cancellable inference slot shared by the app and its preparation process."""

from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import Lock, local

from vwa.app.vwa_io import SidecarBusy, exclusive_sidecar
from vwa.app.vwa_paths import DATA_ROOT


class ComputeResourceSlot:
    def __init__(self, lock_path=None):
        self._path = Path(lock_path) if lock_path is not None else None
        self._lock = Lock()
        self._owner = local()

    @contextmanager
    def acquire(self, stop_event=None, *, check=lambda: None, on_wait=None):
        def cancelled():
            check()
            if stop_event is not None and stop_event.is_set():
                raise InterruptedError('Inference cancelled')

        cancelled()
        if getattr(self._owner, 'active', False):
            yield
            return
        notified = False

        def waiting():
            nonlocal notified
            cancelled()
            if not notified and on_wait is not None:
                notified = True
                on_wait()

        if not self._lock.acquire(blocking=False):
            waiting()
            while not self._lock.acquire(timeout=.05):
                cancelled()
        try:
            with ExitStack() as stack:
                if self._path is not None:
                    self._path.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        stack.enter_context(exclusive_sidecar(self._path))
                    except SidecarBusy:
                        waiting()
                        stack.enter_context(exclusive_sidecar(self._path, blocking=True, timeout=None, cancel=cancelled))
                cancelled()
                self._owner.active = True
                try:
                    yield
                finally:
                    self._owner.active = False
        finally:
            self._lock.release()


inference_slot = ComputeResourceSlot(DATA_ROOT / 'cache' / 'inference.lock')
