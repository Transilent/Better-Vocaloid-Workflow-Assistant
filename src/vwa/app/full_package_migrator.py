"""Standalone 2-hop Full-Package Downloader & Auto-Migrator for VWA (100% stdlib, zero Qt/Tkinter)."""
from __future__ import annotations

import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from datetime import datetime, timezone
import hashlib
from http.client import IncompleteRead
import logging
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import threading
import tempfile
import time
from typing import Callable
import urllib.error
import urllib.parse
import urllib.request
import zipfile

# BRIDGE_IMPORT_START
from vwa.app.vwa_net import _PublicDownloadRedirects, _ROUTE_TIERS, mirror_records, public_mirror_url
# BRIDGE_IMPORT_END

REPO = 'Transilent/Better-Vocaloid-Workflow-Assistant'
RELEASES_BASE = f'https://github.com/{REPO}/releases'
MODELSCOPE_CHANNELS_URL = (
    'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/master/channels/channels.json'
)
_HEADERS = {'User-Agent': 'VWA-FullMigrator/4.0', 'Accept-Encoding': 'identity'}
HANDOFF_REL = Path('cache/updates/full-migrator-handoff.json')
RECEIPT_REL = Path('cache/updates/migration-receipt.json')
BLOCK_SIZE = 2 * 1024 * 1024
CHUNK_SIZE = 16 * 1024 * 1024
PARALLEL_MIN_BYTES = 8 * 1024 * 1024
SHA256_RE = re.compile(r'^[a-f0-9]{64}$')
VARIANTS = ('core', 'jpn', 'full')
VERSION_RE = re.compile(r'^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$')
ASSET_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,199}$')


def _version_key(version: str):
    match = VERSION_RE.fullmatch(version)
    if not match:
        raise ValueError('无效的发行版版本号。')
    a, b, c, suffix = match.groups()
    return (int(a), int(b), int(c), 1 if suffix is None else 0,
            tuple((0, int(n)) if n.isdigit() else (1, n) for n in (suffix or '').split('.')))


def is_core_era(version: str) -> bool:
    return _version_key(version)[0] >= 4


def _asset_name(name: object) -> str:
    if not isinstance(name, str) or not ASSET_RE.fullmatch(name) or name.endswith('.'):
        raise ValueError('发行资产名称无效。')
    if re.fullmatch(r'(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])', name.split('.')[0], re.I):
        raise ValueError('发行资产名称无效。')
    return name

MIRROR_PREFIXES: dict[str, tuple[str, ...]] = {
    'auto': ('', 'https://api.gitproxy.dev/', 'https://gh-proxy.com/'),
    'direct': ('',),
    'mirror': ('https://api.gitproxy.dev/', 'https://gh-proxy.com/', ''),
    'gitproxy': ('https://api.gitproxy.dev/', 'https://gh-proxy.com/', ''),
    'gh-proxy': ('https://gh-proxy.com/', 'https://api.gitproxy.dev/', ''),
    'modelscope': ('', 'https://api.gitproxy.dev/', 'https://gh-proxy.com/'),
}
SOURCE_ALIASES = {
    'automatic': 'auto', 'official': 'direct', 'github-direct': 'direct',
    'accelerated': 'mirror', 'git-proxy': 'gitproxy', 'ghproxy': 'gh-proxy',
    'gh_proxy': 'gh-proxy', 'gh_fast': 'mirror', 'ghfast': 'mirror',
    'modelscope.cn': 'modelscope', 'www.modelscope.cn': 'modelscope',
}
_EMBEDDED_MIGRATION_RULES = None


def _load_migration_rules():
    if _EMBEDDED_MIGRATION_RULES is not None:
        return _EMBEDDED_MIGRATION_RULES
    path = Path(__file__).resolve().parents[3] / 'packaging/migration-rules.json'
    rules = json.loads(path.read_text(encoding='utf-8'))
    if rules['schema'] != 1 or rules['config']['rewrite_mode'] != 'source_rooted_absolute_paths':
        raise ValueError('数据迁移规则版本不受支持。')
    return rules


MIGRATION_RULES = _load_migration_rules()
QWEN_WEIGHT_FILES = tuple(MIGRATION_RULES['qwen_weight_files'])
BASE_MODEL_DIRS = tuple(MIGRATION_RULES.get('base_model_directories', ()))
MIGRATED_DIRS = tuple(MIGRATION_RULES['directories'].values())
_INTERNAL_CONFIG_KEYS = frozenset(MIGRATION_RULES['config']['protected_keys'])


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    target = Path(path)
    Path(_native_path(target.parent)).mkdir(parents=True, exist_ok=True)
    name = None
    replaced = False
    try:
        with tempfile.NamedTemporaryFile(
            mode='wb',
            dir=_native_path(target.parent),
            prefix=target.name + '.',
            suffix='.tmp',
            delete=False,
        ) as stream:
            name = stream.name
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        target_native = _native_path(target)
        for attempt in range(10):
            try:
                os.replace(name, target_native)
                replaced = True
                break
            except OSError as error:
                if os.name != 'nt' or getattr(error, 'winerror', None) not in (5, 32, 33) or attempt == 9:
                    raise
                time.sleep(min(0.35, 0.02 * 2**attempt))
    finally:
        if name and not replaced:
            try:
                os.unlink(name)
            except OSError:
                pass


def _atomic_write_json(path: Path, payload: object, *, compact: bool = False) -> None:
    if compact:
        text = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    else:
        text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    _atomic_write_bytes(Path(path), text.encode('utf-8'))


def _native_path(path: Path) -> str:
    value = os.path.abspath(os.fspath(path))
    if os.name != 'nt' or value.startswith('\\\\?\\'):
        return value
    return ('\\\\?\\UNC\\' + value[2:]) if value.startswith('\\\\') else ('\\\\?\\' + value)


def normalize_source(source: str | None) -> str:
    raw = str(source or 'auto').strip().lower()
    if raw.startswith('ghfast.'):
        return 'mirror'
    raw = SOURCE_ALIASES.get(raw, raw)
    return raw if raw in MIRROR_PREFIXES else 'auto'


def load_network_preferences(source_root: Path) -> dict:
    """Read proxy, download_source, and download_workers from existing config.json."""
    prefs = {'source': 'auto', 'proxy_mode': 'system', 'proxy_url': '', 'workers': 4}
    cfg_path = Path(source_root).resolve() / MIGRATION_RULES['config']['file']
    if not cfg_path.is_file():
        return prefs
    try:
        cfg = json.loads(cfg_path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return prefs
    if not isinstance(cfg, dict):
        return prefs
    network = cfg.get('network_storage')
    if not isinstance(network, dict):
        network = {}
    prefs['source'] = normalize_source(network.get('preferred_mirror', cfg.get('download_source')))
    mode = str(network.get('proxy_mode', cfg.get('network_proxy_mode')) or 'system').strip().lower()
    if mode in ('direct', 'system', 'custom'):
        prefs['proxy_mode'] = mode
    proxy_url = str(network.get('proxy_url', cfg.get('proxy_url', cfg.get('network_proxy_url'))) or '').strip()
    try:
        if proxy_url and urllib.parse.urlsplit(proxy_url).scheme in ('http', 'https'):
            prefs['proxy_url'] = proxy_url
    except ValueError:
        pass
    try:
        prefs['workers'] = max(1, min(8, int(network.get('max_parallel_downloads', cfg.get('download_workers', 4)))))
    except (TypeError, ValueError):
        pass
    return prefs


def build_opener(proxy_mode: str = 'system', proxy_url: str = '') -> urllib.request.OpenerDirector:
    mode = (proxy_mode or 'system').strip().lower()
    proxies = {} if mode == 'direct' else None
    if mode == 'custom':
        if not proxy_url:
            raise ValueError('A custom proxy URL is required.')
        proxies = dict.fromkeys(('http', 'https'), proxy_url)
    return urllib.request.build_opener(urllib.request.ProxyHandler(proxies), _PublicDownloadRedirects())


def _sha256_file(path: Path, check_cancel: Callable[[], bool] | None = None) -> str:
    digest = hashlib.sha256()
    with open(_native_path(path), 'rb') as stream:
        while True:
            if check_cancel and check_cancel():
                raise InterruptedError('已取消校验。')
            chunk = stream.read(BLOCK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _release_asset_url(version: str, filename: str) -> str:
    return f'{RELEASES_BASE}/download/v{version.removeprefix("v")}/{urllib.parse.quote(filename, safe="")}'


def candidate_urls(url: str, source: str = 'auto', *, mirrors=()) -> list[str]:
    source = normalize_source(source)
    if source == 'direct':
        return [url]
    urls = [row['url'] for row in mirrors]
    prefixes = MIRROR_PREFIXES[source] if url.startswith(RELEASES_BASE + '/') else ('',)
    for prefix in prefixes:
        original = url.removeprefix('https://') if prefix == 'https://api.gitproxy.dev/' else url
        urls.append(prefix + original)
    return list(dict.fromkeys(urls))


def _route_label(url: str) -> str:
    host = urllib.parse.urlsplit(url).hostname or ''
    if host == 'modelscope.cn' or host.endswith('.modelscope.cn'):
        return 'ModelScope'
    if host.endswith(('.r2.dev', '.r2.cloudflarestorage.com')):
        return 'Cloudflare R2'
    if host == 'api.gitproxy.dev':
        return 'GitProxy'
    if host == 'gh-proxy.com':
        return 'GH-Proxy'
    return 'GitHub 直连'


def _probe_single(url: str, opener: urllib.request.OpenerDirector, timeout: float) -> tuple[bool, bool]:
    try:
        req = urllib.request.Request(url, headers={**_HEADERS, 'Range': 'bytes=0-0'})
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, 'status', 200)
            supports_range = status == 206 and bool(re.fullmatch(r'bytes 0-0/[1-9]\d*', resp.headers.get('Content-Range', '')))
            return status in (200, 206), supports_range
    except (OSError, urllib.error.URLError):
        return False, False


def _probe_timed(url: str, opener: urllib.request.OpenerDirector, timeout: float) -> tuple[bool, float, bool]:
    t0 = time.monotonic()
    ok, ranges = _probe_single(url, opener, timeout)
    return ok, time.monotonic() - t0, ranges


def probe_urls_fastest_first(
    urls: list[str], opener: urllib.request.OpenerDirector, *, timeout: float = 5.0,
) -> list[tuple[str, bool]]:
    """Race candidate URLs with a Range=0-0 probe; return [(url, supports_range)] fastest first."""
    if len(urls) <= 1:
        if not urls:
            return []
        ok, ranges = _probe_single(urls[0], opener, timeout)
        return [(urls[0], ranges if ok else False)]
    ranked: list[tuple[float, str, bool]] = []
    with ThreadPoolExecutor(max_workers=min(4, len(urls))) as pool:
        futs = {pool.submit(_probe_timed, u, opener, timeout): u for u in urls}
        done, pending = wait(futs, timeout=timeout, return_when=FIRST_COMPLETED)
        if done and pending:
            more, _ = wait(pending, timeout=0.6)
            done |= more
        for fut in done:
            try:
                ok, elapsed, ranges = fut.result()
                if ok:
                    ranked.append((elapsed, futs[fut], ranges))
            except (OSError, urllib.error.URLError, TimeoutError, ValueError):
                continue
    ranked.sort(key=lambda item: item[0])
    ordered = [(u, r) for _, u, r in ranked]
    seen = {u for u, _ in ordered}
    ordered.extend((u, False) for u in urls if u not in seen)
    return ordered


def detect_install_variant(source_root: Path) -> str:
    root = Path(source_root).resolve()
    for feat in (root / 'release-inventory.json', root / 'components/runtime-features.json'):
        if not feat.is_file():
            continue
        try:
            data = json.loads(feat.read_text(encoding='utf-8-sig'))
            variant = str(data.get('variant') or data.get('portable_variant') or '').strip().lower()
            if variant in VARIANTS:
                return variant
        except (OSError, ValueError):
            pass
    try:
        if is_core_era(installed_version(root)):
            return 'core'
    except ValueError:
        pass
    present = sum(1 for rel in QWEN_WEIGHT_FILES if (root / rel).is_file())
    return 'jpn' if present == 0 and (root / 'dependencies/manifest.json').is_file() else 'full'


def installed_version(source_root: Path) -> str:
    probe = MIGRATION_RULES['version_probe']
    path = Path(source_root).resolve() / probe['file']
    if not path.is_file():
        return 'unknown'
    try:
        value = json.loads(path.read_text(encoding='utf-8-sig'))
        return str(value.get(probe['key']) or 'unknown') if isinstance(value, dict) else 'unknown'
    except (OSError, ValueError):
        return 'unknown'


def default_target_directory(source_root: Path, target_version: str) -> Path:
    root = Path(source_root).resolve()
    ver = target_version.removeprefix('v')
    cand = root.parent / f'VWA-{ver}'
    return (root.parent / f'VWA-{ver}-new') if cand == root else cand


def write_handoff(source_root: Path, target_version: str, source: str = 'auto') -> Path:
    path = Path(source_root).resolve() / HANDOFF_REL
    payload = {
        'schema_version': 1, 'target_version': target_version.removeprefix('v'),
        'source': normalize_source(source), 'requested_at': datetime.now(timezone.utc).isoformat(),
    }
    _atomic_write_json(path, payload)
    return path


def clear_handoff(source_root: Path) -> None:
    (Path(source_root).resolve() / HANDOFF_REL).unlink(missing_ok=True)


def spawn_migrator_process(source_root: Path, target_version: str, source: str = 'auto') -> None:
    """Spawn full_package_migrator_ui.py detached so the main Qt app can close cleanly."""
    root = Path(source_root).resolve()
    script = root / 'src/vwa/ui/full_package_migrator_ui.py'
    if not script.is_file():
        script = root / 'full_package_migrator_ui.py'
    env = dict(os.environ)
    env.pop('VWA_LAUNCHER_PID', None)
    env.pop('BVWA_LAUNCHER_PID', None)
    env['PYTHONUTF8'] = '1'
    env['PYTHONNOUSERSITE'] = '1'
    subprocess.Popen(
        [sys.executable, '-B', str(script), '--source-root', str(root),
         '--target-version', target_version.removeprefix('v'), '--source', normalize_source(source)],
        cwd=str(root), env=env,
    )


def _read_json_url(
    url: str, source: str = 'auto', timeout: int = 12, opener: urllib.request.OpenerDirector | None = None,
    *, mirror_bases=None,
) -> dict:
    op = opener or build_opener('system')
    last_err: Exception | None = None
    bases = mirror_records(mirror_bases or [], base=True, immutable=True)
    mirrors = [{'url': public_mirror_url(row['base_url'] + '/' + url.rsplit('/', 1)[-1])}
               for row in sorted(bases, key=lambda row: (row['id'] != 'modelscope', row['priority']))]
    for target in candidate_urls(url, source, mirrors=mirrors):
        try:
            req = urllib.request.Request(target, headers=_HEADERS)
            with op.open(req, timeout=timeout) as resp:
                limit = 8 * 1024**2
                data = resp.read(limit + 1)
                if len(data) > limit:
                    raise ValueError('Release metadata exceeds the size limit.')
                return json.loads(data.decode('utf-8-sig'))
        except (OSError, ValueError, urllib.error.URLError) as exc:
            last_err = exc
    raise OSError(f'无法读取发布清单 {url}：{last_err}')


def fetch_portable_plan(
    target_version: str, variant: str = 'full', *, source: str = 'auto',
    reader: Callable[..., dict] | None = None, opener: urllib.request.OpenerDirector | None = None,
    mirror_bases=None,
) -> dict:
    modern = is_core_era(target_version)
    version = target_version.removeprefix('v')
    if variant not in (VARIANTS if modern else ('full', 'jpn')):
        raise ValueError('未知或不兼容的安装包版本。')
    source = normalize_source(source)
    fetch_json = reader or (lambda u, s, **options: _read_json_url(u, s, opener=opener, **options))
    if mirror_bases is None and reader is None and modern and source in ('auto', 'mirror', 'modelscope'):
        channels = (MODELSCOPE_CHANNELS_URL, RELEASES_BASE + '/download/channels/channels.json')
        for url in channels:
            try:
                discovery = fetch_json(url, source)
                if discovery.get('schema') != 1:
                    continue
                for row in discovery.get('channels', {}).values():
                    if isinstance(row, dict) and str(row.get('version')).removeprefix('v') == version:
                        mirror_bases = mirror_records(row.get('mirror_bases', []), base=True, immutable=True)
                        break
                if mirror_bases:
                    break
            except (OSError, ValueError, TypeError, AttributeError):
                continue
    metadata_options = {'mirror_bases': mirror_bases} if mirror_bases else {}
    inv = {}
    fallback = False
    runtime_sha = None
    if modern:
        inv = fetch_json(_release_asset_url(version, 'release-assets.json'), source, **metadata_options)
        if not isinstance(inv, dict) or inv.get('version') != version:
            raise ValueError('官方发行清单版本不符。')
        variants = inv.get('portable_variants')
        if not isinstance(variants, dict):
            raise ValueError('官方发行清单没有 Windows 安装包。')
        if variant not in variants and 'core' in variants:
            variant, fallback = 'core', True
        meta = variants.get(variant)
        if not isinstance(meta, dict) or meta.get('variant') != variant or meta.get('version') != version:
            raise ValueError('官方发行清单没有匹配的 Windows 安装包。')
        runtime_sha = meta.get('runtime_sha256')
        if not isinstance(runtime_sha, str) or not SHA256_RE.fullmatch(runtime_sha):
            raise ValueError('官方发行清单缺少运行库校验值。')
    else:
        meta_name = f'portable-metadata-{variant}.json'
        try:
            meta = fetch_json(_release_asset_url(version, meta_name), source, **metadata_options)
        except OSError:
            inv = fetch_json(_release_asset_url(version, 'release-assets.json'), source, **metadata_options)
            variants = inv.get('portable_variants') or inv.get('variants') or {}
            if isinstance(variants, dict) and isinstance(variants.get(variant), dict):
                meta = variants[variant]
            elif variant == 'full' and isinstance(inv.get('archive'), dict):
                meta = inv
            else:
                raise

    archive = meta.get('archive') or {}
    name = _asset_name(archive.get('name'))
    total_bytes, sha256 = archive.get('bytes'), str(archive.get('sha256') or '').lower()
    if not name.endswith('.zip') or type(total_bytes) is not int or total_bytes <= 0 or not SHA256_RE.fullmatch(sha256):
        raise ValueError('发行清单缺少有效的安装包校验信息。')
    if modern:
        suffix = {'core': '-Core', 'jpn': '-JPN', 'full': ''}[variant]
        if name != f'VWA-Windows-x64{suffix}.zip':
            raise ValueError('发行安装包不是预期的 Windows x64 资产。')

    bases = mirror_records(mirror_bases or [], base=True, immutable=True)
    downloads = inv.get('portable_downloads')
    selected_download = downloads.get(variant) if isinstance(downloads, dict) else None
    portable_metadata = inv.get('portable_metadata')
    selected_metadata = portable_metadata.get(variant) if isinstance(portable_metadata, dict) else None
    for record in (inv, selected_download, portable_metadata, selected_metadata, meta, meta.get('portable_metadata'), archive):
        if isinstance(record, dict):
            bases.extend(mirror_records(record.get('mirror_bases', []), base=True, immutable=True))

    def part_record(part, part_name, size, digest):
        record = {'name': part_name, 'bytes': size, 'sha256': digest,
                  'url': _release_asset_url(version, part_name)}
        explicit = mirror_records(part.get('mirrors', []), immutable=True)
        for route in mirror_records(archive.get('mirrors', []), immutable=True):
            parent, _, filename = route['url'].rpartition('/')
            if urllib.parse.unquote(filename) == name:
                explicit.append({**route, 'url': parent + '/' + urllib.parse.quote(part_name, safe='')})
        if bases or explicit:
            # Each provider supplies bytes for the same catalog-pinned part.
            routes = explicit + [
                {**{k: v for k, v in row.items() if k != 'base_url'},
                 'url': row['base_url'] + '/' + urllib.parse.quote(part_name, safe='')}
                for row in bases
            ]
            routes.sort(key=lambda row: (_ROUTE_TIERS.get(row['id'], 3), row['priority']))
            record['mirrors'] = list({row['url']: row for row in reversed(routes)}.values())[::-1]
        return record

    parts: list[dict] = []
    known_names: set[str] = set()
    for item in (meta.get('parts') or []):
        p_name = _asset_name(item.get('name'))
        p_bytes, p_sha = item.get('bytes'), str(item.get('sha256') or '').lower()
        if (p_name.casefold() in known_names
                or (p_name.casefold() == name.casefold() and (p_name != name or p_bytes != total_bytes or p_sha != sha256))
                or type(p_bytes) is not int or p_bytes <= 0 or not SHA256_RE.fullmatch(p_sha)):
            raise ValueError('分卷校验信息无效。')
        known_names.add(p_name.casefold())
        parts.append(part_record(item, p_name, p_bytes, p_sha))
    if parts:
        if len(parts) > 1 and name.casefold() in known_names:
            raise ValueError('分卷与合并文件同名。')
        if sum(p['bytes'] for p in parts) != total_bytes:
            raise ValueError('分卷大小之和与安装包大小不符。')
    else:
        parts.append(part_record(archive, name, total_bytes, sha256))
    return {'version': version, 'variant': variant, 'fallback': fallback, 'runtime_sha256': runtime_sha,
            'archive': {'name': name, 'bytes': total_bytes, 'sha256': sha256}, 'parts': parts}


def _completed_chunks(state_path, total, digest, chunk_size):
    try:
        saved = json.loads(state_path.read_text(encoding='utf-8'))
        if (saved.get('bytes') == total and saved.get('sha256') == digest
                and saved.get('chunk_size', chunk_size) == chunk_size):
            count = (total + chunk_size - 1) // chunk_size
            return {i for i in saved.get('completed', []) if type(i) is int and 0 <= i < count}
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return set()


def _download_chunked(
    urls: list[str], partial: Path, state_path: Path, expected_bytes: int, expected_sha: str,
    *, opener: urllib.request.OpenerDirector, workers: int, progress_cb: Callable[[int], None],
    check_cancel: Callable[[], bool] | None, timeout: int = 45, chunk_size: int = CHUNK_SIZE,
) -> None:
    """Multi-threaded HTTP Range download with persistent chunk bitmap resume & mirror failover."""
    chunks = [(i, s, min(expected_bytes - 1, s + chunk_size - 1))
              for i, s in enumerate(range(0, expected_bytes, chunk_size))]
    completed = (_completed_chunks(state_path, expected_bytes, expected_sha, chunk_size)
                 if partial.is_file() and partial.stat().st_size == expected_bytes else set())
    if not partial.is_file() or partial.stat().st_size != expected_bytes:
        with open(_native_path(partial), 'wb') as f:
            f.truncate(expected_bytes)
        completed = set()

    lock = threading.Lock()
    done_bytes = sum((e - s + 1) for i, s, e in chunks if i in completed)
    progress_cb(done_bytes)
    native_part = _native_path(partial)

    def _save_state() -> None:
        _atomic_write_json(
            state_path,
            {'bytes': expected_bytes, 'sha256': expected_sha,
             'chunk_size': chunk_size, 'completed': sorted(completed)},
            compact=True,
        )

    def _fetch_chunk(c_idx: int, start: int, end: int) -> None:
        nonlocal done_bytes
        want = end - start + 1
        last_err: Exception | None = None
        for attempt in range(max(4, len(urls))):
            url = urls[attempt % len(urls)]
            if check_cancel and check_cancel():
                raise InterruptedError('下载已取消。')
            try:
                req = urllib.request.Request(url, headers={**_HEADERS, 'Range': f'bytes={start}-{end}'})
                with opener.open(req, timeout=min(timeout, 18) if len(urls) > 1 else timeout) as resp:
                    if resp.status != 206 or resp.headers.get('Content-Range') != f'bytes {start}-{end}/{expected_bytes}':
                        raise OSError('Download server returned an invalid Content-Range.')
                    buf = bytearray()
                    started = time.monotonic()
                    while len(buf) < want:
                        if check_cancel and check_cancel():
                            raise InterruptedError('下载已取消。')
                        piece = _read_block(resp, min(256 * 1024, want - len(buf)))
                        if not piece:
                            break
                        buf.extend(piece)
                        elapsed = time.monotonic() - started
                        if len(urls) > 1 and elapsed >= 18 and len(buf) / elapsed < 300 * 1024:
                            raise OSError('Download route stalled.')
                    if len(buf) != want:
                        raise OSError(f'分片 {c_idx} 长度不符（{len(buf)} != {want}）')
                with lock:
                    with open(native_part, 'r+b') as out:
                        out.seek(start)
                        out.write(buf)
                    completed.add(c_idx)
                    done_bytes += want
                    progress_cb(done_bytes)
                    _save_state()
                return
            except InterruptedError:
                raise
            except (OSError, IncompleteRead) as exc:
                last_err = exc
                time.sleep(min(2.5, 0.3 * (2 ** attempt)))
        raise OSError(f'分片 {c_idx} 下载失败：{last_err}')

    pending = [c for c in chunks if c[0] not in completed]
    if not pending:
        return
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(pending)))) as pool:
        for fut in as_completed([pool.submit(_fetch_chunk, i, s, e) for i, s, e in pending]):
            fut.result()


def _read_block(response, size):
    return getattr(response, 'read1', response.read)(size)


def _download_stream(
    urls: list[str], partial: Path, expected_bytes: int, *, opener: urllib.request.OpenerDirector,
    progress_cb: Callable[[int], None], check_cancel: Callable[[], bool] | None, timeout: int = 45,
    expected_sha: str | None = None,
) -> None:
    last_err: Exception | None = None
    for index, url in enumerate(urls):
        if check_cancel and check_cancel():
            raise InterruptedError('下载已取消。')
        existing = partial.stat().st_size if partial.is_file() else 0
        if existing == expected_bytes and expected_sha and _sha256_file(partial, check_cancel) == expected_sha:
            progress_cb(expected_bytes)
            return
        if existing >= expected_bytes:
            partial.unlink(missing_ok=True)
            existing = 0
        headers = dict(_HEADERS)
        if existing > 0:
            headers['Range'] = f'bytes={existing}-'
        try:
            has_alternate = index < len(urls) - 1
            with opener.open(urllib.request.Request(url, headers=headers),
                             timeout=min(timeout, 18) if has_alternate else timeout) as resp:
                if resp.status == 206:
                    if resp.headers.get('Content-Range') != f'bytes {existing}-{expected_bytes - 1}/{expected_bytes}':
                        raise OSError('Download server returned an invalid Content-Range.')
                elif resp.status == 200:
                    existing = 0
                else:
                    raise OSError(f'Unexpected download status {resp.status}.')
                written = existing
                started = time.monotonic()
                progress_cb(written)
                with open(_native_path(partial), 'ab' if existing > 0 else 'wb') as out:
                    while True:
                        if check_cancel and check_cancel():
                            raise InterruptedError('下载已取消。')
                        chunk = _read_block(resp, 256 * 1024)
                        if not chunk:
                            break
                        if written + len(chunk) > expected_bytes:
                            raise OSError('Download exceeds its expected size.')
                        out.write(chunk)
                        written += len(chunk)
                        elapsed = time.monotonic() - started
                        if has_alternate and elapsed >= 18 and (written - existing) / elapsed < 300 * 1024:
                            raise OSError('Download route stalled.')
                        progress_cb(written)
            if partial.stat().st_size != expected_bytes:
                raise OSError(f'大小不符（{partial.stat().st_size} != {expected_bytes}）')
            if expected_sha and _sha256_file(partial, check_cancel) != expected_sha:
                partial.unlink()
                raise ValueError('Download SHA-256 does not match the release catalog.')
            return
        except InterruptedError:
            raise
        except (OSError, IncompleteRead, ValueError) as exc:
            last_err = exc
    if isinstance(last_err, ValueError):
        raise last_err
    raise OSError(f'所有下载线路均失败：{last_err}')


def _download_one_file(
    item: dict, dest: Path, *, source: str, opener: urllib.request.OpenerDirector, workers: int,
    progress_cb: Callable[[int], None], route_cb: Callable[[str], None] | None = None,
    check_cancel: Callable[[], bool] | None = None, timeout: int = 45,
) -> Path:
    expected_bytes, expected_sha = int(item['bytes']), str(item['sha256']).lower()
    if dest.is_file() and dest.stat().st_size == expected_bytes:
        if _sha256_file(dest, check_cancel) == expected_sha:
            progress_cb(expected_bytes)
            return dest
        dest.unlink(missing_ok=True)

    partial = dest.with_name(dest.name + '.part')
    state_path = dest.with_name(dest.name + '.part.state.json')
    dest.parent.mkdir(parents=True, exist_ok=True)

    mirrors = item.get('mirrors', [])
    routes = candidate_urls(item['url'], source, mirrors=mirrors)
    if mirrors and normalize_source(source) != 'direct':
        ordered_urls = routes
        supports_range = workers > 1 and _probe_single(routes[0], opener, 5)[1]
    else:
        probed = probe_urls_fastest_first(routes, opener)
        ordered_urls = [u for u, _ in probed]
        supports_range = bool(probed and probed[0][1])
    if route_cb and ordered_urls:
        route_cb(_route_label(ordered_urls[0]))

    if supports_range and workers > 1 and expected_bytes >= PARALLEL_MIN_BYTES:
        try:
            _download_chunked(
                ordered_urls, partial, state_path, expected_bytes, expected_sha,
                opener=opener, workers=workers, progress_cb=progress_cb,
                check_cancel=check_cancel, timeout=timeout,
            )
            if _sha256_file(partial, check_cancel) != expected_sha:
                partial.unlink()
                state_path.unlink(missing_ok=True)
                raise OSError('Segmented download SHA-256 does not match the release catalog.')
        except InterruptedError:
            raise
        except OSError:
            supports_range = False
    else:
        supports_range = False

    if not supports_range:
        if state_path.is_file() and partial.is_file():
            completed = _completed_chunks(state_path, expected_bytes, expected_sha, CHUNK_SIZE)
            contiguous = next((i for i in range(len(completed) + 1) if i not in completed), 0)
            with partial.open('r+b') as stream:
                stream.truncate(min(expected_bytes, contiguous * CHUNK_SIZE))
        state_path.unlink(missing_ok=True)
        _download_stream(ordered_urls, partial, expected_bytes, opener=opener,
                         progress_cb=progress_cb, check_cancel=check_cancel, timeout=timeout,
                         expected_sha=expected_sha)

    state_path.unlink(missing_ok=True)
    os.replace(_native_path(partial), _native_path(dest))
    return dest


def download_and_merge_package(
    plan: dict, cache_dir: Path, *, source: str = 'auto', opener: urllib.request.OpenerDirector | None = None,
    workers: int = 4, progress: Callable[[int, int, str], None] = lambda d, t, m: None,
    route_cb: Callable[[str], None] | None = None, check_cancel: Callable[[], bool] | None = None,
    downloader: Callable[[dict, Path, Callable[[int], None]], Path] | None = None,
) -> Path:
    cache_dir = Path(cache_dir).resolve()
    cache_dir.mkdir(parents=True, exist_ok=True)
    archive_meta, parts = plan['archive'], plan['parts']
    total_bytes = int(archive_meta['bytes'])

    free_bytes = shutil.disk_usage(cache_dir).free
    need_bytes = int(total_bytes * 2.2) + 256 * 1024 * 1024
    if free_bytes < need_bytes:
        raise OSError(
            f'磁盘剩余空间不足（当前可用 {free_bytes / (1024**3):.2f} GiB，建议至少 {need_bytes / (1024**3):.2f} GiB）。'
        )

    op = opener or build_opener('system')
    part_paths: list[Path] = []
    completed_before = 0
    for idx, part in enumerate(parts, 1):
        dest = cache_dir / part['name']
        def _on_part(done: int, base: int = completed_before, name: str = part['name']) -> None:
            progress(min(total_bytes, base + done), total_bytes, f'正在下载 ({idx}/{len(parts)}) {name}')

        if downloader is not None:
            got = downloader(part, dest, _on_part)
            if got.stat().st_size != part['bytes'] or _sha256_file(got, check_cancel) != part['sha256']:
                raise ValueError(f'{part["name"]} 校验失败。')
            part_paths.append(got)
        else:
            part_paths.append(_download_one_file(
                part, dest, source=source, opener=op, workers=workers,
                progress_cb=_on_part, route_cb=route_cb, check_cancel=check_cancel,
            ))
        completed_before += int(part['bytes'])

    if len(part_paths) == 1 and part_paths[0].name == archive_meta['name']:
        return part_paths[0]

    merged = cache_dir / archive_meta['name']
    if merged.is_file() and merged.stat().st_size == total_bytes:
        if _sha256_file(merged, check_cancel) == archive_meta['sha256']:
            progress(total_bytes, total_bytes, '已复用校验通过的完整安装包')
            return merged
        merged.unlink(missing_ok=True)

    tmp_merged = merged.with_name(merged.name + '.merging')
    progress(0, total_bytes, f'正在合并 {len(part_paths)} 个分卷并核验 SHA-256…')
    digest, written = hashlib.sha256(), 0
    try:
        with open(_native_path(tmp_merged), 'wb') as out:
            for part_path in part_paths:
                with open(_native_path(part_path), 'rb') as inp:
                    while True:
                        if check_cancel and check_cancel():
                            raise InterruptedError('合并已取消。')
                        chunk = inp.read(BLOCK_SIZE)
                        if not chunk:
                            break
                        out.write(chunk)
                        digest.update(chunk)
                        written += len(chunk)
                        progress(written, total_bytes, '正在合并分卷并核验完整包 SHA-256…')
        if written != total_bytes or digest.hexdigest() != archive_meta['sha256']:
            raise ValueError('合并后的完整安装包 SHA-256 校验失败。')
        os.replace(_native_path(tmp_merged), _native_path(merged))
        # Immediately delete verified split parts to reclaim ~1x archive disk space before extraction
        for part_path in part_paths:
            if part_path != merged:
                try:
                    part_path.unlink(missing_ok=True)
                except OSError:
                    pass
        return merged
    finally:
        tmp_merged.unlink(missing_ok=True)


def _safe_zip_member(name: str) -> PurePosixPath:
    if '\\' in name or name.startswith('/') or ':' in name:
        raise ValueError(f'安装包包含非法路径：{name}')
    rel = PurePosixPath(name)
    if rel.is_absolute() or '..' in rel.parts:
        raise ValueError(f'安装包包含越界路径：{name}')
    return rel


def extract_verified_archive(
    archive_path: Path, target_dir: Path, *, expected_version: str | None = None,
    progress: Callable[[int, int, str], None] = lambda d, t, m: None, check_cancel: Callable[[], bool] | None = None,
) -> Path:
    target_dir = Path(target_dir).resolve()
    if target_dir.exists() and any(target_dir.iterdir()):
        raise FileExistsError(f'目标安装目录非空：{target_dir}，请选择新的空目录以避免覆盖旧数据。')

    target_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='.vwa-extract-', dir=target_dir.parent))
    try:
        with zipfile.ZipFile(_native_path(archive_path), 'r') as zf:
            infos = zf.infolist()
            total = max(1, len(infos))
            top_roots = {rel.parts[0] for info in infos if (rel := _safe_zip_member(info.filename)).parts}
            strip_prefix = next(iter(top_roots)) if len(top_roots) == 1 and next(iter(top_roots)) in ('VWA', 'BVWA') else None
            for idx, info in enumerate(infos, 1):
                if check_cancel and check_cancel():
                    raise InterruptedError('解压已取消。')
                rel = _safe_zip_member(info.filename)
                parts = rel.parts[1:] if (strip_prefix and rel.parts and rel.parts[0] == strip_prefix) else rel.parts
                if not parts:
                    continue
                dest = staging.joinpath(*parts)
                if not dest.resolve().is_relative_to(staging.resolve()):
                    raise ValueError(f'安装包路径越界：{info.filename}')
                if info.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, 'r') as src_f, open(_native_path(dest), 'wb') as dst_f:
                        shutil.copyfileobj(src_f, dst_f, length=1024 * 1024)
                if idx % 25 == 0 or idx == total:
                    progress(idx, total, f'正在解压安装包 ({idx}/{total})…')
        probe = MIGRATION_RULES['version_probe']
        ver_file = staging / probe['file']
        if not ver_file.is_file():
            raise ValueError('解压后的安装包缺少 version.json。')
        if expected_version:
            got_ver = str(json.loads(ver_file.read_text(encoding='utf-8-sig')).get(probe['key']) or '')
            if got_ver != expected_version.removeprefix('v'):
                raise ValueError(f'解压后的安装包版本不匹配（期望 {expected_version}，实际 {got_ver}）。')
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        os.replace(_native_path(staging), _native_path(target_dir))
        return target_dir
    except Exception:
        shutil.rmtree(_native_path(staging), ignore_errors=True)
        raise


def _rewrite_config_paths(obj, old_root: Path, new_root: Path):
    if isinstance(obj, dict):
        return {k: _rewrite_config_paths(v, old_root, new_root) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_rewrite_config_paths(v, old_root, new_root) for v in obj]
    if isinstance(obj, str) and obj and not obj.startswith(MIGRATION_RULES['config']['relative_prefix']):
        try:
            p = Path(obj)
            if p.is_absolute() and p.resolve().is_relative_to(old_root):
                return str((new_root / p.resolve().relative_to(old_root)).resolve())
        except OSError:
            pass
    return obj


def _copy_tree_merge(src: Path, dst: Path, check_cancel: Callable[[], bool] | None = None) -> int:
    copied = 0
    for root_dir, _dirs, files in os.walk(_native_path(src)):
        target_sub = dst / Path(root_dir).relative_to(Path(_native_path(src)))
        Path(_native_path(target_sub)).mkdir(parents=True, exist_ok=True)
        for fname in files:
            if check_cancel and check_cancel():
                raise InterruptedError('数据迁移已取消。')
            d_file = target_sub / fname
            if not Path(_native_path(d_file)).exists():
                shutil.copy2(_native_path(Path(root_dir) / fname), _native_path(d_file))
                copied += 1
    return copied


def _is_link(path: Path) -> bool:
    try:
        return path.is_symlink() or getattr(path, 'is_junction', lambda: False)()
    except OSError:
        return False


def _move_tree_merge(
    src: Path, dst: Path, journal: list[tuple[Path, Path, bool]],
    check_cancel: Callable[[], bool] | None = None,
) -> int:
    """Zero-copy same-drive directory/file move with LIFO rollback journal (O(1) when dst does not exist)."""
    if check_cancel and check_cancel():
        raise InterruptedError('数据迁移已取消。')
    src_n, dst_n = Path(_native_path(src)), Path(_native_path(dst))
    if not src_n.is_dir():
        return 0
    if _is_link(src):
        raise ValueError(f'迁移目录包含链接或联接，请先检查：{src.name}')
    if not dst_n.exists():
        dst_n.parent.mkdir(parents=True, exist_ok=True)
        os.rename(_native_path(src), _native_path(dst))
        journal.append((src, dst, True))
        return 1
    moved = 0
    for entry in os.scandir(_native_path(src)):
        if check_cancel and check_cancel():
            raise InterruptedError('数据迁移已取消。')
        child_src = src / entry.name
        child_dst = dst / entry.name
        if entry.is_dir(follow_symlinks=False):
            moved += _move_tree_merge(child_src, child_dst, journal, check_cancel)
        else:
            if _is_link(child_src):
                raise ValueError(f'迁移目录包含链接或联接，请先检查：{child_src.name}')
            if not Path(_native_path(child_dst)).exists():
                Path(_native_path(child_dst.parent)).mkdir(parents=True, exist_ok=True)
                os.rename(_native_path(child_src), _native_path(child_dst))
                journal.append((child_src, child_dst, False))
                moved += 1
    return moved


def _rollback_move_journal(journal: list[tuple[Path, Path, bool]]) -> None:
    for src, dst, is_dir in reversed(journal):
        try:
            src_n, dst_n = Path(_native_path(src)), Path(_native_path(dst))
            if is_dir:
                if dst_n.is_dir() and not src_n.exists():
                    src_n.parent.mkdir(parents=True, exist_ok=True)
                    os.rename(_native_path(dst), _native_path(src))
            else:
                if dst_n.is_file() and not src_n.exists():
                    src_n.parent.mkdir(parents=True, exist_ok=True)
                    os.rename(_native_path(dst), _native_path(src))
        except OSError:
            pass


def _is_vwa_locked(root: Path) -> bool:
    for rel in ('cache/VWA.lock', 'cache/BVWA.lock'):
        lock_path = root / rel
        if not lock_path.is_file():
            continue
        if os.name == 'nt':
            try:
                import msvcrt
                with open(_native_path(lock_path), 'r+b') as handle:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                return True
    return False


def _spawn_deferred_inplace_swap(old_root: Path, staged_dir: Path, auto_launch: bool) -> None:
    """When migrator runs on old_root's own python.exe, swap dirs after this process exits."""
    if os.name != 'nt':
        return
    pid = os.getpid()
    backup_dir = old_root.parent / f'{old_root.name}.old-{pid}'
    ps_path = Path(tempfile.gettempdir()) / f'vwa-inplace-swap-{pid}.ps1'
    q = lambda p: str(p).replace("'", "''")
    launch_line = (
        f"if (Test-Path -LiteralPath '{q(old_root / 'VWA.exe')}') {{ "
        f"Start-Process -FilePath '{q(old_root / 'VWA.exe')}' -WorkingDirectory '{q(old_root)}' }}\n"
        if auto_launch else ''
    )
    script = (
        f"$pidToWait = {pid}\n"
        "$deadline = (Get-Date).AddSeconds(30)\n"
        "while ((Get-Date) -lt $deadline) {\n"
        "  if (-not (Get-Process -Id $pidToWait -ErrorAction SilentlyContinue)) { break }\n"
        "  Start-Sleep -Milliseconds 250\n"
        "}\n"
        "Start-Sleep -Milliseconds 300\n"
        f"$old = '{q(old_root)}'\n"
        f"$stg = '{q(staged_dir)}'\n"
        f"$bak = '{q(backup_dir)}'\n"
        "$swapped = $false\n"
        "for ($i = 0; $i -lt 20; $i++) {\n"
        "  try {\n"
        "    if (Test-Path -LiteralPath $bak) { Remove-Item -LiteralPath $bak -Recurse -Force -ErrorAction SilentlyContinue }\n"
        "    [System.IO.Directory]::Move($old, $bak)\n"
        "    try {\n"
        "      [System.IO.Directory]::Move($stg, $old)\n"
        "      $swapped = $true\n"
        "      break\n"
        "    } catch {\n"
        "      if (-not (Test-Path -LiteralPath $old) -and (Test-Path -LiteralPath $bak)) {\n"
        "        [System.IO.Directory]::Move($bak, $old)\n"
        "      }\n"
        "      throw\n"
        "    }\n"
        "  } catch {\n"
        "    Start-Sleep -Milliseconds 300\n"
        "  }\n"
        "}\n"
        "if ($swapped) {\n"
        "  Remove-Item -LiteralPath $bak -Recurse -Force -ErrorAction SilentlyContinue\n"
        "  $stageParent = Split-Path -Parent $stg\n"
        "  if ($stageParent -and (Test-Path -LiteralPath $stageParent) -and -not (Get-ChildItem -LiteralPath $stageParent -Force)) {\n"
        "    Remove-Item -LiteralPath $stageParent -Force -ErrorAction SilentlyContinue\n"
        "  }\n"
        + launch_line +
        "}\n"
        f"Remove-Item -LiteralPath '{q(ps_path)}' -Force -ErrorAction SilentlyContinue\n"
    )
    ps_path.write_text(script, encoding='utf-8-sig')
    subprocess.Popen(
        ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', '-File', str(ps_path)],
        cwd=tempfile.gettempdir(),
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) | getattr(subprocess, 'DETACHED_PROCESS', 0),
    )


def migrate_user_data(
    source_root: Path, new_root: Path, *,
    progress: Callable[[int, int, str], None] = lambda d, t, m: None, check_cancel: Callable[[], bool] | None = None,
    preserve_target: bool = False, include_models: bool = True,
    final_root: Path | None = None, move_mode: bool = False,
    journal: list[tuple[Path, Path, bool]] | None = None,
) -> dict:
    old_root, dst_root = Path(source_root).resolve(), Path(new_root).resolve()
    rewrite_root = Path(final_root).resolve() if final_root is not None else dst_root
    move_log = journal if journal is not None else []
    migrated: dict[str, object] = {'directories': {}, 'config_migrated': False, 'qwen_weights_migrated': 0}
    total_steps, step = len(MIGRATED_DIRS) + 2, 0
    config = MIGRATION_RULES['config']
    old_cfg_path, new_cfg_path = (root / config['file'] for root in (old_root, dst_root))
    new_example = dst_root / config['example_file']
    if old_cfg_path.is_file():
        try:
            old_cfg = json.loads(old_cfg_path.read_text(encoding='utf-8-sig'))
            base_cfg = (json.loads(new_example.read_text(encoding='utf-8-sig')) if new_example.is_file()
                        else (json.loads(new_cfg_path.read_text(encoding='utf-8-sig')) if new_cfg_path.is_file() else {}))
            if final_root is not None and (not isinstance(old_cfg, dict) or not isinstance(base_cfg, dict)):
                raise ValueError('无法安全迁移配置，旧版未更改。')
            if isinstance(old_cfg, dict) and isinstance(base_cfg, dict):
                merged = dict(base_cfg)
                for key, val in old_cfg.items():
                    if key.casefold() not in _INTERNAL_CONFIG_KEYS:
                        merged[key] = _rewrite_config_paths(val, old_root, rewrite_root)
                if preserve_target and new_cfg_path.is_file():
                    existing = json.loads(new_cfg_path.read_text(encoding='utf-8-sig'))
                    if not isinstance(existing, dict):
                        raise ValueError('无法读取当前设置。')
                    merged.update(existing)
                _atomic_write_json(new_cfg_path, merged)
                migrated['config_migrated'] = True
        except (OSError, ValueError):
            if final_root is not None:
                raise
    step += 1
    progress(step, total_steps, '已迁移个人设置与配置')

    for rel in MIGRATED_DIRS:
        if not include_models and rel == MIGRATION_RULES["directories"]["optional"]:
            continue
        if (old_root / rel).is_dir():
            if move_mode:
                migrated['directories'][rel] = _move_tree_merge(old_root / rel, dst_root / rel, move_log, check_cancel)
            else:
                migrated['directories'][rel] = _copy_tree_merge(old_root / rel, dst_root / rel, check_cancel)
        step += 1
        progress(step, total_steps, f'已迁移 {rel}')

    state_files = 0
    for rel in MIGRATION_RULES['state_json']:
        if check_cancel and check_cancel():
            raise InterruptedError('数据迁移已取消。')
        source, target = old_root / rel, dst_root / rel
        if not source.is_file() or target.exists():
            continue
        raw = source.read_bytes()
        try:
            data = json.loads(raw.decode('utf-8-sig'))
            data = _rewrite_config_paths(data, old_root, rewrite_root)
            raw = (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
        except (UnicodeError, ValueError):
            pass
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('xb') as stream:
            stream.write(raw)
        state_files += 1
    migrated['state_files_migrated'] = state_files

    if move_mode:
        migrated['base_model_files_migrated'] = sum(
            _move_tree_merge(old_root / r, dst_root / r, move_log, check_cancel)
            for r in (BASE_MODEL_DIRS if include_models else ()) if (old_root / r).is_dir()
        )
    else:
        migrated['base_model_files_migrated'] = sum(_copy_tree_merge(old_root / r, dst_root / r, check_cancel)
            for r in (BASE_MODEL_DIRS if include_models else ()) if (old_root / r).is_dir())
    qwen_copied = 0
    for rel in (QWEN_WEIGHT_FILES if include_models else ()):
        src_w, dst_w = old_root / rel, dst_root / rel
        if src_w.is_file() and not dst_w.is_file():
            dst_w.parent.mkdir(parents=True, exist_ok=True)
            if move_mode:
                os.rename(_native_path(src_w), _native_path(dst_w))
                move_log.append((src_w, dst_w, False))
            else:
                shutil.copy2(_native_path(src_w), _native_path(dst_w))
            qwen_copied += 1
    migrated['qwen_weights_migrated'] = qwen_copied
    progress(total_steps, total_steps, '用户数据迁移完成')
    receipt = {
        'schema_version': 1, 'mode': 'in_place_move' if move_mode else 'copy',
        'migrated_at': datetime.now(timezone.utc).isoformat(),
        'source_root': str(old_root), 'source_version': installed_version(old_root),
        'target_root': str(rewrite_root), 'target_version': installed_version(dst_root), 'summary': migrated}
    receipt_path = dst_root / RECEIPT_REL
    _atomic_write_json(receipt_path, receipt)
    return receipt


def launch_migrated_app(new_root: Path) -> bool:
    root = Path(new_root).resolve()
    env = dict(os.environ, PYTHONUTF8='1', PYTHONNOUSERSITE='1')
    env.pop('VWA_LAUNCHER_PID', None)
    env.pop('BVWA_LAUNCHER_PID', None)
    env.pop('VWA_ROOT', None)
    env.pop('BVWA_ROOT', None)
    if (root / 'VWA.exe').is_file():
        subprocess.Popen([str(root / 'VWA.exe')], cwd=str(root), env=env)
        return True
    entry = root / 'src/launch.py'
    if not entry.is_file():
        entry = root / 'launch.py'
    if entry.is_file():
        subprocess.Popen([sys.executable, '-B', str(entry), '--desktop'], cwd=str(root), env=env)
        return True
    return False


def estimate_migration_bytes(old_root: Path) -> int:
    total = sum((old_root / rel).stat().st_size for rel in QWEN_WEIGHT_FILES if (old_root / rel).is_file())
    def reject_link(path):
        if path.is_symlink() or getattr(path, 'is_junction', lambda: False)():
            raise ValueError(f'迁移目录包含链接或联接，请先检查：{path.name}')

    for rel in (*MIGRATED_DIRS, *BASE_MODEL_DIRS):
        root = old_root / rel
        reject_link(root)
        for current, dirs, names in os.walk(_native_path(root)):
            for name in (*dirs, *names):
                reject_link(Path(current) / name)
            total += sum((Path(current) / name).stat().st_size for name in names)
    return total


def _core_smoke(root: Path, progress) -> None:
    python = root / 'dependencies/vocal2midi/python/python.exe'
    entry = root / 'src/launch.py'
    if not all(p.is_file() for p in (python, entry, root / 'VWA.exe', root / 'src/vwa/__init__.py')):
        raise ValueError('Core 安装包不包含完整的 Windows 桌面程序。')
    progress(0, 1, '正在验证新版能否启动，旧版保留不动。')
    env = {key: val for key, val in os.environ.items() if not key.startswith(('VWA_', 'BVWA_'))}
    env.update(QT_QPA_PLATFORM='offscreen', PYTHONUTF8='1', PYTHONNOUSERSITE='1',
               VWA_TESTING='1', BVWA_TESTING='1')
    if os.name == 'nt':
        env.setdefault('QT_QPA_FONTDIR', str(Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Fonts'))
    proc = subprocess.run([str(python), '-B', str(entry), '--smoke-test', '--software'],
                          cwd=str(root), env=env, capture_output=True, timeout=90,
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if proc.returncode:
        raise RuntimeError(f'新版启动验证未通过（退出码 {proc.returncode}），旧版仍可使用。')


def run_migration(
    source_root: Path, target_version: str, target_dir: Path, *, variant: str = 'auto', source: str = 'auto',
    auto_launch: bool = True, progress: Callable[[int, int, str], None] = lambda d, t, m: None,
    route_cb: Callable[[str], None] | None = None, check_cancel: Callable[[], bool] | None = None,
    reader: Callable[[str, str], dict] | None = None,
    downloader: Callable[[dict, Path, Callable[[int], None]], Path] | None = None,
    expected_asset_sha: str | None = None,
    in_place: bool = False,
) -> dict:
    old_root = Path(source_root).resolve()
    prefs = load_network_preferences(old_root)
    resolved_source = normalize_source(source if source else prefs['source'])
    opener = build_opener(prefs['proxy_mode'], prefs['proxy_url'])
    target = old_root if in_place else Path(target_dir).resolve()
    if in_place:
        if _is_vwa_locked(old_root):
            raise OSError('旧版 VWA 正在运行（检测到活动锁文件），请先完全关闭 VWA 后重试。')
    else:
        if target.is_relative_to(old_root) or old_root.is_relative_to(target):
            raise ValueError('新版目录必须与旧版分开，且不能互相包含。')
        if target.exists() and (not target.is_dir() or any(target.iterdir())):
            raise FileExistsError('新版目录已有内容；请另选空目录。')
    modern = is_core_era(target_version)
    if modern and _version_key(target_version) <= _version_key(installed_version(old_root)):
        raise ValueError('只能更新到比当前版本新的 Windows 安装包。')
    resolved_variant = detect_install_variant(old_root) if variant == 'auto' else variant
    progress(0, 100, '正在读取官方发行清单。')
    plan = fetch_portable_plan(target_version, resolved_variant, source=resolved_source, reader=reader, opener=opener)
    if expected_asset_sha and expected_asset_sha != plan['archive']['sha256']:
        raise ValueError('发行包已变化，请刷新后重新确认。')
    target.parent.mkdir(parents=True, exist_ok=True)
    cache_dir = (
        old_root.parent / f'.vwa-upgrade-cache-{plan["version"]}-{plan["variant"]}'
        if in_place else old_root / 'cache/updates' / f'full-{plan["version"]}-{plan["variant"]}'
    )
    archive = download_and_merge_package(
        plan, cache_dir, source=resolved_source, opener=opener, workers=prefs['workers'],
        progress=progress, route_cb=route_cb, check_cancel=check_cancel, downloader=downloader,
    )
    if in_place:
        with zipfile.ZipFile(_native_path(archive)) as zf:
            unpacked = sum(info.file_size for info in zf.infolist())
        if modern and unpacked > MIGRATION_RULES['portable_variants'][plan['variant']]['max_uncompressed_mib'] * 1024**2:
            raise ValueError('安装包解压大小超过该版本上限。')
        # Zero-copy in-place move needs only the new app's unpacked size (0 bytes duplicate user data/models!)
        needed = unpacked + 128 * 1024**2
        if shutil.disk_usage(old_root.parent).free < needed:
            raise OSError(f'磁盘空间不足：原地解包还需约 {needed / 1024**3:.2f} GiB。')
        stage_root = Path(tempfile.mkdtemp(prefix='.vwa-inplace-', dir=_native_path(old_root.parent)))
        staged = stage_root / 'VWA'
        move_journal: list[tuple[Path, Path, bool]] = []
        deferred_swap = False
        try:
            extract_verified_archive(archive, staged, expected_version=plan['version'],
                                     progress=progress, check_cancel=check_cancel)
            # Reclaim merged zip immediately after verified extraction
            shutil.rmtree(_native_path(cache_dir), ignore_errors=True)
            if modern:
                manifest = staged / 'dependencies/manifest.json'
                inventory = staged / 'release-inventory.json'
                if (not manifest.is_file() or _sha256_file(manifest, check_cancel) != plan['runtime_sha256']
                        or not inventory.is_file()
                        or json.loads(inventory.read_text(encoding='utf-8-sig')).get('variant') != plan['variant']):
                    raise ValueError('安装包的运行库或包类型与发行清单不符。')
                _core_smoke(staged, progress)
            if check_cancel and check_cancel():
                raise InterruptedError('更新已取消。')

            # Zero-copy move user data & models from old_root into staged (full rollback on failure!)
            receipt = migrate_user_data(
                old_root, staged, progress=progress, check_cancel=check_cancel,
                final_root=old_root, move_mode=True, journal=move_journal,
            )
            receipt['startup_verified'] = bool(modern)
            clear_handoff(old_root)

            # If this Python interpreter itself lives inside old_root, defer atomic dir swap until exit
            self_locked = False
            try:
                self_locked = Path(sys.executable).resolve().is_relative_to(old_root)
            except OSError:
                self_locked = False

            if self_locked and os.name == 'nt':
                receipt['mode'] = 'in_place_move_deferred'
                receipt['deferred_swap'] = True
                receipt['launched'] = bool(auto_launch)
                _atomic_write_json(staged / RECEIPT_REL, receipt)
                _spawn_deferred_inplace_swap(old_root, staged, auto_launch)
                deferred_swap = True
                return receipt

            _atomic_write_json(staged / RECEIPT_REL, receipt)
            backup_dir = old_root.parent / f'{old_root.name}.old-{os.getpid()}'
            if backup_dir.exists():
                shutil.rmtree(_native_path(backup_dir), ignore_errors=True)
            os.rename(_native_path(old_root), _native_path(backup_dir))
            try:
                os.rename(_native_path(staged), _native_path(old_root))
            except BaseException:
                if not old_root.exists() and backup_dir.exists():
                    try:
                        os.rename(_native_path(backup_dir), _native_path(old_root))
                    except OSError:
                        logging.getLogger(__name__).exception('Could not restore the previous installation directory')
                raise
            shutil.rmtree(_native_path(backup_dir), ignore_errors=True)
            shutil.rmtree(_native_path(stage_root), ignore_errors=True)
        except BaseException:
            if not deferred_swap:
                _rollback_move_journal(move_journal)
                if not any(dst.exists() and not src.exists() for src, dst, _ in move_journal):
                    shutil.rmtree(_native_path(stage_root), ignore_errors=True)
            raise
        new_root = old_root
    elif modern:
        # Plan with actual uncompressed size, including the data copied alongside the old install.
        with zipfile.ZipFile(_native_path(archive)) as zf:
            unpacked = sum(info.file_size for info in zf.infolist())
        if unpacked > MIGRATION_RULES['portable_variants'][plan['variant']]['max_uncompressed_mib'] * 1024**2:
            raise ValueError('安装包解压大小超过该版本上限。')
        needed = unpacked + estimate_migration_bytes(old_root) + 128 * 1024**2
        if shutil.disk_usage(target.parent).free < needed:
            raise OSError(f'新版所在磁盘空间不足：解包和迁移还需约 {needed / 1024**3:.2f} GiB。')
        with tempfile.TemporaryDirectory(prefix='.vwa-upgrade-', dir=_native_path(target.parent),
                                         ignore_cleanup_errors=True) as stage:
            staged = extract_verified_archive(archive, target.parent / Path(stage).name / 'VWA', expected_version=plan['version'],
                                              progress=progress, check_cancel=check_cancel)
            manifest = staged / 'dependencies/manifest.json'
            inventory = staged / 'release-inventory.json'
            if (not manifest.is_file() or _sha256_file(manifest, check_cancel) != plan['runtime_sha256']
                    or not inventory.is_file()
                    or json.loads(inventory.read_text(encoding='utf-8-sig')).get('variant') != plan['variant']):
                raise ValueError('安装包的运行库或包类型与发行清单不符。')
            receipt = migrate_user_data(old_root, staged, progress=progress,
                                        check_cancel=check_cancel, final_root=target)
            _core_smoke(staged, progress)
            if check_cancel and check_cancel():
                raise InterruptedError('更新已取消。')
            if target.exists() and (not target.is_dir() or any(target.iterdir())):
                raise FileExistsError('新版目录已有内容；旧版未更改。')
            receipt['startup_verified'] = True
            _atomic_write_json(staged / RECEIPT_REL, receipt)
            if target.is_dir():
                target.rmdir()  # Never remove non-empty or concurrently populated destinations.
            os.rename(_native_path(staged), _native_path(target))
        new_root = target
    else:
        new_root = extract_verified_archive(
            archive, target, expected_version=plan['version'], progress=progress, check_cancel=check_cancel,
        )
        receipt = migrate_user_data(old_root, new_root, progress=progress, check_cancel=check_cancel)
    clear_handoff(old_root)
    try:
        receipt['launched'] = launch_migrated_app(new_root) if auto_launch else False
    except OSError:
        if not modern:
            raise
        receipt['launched'] = False
    return receipt


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='VWA Full-Package Downloader & Data Migrator (CLI)')
    parser.add_argument('--source-root', type=Path, default=Path(__file__).resolve().parents[3])
    parser.add_argument('--target-version', required=True)
    parser.add_argument('--target-dir', type=Path, default=None)
    parser.add_argument('--variant', choices=('auto', *VARIANTS), default='auto')
    parser.add_argument('--source', default='auto')
    parser.add_argument('--in-place', action='store_true')
    parser.add_argument('--no-launch', action='store_true')
    args = parser.parse_args(argv)
    target_dir = args.source_root if args.in_place else (args.target_dir or default_target_directory(args.source_root, args.target_version))
    receipt = run_migration(
        args.source_root, args.target_version, target_dir, variant=args.variant, source=args.source,
        auto_launch=not args.no_launch, in_place=args.in_place,
        progress=lambda d, t, m: print(f'[{int(d * 100 / max(1, t)):3d}%] {m}', flush=True),
    )
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
