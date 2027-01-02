"""Cancellable isolated model jobs using unified worker_runner RPC and Windows-resilient temp dirs."""
if __package__ in (None, ""):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from contextlib import contextmanager
import json
import logging
from pathlib import Path
import threading

from vwa.app.compute_slot import inference_slot
from vwa.app.vwa_io import resilient_tempdir, safe_rmtree, sweep_stale_tempdirs
from vwa.app.worker_runner import run_worker_process

_LOG = logging.getLogger(__name__)

__all__ = ('model_batch', 'resilient_tempdir', 'safe_rmtree', 'sweep_stale_tempdirs')


@contextmanager
def model_batch(script, spec, cache, check, progress, labels, failure, *, timeout=3600.0):
    from vwa.mixdown.mixdown_runtime import child_python, worker_environment

    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    with resilient_tempdir(cache, 'model-') as folder:
        request = folder / 'request.json'
        request.write_text(json.dumps(spec, ensure_ascii=False), encoding='utf-8')
        log_path = folder / 'worker.log'
        step = folder / 'progress.txt'
        seen = [-1]
        seen_lock = threading.Lock()
        stop_poll = threading.Event()

        def _report(index, label=None):
            with seen_lock:
                if index != seen[0] and 0 <= index < len(labels):
                    seen[0] = index
                    progress(index, str(label) if label else labels[index])

        def _on_json_event(event):
            if event.get('type') == 'progress':
                try:
                    idx = int(event.get('index', -1))
                except (TypeError, ValueError):
                    return
                _report(idx, event.get('label'))

        def _poll_legacy_progress():
            # Compatibility bridge for existing child scripts still writing progress.txt
            while not stop_poll.wait(0.15):
                try:
                    idx = int(step.read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    continue
                _report(idx)

        def _cancel_probe():
            try:
                check()
                return False
            except Exception as exc:
                _LOG.debug('Model batch cancel probe raised: %s', exc)
                return True

        with inference_slot.acquire(check=check):
            poller = threading.Thread(target=_poll_legacy_progress, name='vwa-chorus-progress', daemon=True)
            poller.start()
            try:
                result = run_worker_process(
                    [str(child_python()), '-B', '-u', str(Path(script).resolve()), str(request)],
                    cwd=folder,
                    env=worker_environment(),
                    cancel=_cancel_probe,
                    timeout=timeout,
                    on_json_event=_on_json_event,
                    cancel_message='已取消修音模型任务。',
                )
            except InterruptedError:
                check()
                raise
            finally:
                stop_poll.set()
                poller.join(timeout=1.0)
            combined = (result.stdout or '') + (('\n' + result.stderr) if result.stderr else '')
            try:
                log_path.write_text(combined, encoding='utf-8', errors='replace')
            except OSError:
                pass
            if result.returncode:
                tail = combined[-4096:].strip().splitlines()
                raise RuntimeError(f'{failure}：{tail[-1][:320]}' if tail else failure)
        check()
        yield folder
