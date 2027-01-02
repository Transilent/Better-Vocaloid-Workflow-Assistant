"""Pinned, resumable optional-component installer; the base runtime is untouched."""
if __package__ in (None, ""):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse
from contextlib import contextmanager
from http.client import IncompleteRead
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import sys
import time
import urllib.error
from urllib.parse import urlsplit
import urllib.request
import zipfile

from vwa.app.common import COMPONENTS_ROOT, DATA_ROOT, ROOT, atomic_json, file_hash, load_config, direct_urlopen, native_path
from vwa.app.common import exclusive_sidecar, SidecarBusy
from vwa.app import component_health
from vwa.preparation.download_sources import ranked_download_urls, normalize_component_source, pinned_component_item, source_name
from vwa.app.operation_diagnostics import DownloadTrace, download_file, operation_event

COMPONENT = COMPONENTS_ROOT / 'dependencies/optional/bs-roformer'
MANIFEST = ROOT / 'components/roformer.json'
RUNTIMES = ('cuda', 'cpu')
_NOT_READY = 'BS-RoFormer 组件元数据检查未通过；文件可能未安装、缺失或路径无效。请在“模型与组件”页面重新安装或执行完整校验。'
_CUDA_NOT_READY = '尚未安装 BS-RoFormer 的 NVIDIA CUDA 运行库；请在“模型与组件”中安装 CUDA 版，或在准备工作流将 RoFormer 设备切换为 CPU。'


def manifest():
    return json.loads(MANIFEST.read_text(encoding='utf-8'))


def runtime_directory(runtime, root=None):
    if runtime not in RUNTIMES:
        raise ValueError('请选择 CPU 或 NVIDIA GPU 运行库。')
    return Path(COMPONENT if root is None else root) / f'current-{runtime}'


def _legacy_current(root=None):
    return Path(COMPONENT if root is None else root) / 'current'


def current(root=None, runtime=None):
    root = Path(COMPONENT if root is None else root)
    if runtime is not None:
        dedicated = runtime_directory(runtime, root)
        if dedicated.exists():
            return dedicated
        legacy = _legacy_current(root)
        try:
            if legacy.exists() and _status_tree(legacy)['runtime'] == runtime:
                return legacy
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return dedicated
    legacy = _legacy_current(root)
    if _directory_ready(legacy):
        return legacy
    for rt in RUNTIMES:
        candidate = runtime_directory(rt, root)
        if _directory_ready(candidate):
            return candidate
    if legacy.exists():
        return legacy
    for rt in RUNTIMES:
        candidate = runtime_directory(rt, root)
        if candidate.exists():
            return candidate
    return legacy


def _status_tree(directory):
    report = component_health.metadata_status(Path(directory), MANIFEST)
    if not report['metadata_ready']:
        detail = report['errors'][0]['message'] if report['errors'] else '文件缺失或元数据不一致'
        raise ValueError(detail)
    return {
        'ready': True,
        'runtime': report['runtime'],
        'probe': report['probe'],
        'verification': {
            'level': 'metadata',
            'content_verified': False,
            'sha256_checked': False,
            'state': 'metadata_ready',
        },
    }


def _not_ready_status():
    return {
        'ready': False,
        'runtime': None,
        'verification': {
            'level': 'metadata',
            'content_verified': False,
            'sha256_checked': False,
            'state': 'not_ready',
        },
    }


def _status_for_runtime(runtime, root=None):
    root = Path(COMPONENT if root is None else root)
    for directory in (runtime_directory(runtime, root), _legacy_current(root)):
        try:
            report = _status_tree(directory)
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if report.get('runtime') == runtime:
            return report
    return _not_ready_status()


def status(root=None, runtime=None):
    """Fast metadata status; this intentionally does not hash model/runtime bytes."""
    root = COMPONENT if root is None else root
    if runtime is not None:
        if runtime not in RUNTIMES:
            raise ValueError('请选择 CPU 或 NVIDIA GPU 运行库。')
        return _status_for_runtime(runtime, root)
    per_runtime = {rt: _status_for_runtime(rt, root) for rt in RUNTIMES}
    installed = [rt for rt in RUNTIMES if per_runtime[rt]['ready']]
    runtime_states = {rt: ('ready' if per_runtime[rt]['ready'] else 'missing') for rt in RUNTIMES}
    if installed:
        preferred = installed[0]
        return {**per_runtime[preferred], 'installed_runtimes': installed, 'runtimes': runtime_states}
    return {**_not_ready_status(), 'installed_runtimes': [], 'runtimes': runtime_states}


def _directory_ready(directory):
    """Receipt/path/size check used by installation transactions."""
    try:
        return _status_tree(directory)['ready']
    except (OSError, ValueError, KeyError, TypeError):
        return False


def full_verify(root=None, progress=None, check=None, runtime=None):
    """Explicitly hash manifest weights and receipt-critical files.

    This is cancellable through ``check``, reports byte progress through
    ``progress(done, total, message)``, and never loads the model or uses the
    network. Missing expected SHAs are reported as unverified rather than ready.
    """
    root = COMPONENT if root is None else root
    return component_health.verify_component(current(root, runtime=runtime), MANIFEST,
                                             progress=progress, check=check)


def resolve_runtime_directory(root=None, device='auto'):
    root = COMPONENT if root is None else root
    mode = (device or 'auto').casefold()
    if mode == 'cuda':
        if _status_for_runtime('cuda', root)['ready']:
            return current(root, runtime='cuda')
        if _status_for_runtime('cpu', root)['ready']:
            raise FileNotFoundError(_CUDA_NOT_READY)
        raise FileNotFoundError(_NOT_READY)
    if mode == 'cpu':
        if _status_for_runtime('cpu', root)['ready']:
            return current(root, runtime='cpu')
        if _status_for_runtime('cuda', root)['ready']:
            return current(root, runtime='cuda')
        raise FileNotFoundError(_NOT_READY)
    if _status_for_runtime('cuda', root)['ready']:
        return current(root, runtime='cuda')
    if _status_for_runtime('cpu', root)['ready']:
        return current(root, runtime='cpu')
    raise FileNotFoundError(_NOT_READY)


def require_ready(root=None, runtime=None):
    root = COMPONENT if root is None else root
    if runtime is not None:
        return resolve_runtime_directory(root, runtime)
    if not status(root)['ready']:
        raise FileNotFoundError(_NOT_READY)
    return current(root)


@contextmanager
def _component_lock(root, *, install=False):
    path = component_health.component_lock_path(root)
    if install:
        path.parent.mkdir(parents=True, exist_ok=True)
    elif not path.parent.is_dir():
        raise FileNotFoundError(_NOT_READY)
    try:
        with exclusive_sidecar(path):
            yield path.parent
    except SidecarBusy:
        raise RuntimeError('BS-RoFormer 组件正在安装或使用，请稍后重试。') from None


@contextmanager
def use_ready(root=None, runtime=None):
    """Select and use the current installation under its existing run.lock."""
    root = COMPONENT if root is None else root
    with _component_lock(root) as owned:
        yield require_ready(owned, runtime=runtime)


def cancelled(check):
    if check and check():
        raise InterruptedError('已取消安装；已下载的数据会保留，重试可继续下载。')


def download(item, folder, progress, check=None, opener=None, source='auto', workers=None, *,
             min_rate_bytes_per_sec=None, slow_grace_seconds=None, slow_window_seconds=None, health_root=None):
    """Honor Range only when the server confirms the exact offset and total."""
    from vwa.app import mirror_probe
    from vwa.app.http_transfer import ensure_not_reparse, resolve_transfer_opener, validate_download_item

    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    name, _total = validate_download_item(item, require_sha256=False)
    target = folder / name
    partial = folder / (name + '.partial')
    source = normalize_component_source(source)
    item = pinned_component_item(item)
    routes = ranked_download_urls(item, source, root=health_root)
    opener = resolve_transfer_opener(opener, direct_urlopen, item['url'])
    health_kwargs = {} if health_root is None else {'root': health_root}
    if source in ('auto', 'mirror'):
        routes = mirror_probe.demoted_last(routes, **health_kwargs)
    cancelled(check)
    if target.is_file() and target.stat().st_size == item['bytes'] and file_hash(target) == item['sha256']:
        progress(item['bytes'], item['bytes'], '已校验下载文件')
        return target
    if workers is None:
        from vwa.app.common import load_config
        workers = int(load_config(False).get('download_workers', 4))
    if not 1 <= workers <= 8:
        raise ValueError('下载连接数应为 1–8。')
    from vwa.app.parallel_download import (
        ChecksumMismatch, DEFAULT_GRACE, DEFAULT_MIN_RATE, DEFAULT_WINDOW,
        RangeUnsupported, SlowRouteError, TransferWatchdog, read_available, sequential_partial,
    )
    min_rate = DEFAULT_MIN_RATE if min_rate_bytes_per_sec is None else min_rate_bytes_per_sec
    grace = DEFAULT_GRACE if slow_grace_seconds is None else slow_grace_seconds
    window = DEFAULT_WINDOW if slow_window_seconds is None else slow_window_seconds
    if workers > 1 and item['bytes'] >= 8 * 1024**2 and not partial.exists():
        from vwa.app.parallel_download import download as parallel
        try:
            return parallel(
                item, folder, progress, check, workers=workers, opener=opener, routes=routes, source=source,
                min_rate_bytes_per_sec=min_rate, slow_grace_seconds=grace, slow_window_seconds=window,
                health_root=health_root,
            )
        except (RangeUnsupported, ChecksumMismatch):
            progress(0, item['bytes'], '分段下载未完成，切换为单连接续传')
            sequential_partial(item, folder)
            operation_event('download_fallback', phase='download', file=download_file(item), mode='single',
                            cached_bytes=partial.stat().st_size if partial.is_file() else 0)
    elif workers == 1 and not partial.exists():
        sequential_partial(item, folder)
    if source in ('auto', 'mirror'):
        routes = mirror_probe.demoted_last(routes, **health_kwargs)
    attempts = max(3, len(routes))
    failures = {}
    restart = folder / (name + '.restart.partial')
    for attempt in range(attempts):
        cancelled(check)
        offset = partial.stat().st_size if partial.exists() else 0
        if offset == item['bytes']:
            if file_hash(partial) == item['sha256']:
                partial.replace(target)
                return target
            partial.unlink()
            offset = 0
        elif offset > item['bytes']:
            partial.unlink()
            offset = 0
        headers = {'User-Agent': 'pip/25.0 (Vocaloid-Workflow-Assistant)', 'Accept-Encoding': 'identity'}
        if offset:
            headers['Range'] = f'bytes={offset}-'
        route = routes[min(attempt, len(routes) - 1)]
        request = urllib.request.Request(route, headers=headers)
        progress(offset, item['bytes'], '连接' + source_name(route))
        endpoint = urlsplit(route).hostname
        transfer = partial
        trace = DownloadTrace(opener, route, item, 'single')
        has_alternate = attempt + 1 < len(routes)
        watchdog = TransferWatchdog(min_rate if has_alternate else 0, grace, window)
        started = time.monotonic()
        received = 0
        try:
            with trace.open(request, timeout=watchdog.timeout(30)) as response:
                endpoint = urlsplit(response.geturl()).hostname or endpoint
                code = response.status
                if code == 206:
                    content_range = response.headers.get('Content-Range', '')
                    if content_range != f"bytes {offset}-{item['bytes'] - 1}/{item['bytes']}":
                        raise ValueError('服务器返回了错误的下载续传范围。')
                elif code == 200:
                    if offset:
                        # A fallback returning 200 must not erase accumulated bytes.
                        # Try from zero separately, retaining whichever prefix is longer.
                        transfer = restart
                        ensure_not_reparse(transfer, '下载缓存不能是链接。')
                        offset = 0
                else:
                    raise ValueError(f'下载服务器返回状态 {code}')
                with transfer.open('ab' if offset else 'wb') as writer:
                    progress(offset, item['bytes'], '正在下载 · ' + source_name(route))
                    while block := read_available(response, 256 * 1024):
                        cancelled(check)
                        if offset + len(block) > item['bytes']:
                            raise ValueError('下载文件超出清单大小。')
                        writer.write(block)
                        offset += len(block)
                        received += len(block)
                        progress(offset, item['bytes'], '正在下载 · ' + source_name(route))
                        watchdog.sample(len(block))
            elapsed = max(.01, time.monotonic() - started)
            cancelled(check)
            if offset != item['bytes']:
                raise OSError('下载未完成，正在重试。')
            progress(item['bytes'], item['bytes'], '正在校验下载文件')
            if file_hash(transfer, check=check) != item['sha256']:
                transfer.unlink()
                raise ChecksumMismatch('下载文件 SHA-256 校验失败，请重试。')
            transfer.replace(target)
            if transfer == restart:
                partial.unlink(missing_ok=True)
            segments=folder/(name+'.segments')
            if segments.exists():
                from vwa.app.vwa_io import checked_tree
                checked_tree(segments,folder)
                shutil.rmtree(segments)
            if received:
                mirror_probe.record_host_result(route, ok=True, throughput_bps=received / elapsed, **health_kwargs)
            trace.record('succeeded', item['bytes'])
            return target
        except InterruptedError:
            trace.record('cancelled', offset)
            raise
        except ValueError as exc:
            trace.record('failed', 0 if isinstance(exc, ChecksumMismatch) else offset, exc)
            failures[endpoint] = str(exc)
            if attempt + 1 == attempts:
                raise type(exc)(_download_failure(name, failures)) from exc
            progress(offset, item['bytes'], '服务器响应或文件校验有误，尝试其他下载源')
        except (OSError, IncompleteRead) as exc:
            if isinstance(getattr(exc, 'reason', exc), TimeoutError):
                try:
                    watchdog.sample()
                except SlowRouteError as slow:
                    exc = slow
            if isinstance(exc, SlowRouteError):
                mirror_probe.demote_host(route, throughput_bps=exc.throughput_bps, **health_kwargs)
            trace.record('failed', offset, exc)
            if isinstance(exc, urllib.error.HTTPError):
                endpoint = urlsplit(exc.geturl()).hostname or endpoint
            reason = getattr(exc, 'reason', exc)
            code = getattr(exc, 'code', None)
            winerror = getattr(reason, 'winerror', None)
            error = f'HTTP {code}' if code else f'WinError {winerror}' if winerror else type(reason).__name__
            failures[endpoint] = error
            if attempt + 1 == attempts:
                raise OSError(_download_failure(name, failures)) from exc
            progress(offset, item['bytes'],
                     '当前下载源速度过低，保留进度并切换下载源' if isinstance(exc, SlowRouteError) else '连接中断，正在重连')
            if attempt + 1 >= len(routes):
                time.sleep(attempt + 1)
        finally:
            if transfer == restart and restart.exists() and not restart.is_symlink():
                # Keep the old verified-by-identity prefix until there is strictly more data.
                if (not partial.exists() or restart.stat().st_size > partial.stat().st_size):
                    restart.replace(partial)
                else:
                    restart.unlink()

    raise RuntimeError('Download failed')


def _download_failure(name, failures):
    # Hostnames and error codes are shareable; redirect URLs may be signed.
    return f'{name} · ' + '；'.join(f'{host}：{reason}' for host, reason in failures.items())


def extract_wheel(archive, directory, check=None):
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as wheel:
        for info in wheel.infolist():
            cancelled(check)
            path = PurePosixPath(info.filename)
            if path.is_absolute() or '..' in path.parts or '\\' in info.filename or ':' in info.filename:
                raise ValueError('Wheel contains an escaping path')
            if stat.S_ISLNK(info.external_attr >> 16):
                raise ValueError('Wheel contains a symbolic link')
            # This is an inference runtime; C++ development files are unnecessary.
            if info.filename.startswith(('torch/include/', 'torch/share/cmake/')):
                continue
            parts = path.parts
            if parts and parts[0].endswith('.data'):
                if len(parts) < 3 or parts[1] not in ('purelib', 'platlib'):
                    continue  # We use the Python API, not command-line entry points.
                parts = parts[2:]
            if len(parts) >= 3 and parts[:2] == ('torch', 'lib') and path.suffix.casefold() == '.lib':
                continue
            target = directory.joinpath(*parts).resolve()
            if not target.is_relative_to(directory):
                raise ValueError('Wheel destination escaped the component')
            if os.name == 'nt':
                target = Path('\\\\?\\' + str(target))
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with wheel.open(info) as src, target.open('wb') as dst:
                while block := src.read(1024 * 1024):
                    cancelled(check)
                    dst.write(block)


_TRANSIENT_WINERRORS = frozenset({5, 32, 33})


def _is_transient_windows_lock(exc: OSError) -> bool:
    if os.name != 'nt':
        return False
    return isinstance(exc, PermissionError) or getattr(exc, 'winerror', None) in _TRANSIENT_WINERRORS


def _replace_tree_with_retry(src: Path, dst: Path, *, attempts: int = 12, base_delay: float = 0.08) -> None:
    """Rename a staged component directory with bounded retry for Windows AV / DLL handle teardown."""
    for attempt in range(max(1, attempts)):
        try:
            src.replace(dst)
            return
        except OSError as exc:
            if attempt + 1 >= attempts or not _is_transient_windows_lock(exc):
                raise
            time.sleep(min(0.4, base_delay * (1.5 ** attempt)))


def remove_owned_tree(path, root):
    """Only remove this component's disposable stage/backup, rejecting reparse points."""
    path, root = Path(path), Path(root).resolve()
    resolved = path.resolve()
    if resolved == root or not resolved.is_relative_to(root):
        raise ValueError('Cleanup target escaped component directory')
    if not path.exists():
        return
    from vwa.app.vwa_paths import is_link_reparse

    walk_root = '\\\\?\\' + str(resolved) if os.name == 'nt' else str(resolved)
    for folder, dirs, files in os.walk(walk_root, followlinks=False):
        for candidate in [Path(folder), *(Path(folder) / name for name in dirs + files)]:
            attributes = candidate.lstat()
            if is_link_reparse(attributes, candidate):
                raise ValueError('Cleanup target contains a reparse point')
    for attempt in range(8):
        try:
            shutil.rmtree(walk_root)
            return
        except OSError as exc:
            if attempt >= 7 or not _is_transient_windows_lock(exc):
                raise
            time.sleep(min(0.35, 0.06 * (1.5 ** attempt)))


def recover_verified_previous(root, ready, *, runtime=None):
    """Restore only a metadata-valid backup when an interrupted swap left no current tree."""
    root = Path(root).resolve()
    pairs = [(_legacy_current(root), root / 'previous')]
    for rt in ((runtime,) if runtime in RUNTIMES else RUNTIMES):
        pairs.append((runtime_directory(rt, root), root / f'previous-{rt}'))
    recovered = False
    for destination, backup in pairs:
        if destination.exists() or not backup.exists() or not ready(backup):
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        _replace_tree_with_retry(backup, destination)
        recovered = True
    return recovered


def replace_verified_tree(stage, destination, backup, root, ready):
    """Promote a metadata-valid stage while retaining the last valid tree until commit."""
    root = Path(root).resolve()
    stage, destination, backup = Path(stage), Path(destination), Path(backup)
    paths = (stage, destination, backup)
    resolved = [path.resolve() for path in paths]
    if any(path == root or not path.is_relative_to(root) for path in resolved) or len(set(resolved)) != 3:
        raise ValueError('Component transaction path escaped its root')
    if not ready(stage):
        raise ValueError('Staged component failed metadata verification')

    quarantine = root / 'rejected-current'
    previous_ready = backup.exists() and ready(backup)
    restore_source = None
    if destination.exists():
        if ready(destination):
            # The current tree itself is last-known-good, so it becomes the rollback copy.
            remove_owned_tree(backup, root)
            _replace_tree_with_retry(destination, backup)
            restore_source = backup
        else:
            remove_owned_tree(quarantine, root)
            _replace_tree_with_retry(destination, quarantine)
            if previous_ready:
                restore_source = backup
            elif ready(quarantine):
                restore_source = quarantine
    elif previous_ready:
        # Prior crash left current absent. Keep this verified backup in place until commit.
        restore_source = backup

    try:
        _replace_tree_with_retry(stage, destination)
        if not ready(destination):
            raise ValueError('Installed component failed metadata verification')
    except BaseException:
        try:
            if destination.exists():
                remove_owned_tree(destination, root)
            if restore_source is not None and restore_source.exists():
                _replace_tree_with_retry(restore_source, destination)
        except (OSError, ValueError):
            # Keep the verified backup available for recovery on the next launch.
            pass
        raise

    # Cleanup follows receipt/path/size checks; content hashes remain an explicit full verification.
    remove_owned_tree(backup, root)
    remove_owned_tree(quarantine, root)


def probe(directory):
    sys.path.insert(0, str(Path(directory) / 'packages'))
    os.environ['NUMBA_CACHE_DIR'] = native_path(DATA_ROOT / 'cache/numba')
    os.environ['PYMSS_PLUGINS_DIR'] = str(DATA_ROOT / 'cache/pymss-plugins')
    import torch
    from pymss import MSSeparator
    torch.set_num_threads(6)
    test = torch.eye(2)
    assert torch.equal(test @ test, test)
    cuda = torch.cuda.is_available()
    if cuda:
        assert torch.isfinite(torch.ones(32, 32, device='cuda') @ torch.ones(32, 32, device='cuda')).all().item()
    spec = manifest()
    with MSSeparator(model_type='bs_roformer', model_path=str(Path(directory) / spec['weights'][0]['name']),
                     config_path=str(Path(directory) / 'config.yaml'), device='auto', use_tta=False,
                     store_dirs=str(DATA_ROOT / 'cache/component-probe'),
                     inference_params={'batch_size': 1, 'normalize': False}) as separator:
        device = str(separator.device)
    result = {'torch': torch.__version__, 'cuda_available': cuda, 'device': device,
              'gpu': torch.cuda.get_device_name() if cuda else None}
    print('COMPONENT_PROBE=' + json.dumps(result), flush=True)


def cached_download_bytes(download_dir: Path, items) -> int:
    """Count already-cached resumable bytes in *download_dir* for *items* (capped per item)."""
    folder = Path(download_dir)
    if not folder.is_dir():
        return 0
    reusable = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        name = item.get('name')
        limit = item.get('bytes')
        if not isinstance(name, str) or not name or type(limit) is not int or limit <= 0:
            continue
        item_cached = 0
        for candidate in (
            folder / name,
            folder / (name + '.partial'),
            folder / (name + '.segments') / 'data.part',
        ):
            try:
                if candidate.is_file():
                    item_cached = max(item_cached, min(limit, int(candidate.stat().st_size)))
            except OSError:
                continue
        reusable += item_cached
    return reusable


def _reusable_weight_file(root, item, check=None):
    name = item.get('name', '')
    if not name or name.endswith('.whl'):
        return None
    for folder in (*[runtime_directory(rt, root) for rt in RUNTIMES], _legacy_current(root)):
        candidate = folder / name
        try:
            if candidate.is_file() and candidate.stat().st_size == item['bytes']:
                if file_hash(candidate, check=check) == item['sha256']:
                    return candidate
        except OSError:
            continue
    return None


def install(runtime, progress=print, check=None, root=None, force=False, source='auto'):
    root = COMPONENT if root is None else root
    source = normalize_component_source(source)
    if runtime not in ('cpu', 'cuda'):
        raise ValueError('请选择 CPU 或 NVIDIA GPU 运行库。')
    if sys.version_info[:2] != (3, 12) or sys.maxsize < 2**32 or sys.platform != 'win32':
        raise RuntimeError('此组件需要助手自带的 Windows x64 Python 3.12。')
    with _component_lock(root, install=True) as root:
        recover_verified_previous(root, _directory_ready)
        existing = status(root, runtime=runtime)
        if not force and existing['ready'] and existing['runtime'] == runtime:
            progress(1, 1, '元数据检查已通过；未重新哈希大文件，可在组件页执行完整校验')
            return status(root)
        spec = manifest()
        items = spec['weights'] + spec['shared_wheels'] + [spec['torch_wheels'][runtime]]
        total = sum(item['bytes'] for item in items)
        reusable = cached_download_bytes(root / 'downloads', items)
        for item in items:
            name = item.get('name', '')
            if not name or name.endswith('.whl'):
                continue
            for folder in (*[runtime_directory(rt, root) for rt in RUNTIMES], _legacy_current(root)):
                candidate = folder / name
                try:
                    if candidate.is_file() and candidate.stat().st_size == item['bytes']:
                        reusable += item['bytes']
                        break
                except OSError:
                    continue
        needed = max(spec['install_bytes'][runtime] + total + 512 * 1024**2 - reusable, 64 * 1024**2)
        if shutil.disk_usage(root).free < needed:
            raise OSError(f'安装空间不足，请至少预留 {needed / 10**9:.1f} GB。')
        stage = root / f'staging-{runtime}'
        backup = root / f'previous-{runtime}'
        destination = runtime_directory(runtime, root)
        remove_owned_tree(stage, root)
        stage.mkdir()
        completed = 0
        downloads = []
        for index, item in enumerate(items):
            cancelled(check)
            reused = _reusable_weight_file(root, item, check=check)
            if reused is not None:
                progress(completed + item['bytes'], total, f'复用已校验模型文件 · 文件 {index + 1}/{len(items)}')
                shutil.copyfile(reused, stage / item['name'])
                completed += item['bytes']
                continue
            def update(done, count, message, base=completed, number=index + 1):
                progress(base + done, total, f'{message} · 文件 {number}/{len(items)}')
            download_path = download(item, root / 'downloads', update, check, source=source)
            downloads.append(download_path)
            if item['name'].endswith('.whl'):
                progress(completed + item['bytes'], total, '正在安装运行库')
                extract_wheel(download_path, stage / 'packages', check)
            else:
                shutil.copyfile(download_path, stage / item['name'])
            completed += item['bytes']
        cancelled(check)
        progress(total, total, '正在验证模型与运行环境')
        from vwa.app.process_control import assign_process_job, terminate_tree

        env = dict(os.environ, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
        process = subprocess.Popen([load_config()['python'], '-B', '-u', str(ROOT / 'src/vwa/app/optional_components.py'), '--probe', str(stage)],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                                  creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        assign_process_job(process)
        output = b''
        started = time.monotonic()
        try:
            while True:
                try:
                    output, _ = process.communicate(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    cancelled(check)
                    if time.monotonic() - started > 180:
                        raise TimeoutError('组件验证超时，请重试。')
        finally:
            if process.poll() is None:
                terminate_tree(process)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        text = output.decode('utf-8', errors='replace')
        if process.returncode or 'COMPONENT_PROBE=' not in text:
            raise RuntimeError('运行环境验证失败：\n' + text[-2500:])
        probed = json.loads(next(line.split('=', 1)[1] for line in text.splitlines() if line.startswith('COMPONENT_PROBE=')))
        if probed['torch'] != '2.7.1+' + ('cu128' if runtime == 'cuda' else 'cpu'):
            raise ValueError('Installed runtime version does not match the pinned component')
        critical = []
        for file in (stage / 'packages/torch/lib').glob('*.dll'):
            critical.append({'file': file.relative_to(stage).as_posix(), 'bytes': file.stat().st_size,
                             'sha256': file_hash(file)})
        for name in ('packages/torch/__init__.py', 'packages/pymss/__init__.py', 'packages/pymss_core/__init__.py'):
            path = stage / name
            critical.append({'file': name, 'bytes': path.stat().st_size, 'sha256': file_hash(path)})
        atomic_json(stage / 'installed.json', {'runtime': runtime, 'probe': probed, 'critical_files': critical,
                    'source_sha256': {item['name']: item['sha256'] for item in items}})
        if not _directory_ready(stage):
            if check and check():
                cancelled(check)
            raise ValueError('暂存的 BS-RoFormer 组件未通过完整性校验')
        cancelled(check)
        replace_verified_tree(stage, destination, backup, root, _directory_ready)
        # Clean up a superseded legacy single-slot directory only when it holds the same runtime.
        legacy = _legacy_current(root)
        if legacy.exists():
            try:
                if _status_tree(legacy).get('runtime') == runtime:
                    remove_owned_tree(legacy, root)
            except (OSError, ValueError, KeyError, TypeError):
                pass
        for path in downloads:
            path.unlink(missing_ok=True)
        # Also remove stale archives and parallel-download .segments dirs left by earlier runs.
        remove_owned_tree(root / 'downloads', root)
        progress(total, total, '安装完成，可以使用 BS-RoFormer')
        return status(root)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--install', choices=('cpu', 'cuda'))
    parser.add_argument('--probe')
    parser.add_argument('--verify', action='store_true',
                        help='explicitly hash manifest weights and receipt-critical files')
    from vwa.preparation.download_sources import component_source_options
    spec = manifest()
    items = spec['weights'] + spec['shared_wheels'] + list(spec['torch_wheels'].values())
    choices = [value for _, value in component_source_options(items)]
    parser.add_argument('--download-source', choices=[*choices, 'mirror'], default='auto')
    args = parser.parse_args()
    if args.probe:
        probe(args.probe)
    elif args.verify:
        try:
            report = full_verify(progress=lambda done, total, text: print(
                f'{done}/{total}: {text}', file=sys.stderr, flush=True))
        except KeyboardInterrupt:
            print(json.dumps({'state': 'cancelled', 'verified': False}, ensure_ascii=False))
            raise SystemExit(130)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        raise SystemExit(0 if report['verified'] else 2)
    elif args.install:
        install(args.install, lambda done, total, text: print(f'{done}/{total}: {text}', flush=True), source=args.download_source)
