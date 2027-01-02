"""Bounded HTTP ranges written directly into one resumable, verified file."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
from http.client import IncompleteRead
import math
import json
from pathlib import Path
import shutil
import threading
import time
import urllib.request

from vwa.app.common import atomic_json, direct_urlopen, file_hash
from vwa.app.http_transfer import (
    ensure_not_reparse,
    read_available,
    resolve_transfer_opener,
    validate_download_item,
)
from vwa.preparation.download_sources import normalize_component_source, ranked_download_urls, source_name
from vwa.app.operation_diagnostics import DownloadTrace
from vwa.app import mirror_probe


class RangeUnsupported(OSError):
    pass


class TransferInterrupted(OSError):
    """Retain the complete multirange cache after a transient route failure."""


class ChecksumMismatch(ValueError):
    pass


DEFAULT_MIN_RATE = 300 * 1024
DEFAULT_GRACE = 10.0
DEFAULT_WINDOW = 8.0


class SlowRouteError(OSError):
    def __init__(self, throughput_bps):
        super().__init__('Download route below the minimum sustained speed')
        self.throughput_bps = throughput_bps


class TransferWatchdog:
    """Sample newly transferred bytes across all active requests for one route."""

    def __init__(self, minimum=DEFAULT_MIN_RATE, grace=DEFAULT_GRACE, window=DEFAULT_WINDOW):
        if not all(math.isfinite(n) for n in (minimum, grace, window)) or min(minimum, grace) < 0 or window <= 0:
            raise ValueError('Invalid download speed policy')
        self.minimum, self.grace, self.window = minimum, grace, window
        self.edge = time.monotonic() + grace
        self.received = 0
        self.failure = None
        self.lock = threading.Lock()

    def sample(self, added=0):
        if not self.minimum:
            return
        with self.lock:
            if self.failure is not None:
                raise SlowRouteError(self.failure)
            now = time.monotonic()
            if now < self.edge:
                return
            self.received += added
            elapsed = now - self.edge
            if elapsed >= self.window:
                rate = self.received / elapsed
                if rate < self.minimum:
                    self.failure = rate
                    raise SlowRouteError(rate)
                self.edge, self.received = now, 0

    def timeout(self, normal):
        # Bound a stalled socket as well as a continuous trickle of bytes.
        remaining = self.edge + self.window - time.monotonic()
        return min(normal, max(.1, remaining)) if self.minimum else normal


def sequential_partial(item, folder):
    """Reuse the contiguous prefix when a server cannot honor parallel ranges."""
    folder = Path(folder).resolve()
    stage = folder / (item['name'] + '.segments')
    if not (stage / 'data.part').is_file(): return
    from vwa.app.vwa_io import checked_tree
    checked_tree(stage, folder)
    saved = json.loads((stage / 'segments.json').read_text(encoding='utf-8'))
    if saved.get('bytes') != item['bytes'] or saved.get('sha256') != item['sha256']:
        raise ValueError('分段缓存清单不一致。')
    prefix = 0
    for size in saved['lengths']:
        prefix += size
        if size < saved['segment_bytes']: break
    data = stage / 'data.part'
    with data.open('r+b') as stream: stream.truncate(prefix)
    partial = folder / (item['name'] + '.partial')
    ensure_not_reparse(partial, '下载缓存不能是链接。')
    if partial.exists():
        if not partial.is_file():
            raise ValueError('下载缓存不是普通文件。')
        partial_size = partial.stat().st_size
        if prefix > partial_size:
            data.replace(partial)
        shutil.rmtree(stage, ignore_errors=True)
        return
    data.replace(partial)
    shutil.rmtree(stage, ignore_errors=True)


def download(item, folder, progress, check=None, source='auto', workers=4,
             opener=None, segment_bytes=32 * 1024**2, *, routes=None,
             min_rate_bytes_per_sec=DEFAULT_MIN_RATE, slow_grace_seconds=DEFAULT_GRACE,
             slow_window_seconds=DEFAULT_WINDOW, health_root=None):
    """Every segment must match its range; unverified bytes never become a target."""
    if not 1 <= workers <= 8 or segment_bytes < 1024:
        raise ValueError('下载连接数应为 1–8。')
    folder = Path(folder).resolve()
    name, total = validate_download_item(item, require_sha256=True)
    source = normalize_component_source(source)
    if routes is None:
        routes = ranked_download_urls(item, source, root=health_root)
    opener = resolve_transfer_opener(opener, direct_urlopen, item['url'])
    health_kwargs = {} if health_root is None else {'root': health_root}
    if source in ('auto', 'mirror'):
        routes = mirror_probe.demoted_last(routes, **health_kwargs)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    ensure_not_reparse(target, '下载目标不能是链接。')
    if target.is_file() and target.stat().st_size == total and file_hash(target) == item['sha256']:
        return target
    stage = folder / (name + '.segments')
    ensure_not_reparse(stage, '下载缓存不能是链接目录。')
    metadata = {'bytes': total, 'sha256': item['sha256'], 'segment_bytes': segment_bytes}
    count = (total + segment_bytes - 1) // segment_bytes

    def _quarantine_corrupt_stage():
        ensure_not_reparse(stage, '下载缓存不能是链接目录。')
        if not stage.exists():
            return
        for child in list(stage.iterdir()):
            ensure_not_reparse(child, '下载缓存不能包含链接。')
        quarantine = folder / f'{name}.segments.corrupt-{int(time.time() * 1000)}'
        try:
            stage.replace(quarantine)
        except OSError:
            shutil.rmtree(stage)
        else:
            shutil.rmtree(quarantine, ignore_errors=True)

    healed = False
    while True:
        stage.mkdir(exist_ok=True)
        receipt = stage / 'segments.json'
        old_assembly = stage / 'assembled.partial'
        data = stage / 'data.part'
        legacy = [stage / f'{index:06d}.part' for index in range(count)]
        # Always verify reparse/symlink safety first — security violations must never self-heal.
        ensure_not_reparse(receipt, '下载缓存不能包含链接。')
        ensure_not_reparse(old_assembly, '下载缓存不能包含链接。')
        ensure_not_reparse(data, '下载缓存不能包含链接。')
        for path in legacy:
            ensure_not_reparse(path, '下载缓存不能包含链接。')
        corrupt_reason = ''
        saved = {}
        if receipt.exists():
            try:
                loaded = json.loads(receipt.read_text(encoding='utf-8'))
                if not isinstance(loaded, dict):
                    corrupt_reason = '下载缓存清单格式无效。'
                else:
                    saved = loaded
            except (OSError, ValueError):
                corrupt_reason = '下载缓存清单已损坏。'
        if not corrupt_reason and saved and any(saved.get(key) != value for key, value in metadata.items()):
            corrupt_reason = '下载缓存与当前清单不一致。'
        if not corrupt_reason and old_assembly.exists() and not saved:
            corrupt_reason = '旧下载缓存缺少清单。'
        lengths = saved.get('lengths', [0] * count) if (not corrupt_reason and data.exists()) else [0] * count
        if not corrupt_reason and (
            not isinstance(lengths, list) or len(lengths) != count or
            any(type(n) is not int or not 0 <= n <= min(segment_bytes, total - i * segment_bytes)
                for i, n in enumerate(lengths))
        ):
            corrupt_reason = '下载续传记录无效。'
        if not corrupt_reason and data.exists() and data.stat().st_size != total:
            corrupt_reason = '下载缓存大小异常。'
        if corrupt_reason:
            if healed:
                raise ValueError(corrupt_reason + '请清理该文件的下载缓存。')
            _quarantine_corrupt_stage()
            healed = True
            continue
        if old_assembly.exists():
            old_assembly.unlink()  # Legacy assembly duplicates the retained pieces.
        break
    if not data.exists():
        with data.open('wb') as stream:
            stream.truncate(total)
    # Migrate older per-segment caches without throwing away downloaded bytes.
    with data.open('r+b', buffering=0) as output:
        for index, path in enumerate(legacy):
            if not path.is_file(): continue
            size = path.stat().st_size
            if size <= min(segment_bytes, total-index*segment_bytes):
                output.seek(index * segment_bytes)
                with path.open('rb') as reader:
                    while block := reader.read(1024**2): output.write(block)
                lengths[index] = size
            path.unlink()
    def save():
        atomic_json(receipt, {**metadata, 'version': 2, 'lengths': lengths})
    save()
    last_error = None
    retryable_range_failure = False
    pending_routes = deque(routes)
    retried_without_cache = set()
    while pending_routes:
        route = pending_routes.popleft()
        trace = DownloadTrace(opener, route, item, 'parallel')
        abort = threading.Event()
        supports_range = False
        # Only abort a slow route when another backup candidate remains.
        effective_min_rate = min_rate_bytes_per_sec if pending_routes else 0
        watchdog = TransferWatchdog(effective_min_rate, slow_grace_seconds, slow_window_seconds)
        def cancelled():
            if check and check():
                raise InterruptedError('已取消下载，分段缓存已保留。')
            if abort.is_set():
                raise RangeUnsupported('分段下载已停止。')
        try:
            cancelled()
            probe = urllib.request.Request(route, headers={'User-Agent':'VWA-Downloader', 'Range':'bytes=0-0', 'Accept-Encoding':'identity'})
            with trace.open(probe, timeout=watchdog.timeout(24)) as response:
                if response.status != 206 or response.headers.get('Content-Range') != f'bytes 0-0/{total}' or len(response.read(2)) != 1:
                    raise RangeUnsupported('服务器不支持分段下载，将使用单连接。')
                supports_range = True
                validator = response.headers.get('ETag') or response.headers.get('Last-Modified')
                if validator and validator.startswith('W/'):
                    validator = None
            initial = sum(lengths)
            lock = threading.Lock()
            active_responses = set()
            started, notified, persisted = time.monotonic(), [0.0], [0.0]
            def close_active_responses():
                with lock:
                    handles = list(active_responses)
                for resp in handles:
                    try:
                        raw = getattr(resp, 'fp', None)
                        sock = getattr(raw, 'raw', None)
                        sock = getattr(sock, '_sock', None) if sock is not None else None
                        if sock is not None:
                            sock.close()
                    except OSError:
                        pass
                    try:
                        resp.close()
                    except OSError:
                        pass
            def notify(force=False):
                now = time.monotonic()
                if force or now - notified[0] >= .15:
                    done = sum(lengths)
                    rate = max(0, done - initial) / max(.01, now - started) / 1024**2
                    progress(done, total, f'下载 · {source_name(route)} · {workers} 连接 · {rate:.1f} MB/s')
                    notified[0] = now
                if force or now - persisted[0] >= 1:
                    save()
                    persisted[0] = now
            def fetch(index):
                start, end = index*segment_bytes, min(total, (index+1)*segment_bytes)-1
                offset = start + lengths[index]
                if offset > end:
                    return
                for attempt in range(3):
                    cancelled()
                    offset = start + lengths[index]
                    headers = {'User-Agent':'VWA-Downloader','Accept-Encoding':'identity', 'Range':f'bytes={offset}-{end}'}
                    if validator:
                        headers['If-Range'] = validator
                    try:
                        with trace.open(urllib.request.Request(route, headers=headers), timeout=watchdog.timeout(24)) as response:
                            with lock:
                                active_responses.add(response)
                            try:
                                if response.status != 206 or response.headers.get('Content-Range') != f'bytes {offset}-{end}/{total}':
                                    raise RangeUnsupported('服务器返回的分段范围不正确。')
                                with data.open('r+b', buffering=0) as output:
                                    output.seek(offset)
                                    while block := read_available(response, 256*1024):
                                        cancelled()
                                        if lengths[index] + len(block) > end-start+1:
                                            raise RangeUnsupported('下载分段超出范围。')
                                        output.write(block)
                                        with lock:
                                            cancelled()
                                            lengths[index] += len(block)
                                            notify()
                                        watchdog.sample(len(block))
                            finally:
                                with lock:
                                    active_responses.discard(response)
                        if lengths[index] != end-start+1:
                            raise OSError('下载分段未完成。')
                        return
                    except (InterruptedError, RangeUnsupported, SlowRouteError):
                        raise
                    except (OSError, IncompleteRead):
                        watchdog.sample()
                        if attempt >= (1 if len(routes) > 1 else 2):
                            raise
            notify(True)
            try:
                pool = ThreadPoolExecutor(max_workers=workers)
                futures = [pool.submit(fetch, index) for index in range(count)]
                try:
                    for future in as_completed(futures):
                        future.result()
                except BaseException:
                    abort.set()
                    close_active_responses()
                    for future in futures:
                        future.cancel()
                    raise
                finally:
                    pool.shutdown(wait=True, cancel_futures=True)
            finally:
                save()
            cancelled()
            elapsed = max(.01, time.monotonic() - started)
            progress(total, total, '正在校验下载文件')
            digest = hashlib.sha256()
            with data.open('rb') as reader:
                while block := reader.read(1024**2):
                    cancelled()
                    digest.update(block)
            if data.stat().st_size != total or digest.hexdigest() != item['sha256']:
                lengths[:] = [0] * count
                save()
                if initial and not pending_routes and route not in retried_without_cache:
                    retried_without_cache.add(route)
                    pending_routes.append(route)
                raise ChecksumMismatch('分段下载 SHA-256 校验失败，正在尝试其他下载源。')
            from vwa.app.vwa_io import checked_tree
            checked_tree(stage, folder)
            for _attempt in range(5):
                try:
                    data.replace(target)
                    break
                except PermissionError:
                    if _attempt == 4:
                        raise
                    time.sleep(0.05 * (_attempt + 1))
            shutil.rmtree(stage, ignore_errors=True)
            progress(total, total, '下载完成，SHA-256 校验通过')
            if total > initial:
                mirror_probe.record_host_result(route, ok=True, throughput_bps=(total - initial) / elapsed,
                                                **health_kwargs)
            trace.record('succeeded', total)
            return target
        except InterruptedError:
            trace.record('cancelled', sum(lengths))
            raise
        except (OSError, IncompleteRead, ChecksumMismatch) as exc:
            if isinstance(getattr(exc, 'reason', exc), TimeoutError):
                try:
                    watchdog.sample()
                except SlowRouteError as slow:
                    exc = slow
            if isinstance(exc, SlowRouteError):
                mirror_probe.demote_host(route, throughput_bps=exc.throughput_bps, **health_kwargs)
                progress(sum(lengths), total, '当前下载源速度过低，保留进度并切换下载源')
            trace.record('failed', sum(lengths), exc)
            last_error = exc
            if supports_range and isinstance(exc, (OSError, IncompleteRead)) and not isinstance(exc, RangeUnsupported):
                retryable_range_failure = True
    if retryable_range_failure and any(lengths) and not isinstance(last_error, ChecksumMismatch):
        raise TransferInterrupted('下载线路已中断；分段缓存已保留，重试将继续下载。') from last_error
    if isinstance(last_error, ChecksumMismatch):
        raise ChecksumMismatch('所有下载源均未提供符合 SHA-256 的文件，请稍后重试。') from last_error
    raise RangeUnsupported('无法使用分段下载，将尝试单连接续传。') from last_error
