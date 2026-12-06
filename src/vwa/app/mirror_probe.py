"""Happy Eyeballs concurrent mirror latency probe with 15-minute health cache.

Pure-Python stdlib module (zero Qt imports). Probes candidate download hosts
concurrently via lightweight HEAD requests (3s timeout) and persists host
latency/failure telemetry under ``cache/mirror-health.json`` so subsequent
auto-routed downloads prefer fast healthy mirrors and demote failed ones.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import time
from threading import Lock
from typing import Any, Callable, Sequence
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from vwa.app.vwa_net import direct_urlopen
from vwa.app.vwa_paths import DATA_ROOT, ROOT

HEALTH_SCHEMA = 'vwa-mirror-health/1'
HEALTH_TTL_SECONDS = 900.0
DEFAULT_PROBE_TIMEOUT = 3.0
_HEALTH_LOCK = Lock()


def health_cache_path(root: Path = DATA_ROOT) -> Path:
    return Path(root).resolve() / 'cache' / 'mirror-health.json'


def _host_key(url: str) -> str:
    try:
        host = (urlsplit(str(url or '')).hostname or '').casefold()
        return 'modelscope.cn' if host == 'www.modelscope.cn' else host
    except ValueError:
        return ''


def load_health_cache(*, root: Path = DATA_ROOT, now: float | None = None) -> dict[str, dict[str, Any]]:
    path = health_cache_path(root)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(data, dict) or data.get('schema') != HEALTH_SCHEMA:
        return {}
    hosts = data.get('hosts')
    if not isinstance(hosts, dict):
        return {}
    current = time.time() if now is None else float(now)
    fresh: dict[str, dict[str, Any]] = {}
    for host, row in hosts.items():
        if not isinstance(row, dict):
            continue
        try:
            ts = float(row.get('checked_at', 0.0) or 0.0)
            entry = {'ok': bool(row.get('ok', False)), 'checked_at': ts,
                     'latency_ms': float(row.get('latency_ms', 9999.0) or 9999.0)}
            if 'throughput_bps' in row:
                entry['throughput_bps'] = max(0.0, float(row['throughput_bps']))
            if row.get('demoted'):
                entry['demoted'] = True
        except (ValueError, TypeError, OverflowError):
            continue
        if 0.0 <= current - ts <= HEALTH_TTL_SECONDS:
            key = _host_key('https://' + host)
            if key and ts >= fresh.get(key, {}).get('checked_at', 0):
                fresh[key] = entry
    return fresh


def save_health_cache(hosts: dict[str, dict[str, Any]], *, root: Path = DATA_ROOT) -> None:
    path = health_cache_path(root)
    if path.parent.is_symlink() or path.parent.is_junction() or path.is_symlink():
        raise ValueError('Mirror health cache must not use links')
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp: Path | None = None
    try:
        with NamedTemporaryFile(
            mode='w', encoding='utf-8', dir=path.parent,
            prefix='.mirror-health-', suffix='.tmp', delete=False,
        ) as stream:
            tmp = Path(stream.name)
            json.dump({'schema': HEALTH_SCHEMA, 'hosts': hosts}, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def record_host_result(url, *, ok, latency_ms=9999.0, throughput_bps=None,
                       root=DATA_ROOT, now=None, demoted=False):
    """Persist host-only telemetry and preserve measured demotion across HEAD probes."""
    host = _host_key(url)
    if not host:
        return
    checked_at = time.time() if now is None else float(now)
    entry = {'ok': bool(ok), 'latency_ms': round(float(latency_ms), 2), 'checked_at': checked_at}
    if throughput_bps is not None:
        entry['throughput_bps'] = max(0, round(throughput_bps))
    if demoted:
        entry['demoted'] = True
    with _HEALTH_LOCK:
        cache = load_health_cache(root=root, now=checked_at)
        if cache.get(host, {}).get('demoted') and not demoted and not (ok and throughput_bps and throughput_bps > 0):
            return
        cache[host] = entry
        try:
            save_health_cache(cache, root=root)
        except (OSError, ValueError):
            pass


def demote_host(url, *, throughput_bps, root=DATA_ROOT, now=None):
    record_host_result(url, ok=False, throughput_bps=throughput_bps, root=root, now=now, demoted=True)


def demoted_last(urls, *, root=DATA_ROOT):
    """Keep declared provider order within the healthy and demoted groups."""
    cache = load_health_cache(root=root)
    return sorted(urls, key=lambda url: bool(cache.get(_host_key(url), {}).get('demoted')))


def _default_head_probe(url: str, timeout: float = DEFAULT_PROBE_TIMEOUT) -> tuple[bool, float]:
    started = time.perf_counter()
    req = urllib.request.Request(url, method='HEAD', headers={'User-Agent': 'VWA-MirrorProbe/1'})
    try:
        with direct_urlopen(req, timeout=timeout, allow_system_proxy=True, public_download=True) as resp:
            code = getattr(resp, 'status', 200) or 200
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            return (200 <= int(code) < 400), elapsed_ms
    except urllib.error.HTTPError as exc:
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        # 405 Method Not Allowed still proves the host responded quickly over TLS
        return exc.code == 405, elapsed_ms
    except (OSError, ValueError):
        return False, 9999.0


def probe_urls(
    urls: Sequence[str],
    *,
    timeout: float = DEFAULT_PROBE_TIMEOUT,
    probe_fn: Callable[[str, float], tuple[bool, float]] | None = None,
    root: Path = ROOT,
    now: float | None = None,
) -> dict[str, dict[str, Any]]:
    """Probe each candidate URL's host concurrently and update the 15-minute health cache."""
    probe = probe_fn or _default_head_probe
    unique_by_host: dict[str, str] = {}
    for url in urls:
        host = _host_key(url)
        if host and host not in unique_by_host:
            unique_by_host[host] = str(url)
    if not unique_by_host:
        return {}
    checked_at = time.time() if now is None else float(now)
    results: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=min(4, len(unique_by_host))) as pool:
        futures = {
            pool.submit(probe, target_url, timeout): host
            for host, target_url in unique_by_host.items()
        }
        for future in as_completed(futures):
            host = futures[future]
            try:
                ok, latency_ms = future.result()
            except Exception:
                ok, latency_ms = False, 9999.0
            entry = {
                'ok': bool(ok),
                'latency_ms': round(float(latency_ms), 2),
                'checked_at': checked_at,
            }
            results[host] = entry
            record_host_result(unique_by_host[host], ok=ok, latency_ms=latency_ms, root=root, now=checked_at)
    cache = load_health_cache(root=root, now=checked_at)
    return {host: cache.get(host, result) for host, result in results.items()}


def rank_candidates(
    urls: Sequence[str],
    *,
    root: Path = ROOT,
    allow_probe: bool = False,
    probe_fn: Callable[[str, float], tuple[bool, float]] | None = None,
    timeout: float = DEFAULT_PROBE_TIMEOUT,
    now: float | None = None,
) -> list[str]:
    """Order candidate URLs: healthy fastest first, unchecked next, failed last."""
    items = [str(u) for u in urls if u]
    if len(items) <= 1:
        return items
    current = time.time() if now is None else float(now)
    cache = load_health_cache(root=root, now=current)
    missing = [u for u in items if _host_key(u) and _host_key(u) not in cache]
    if allow_probe and missing and (probe_fn is not None or os.environ.get('VWA_TESTING') != '1'):
        probed = probe_urls(missing, timeout=timeout, probe_fn=probe_fn, root=root, now=current)
        cache.update(probed)
    if not cache:
        return items

    def sort_key(pair: tuple[int, str]) -> tuple[int, float, int]:
        idx, url = pair
        row = cache.get(_host_key(url))
        if row is None:
            return (1, 0.0, idx)
        if row['ok']:
            return (0, float(row['latency_ms']), idx)
        return (2, float(row['latency_ms']), idx)

    return [url for _, url in sorted(enumerate(items), key=sort_key)]
