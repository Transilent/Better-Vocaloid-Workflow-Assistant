"""Zero-cycle atomic JSON, file locking, hashing, safe tree checks, and cancellation helpers."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from copy import deepcopy
import datetime as dt
import errno
from functools import lru_cache
import hashlib
from importlib import import_module
import json
try:
    import orjson as _orjson
    # Restricted portable installs can expose a namespace without the extension.
    if not hasattr(_orjson, 'dumps'):
        _orjson = None
except (ImportError, PermissionError):
    _orjson = None
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
from typing import Any
import uuid
import weakref

from vwa.app.vwa_paths import is_link_reparse, native_path
from vwa import installation_file

_ATOMIC_LOCKS = weakref.WeakValueDictionary()
_ATOMIC_GUARD = threading.Lock()
_EXPORT_IMPORT_LOCK = threading.Lock()
_FILE_HASH_LOCK = threading.Lock()
_FILE_HASH_CACHE: dict[tuple, str] = {}
_FILE_HASH_MAX = 2048


class SidecarBusy(BlockingIOError):
    """Another process holds the first byte of the agreed sidecar."""


class FutureSchemaError(ValueError):
    """Raised when an on-disk document uses a newer schema version than supported."""


_SEMVER_RE = re.compile(r'^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$')


def semver_key(value: str):
    """Canonical SemVer 2.0 sort key (prerelease < stable release)."""
    if not isinstance(value, str):
        raise ValueError('发布版本号无效。')
    match = _SEMVER_RE.fullmatch(value.strip())
    if not match:
        raise ValueError('发布版本号无效。')
    core = tuple(int(part) for part in match.groups()[:3])
    suffix = match[4]
    return core + (
        1 if suffix is None else 0,
        tuple((0, int(part)) if part.isdigit() else (1, part) for part in (suffix or '').split('.')),
    )


def file_stamp(path):
    try:
        info = os.stat(native_path(path))
    except FileNotFoundError:
        return None
    return info.st_mtime_ns, info.st_size


class StatCache:
    """Small thread-safe cache whose values belong to callers."""

    def __init__(self):
        self._entries = {}
        self._lock = threading.Lock()

    def read(self, key, paths, load):
        with self._lock:
            try:
                stamps = tuple(file_stamp(path) for path in paths)
            except OSError:
                return load()
            entry = self._entries.get(key)
            if entry is not None and entry[0] == stamps:
                return deepcopy(entry[1])
            value = load()
            if len(self._entries) >= 32:
                self._entries.pop(next(iter(self._entries)))
            self._entries[key] = (stamps, deepcopy(value))
            return value

    def invalidate(self, key):
        with self._lock:
            self._entries.pop(key, None)


_VERSION_CACHE = StatCache()


def installation_version_data(root):
    path = installation_file(root, 'version.json')
    return _VERSION_CACHE.read(path, (path,), lambda: json.loads(path.read_text(encoding='utf-8-sig')))


@lru_cache(maxsize=16)
def bundled_export_module(root, name):
    """Load an existing export runtime module without leaving it on sys.path."""
    from vwa.app.vwa_paths import export_runtime_dir
    runtime = export_runtime_dir(root, required=name.split('.')[0] + '/__init__.py')
    if runtime is None:
        raise ImportError("VWA export runtime is missing")
    with _EXPORT_IMPORT_LOCK:
        path = str(runtime)
        inserted = path not in sys.path
        if inserted:
            sys.path.insert(0, path)
        try:
            module = import_module(name)
            if not Path(module.__file__).resolve().is_relative_to(runtime):
                raise ImportError("module is not from the VWA export runtime")
            return module
        finally:
            if inserted:
                sys.path.remove(path)


_HELD_SIDECARS = threading.local()


def _sidecar_held_map() -> dict[str, int]:
    held = getattr(_HELD_SIDECARS, "held", None)
    if held is None:
        held = {}
        _HELD_SIDECARS.held = held
    return held


def _parent_is_writable(path) -> bool:
    parent = Path(os.path.abspath(os.fspath(path))).parent
    try:
        return parent.is_dir() and os.access(str(parent), os.W_OK)
    except OSError:
        return False


def _is_transient_sidecar_error(error: OSError, path) -> bool:
    winerror = getattr(error, "winerror", None)
    if winerror in (32, 33):
        return True
    if winerror == 5 and _parent_is_writable(path):
        return True
    return False


@contextmanager
def exclusive_sidecar(path, *, create=True, blocking=False, timeout: float | None = 15.0,
                      cancel=lambda: None):
    """Use the existing one-byte lock protocol; caller owns path validation.

    Probes use create=False so listing jobs never creates or updates a lock.
    The sidecar stays in place after release: unlinking it can split ownership.
    Same-thread nested acquisitions re-enter via a thread-local counter so
    re-entrant writers never self-deadlock, while probe calls still see busy.
    """
    lock_key = os.path.normcase(os.path.abspath(os.fspath(path)))
    held = _sidecar_held_map()
    if held.get(lock_key, 0) > 0:
        if not create and not blocking:
            raise SidecarBusy("Sidecar lock is held by current thread")
        held[lock_key] += 1
        try:
            yield
        finally:
            held[lock_key] -= 1
            if held[lock_key] <= 0:
                held.pop(lock_key, None)
        return

    if os.name == "nt":
        import msvcrt

        def acquire(stream):
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)

        def release(stream):
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        def acquire(stream):
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        def release(stream):
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

    deadline = None if timeout is None else time.monotonic() + max(0., timeout)

    def retry(error):
        if not blocking:
            raise SidecarBusy(str(error)) from error
        cancel()
        remaining = 0.05 if deadline is None else deadline - time.monotonic()
        if remaining <= 0:
            raise SidecarBusy(str(error)) from error
        time.sleep(min(0.05, remaining))

    nonblocking_av_tries = 0
    while True:
        try:
            stream = open(native_path(path), "a+b" if create else "r+b")
            break
        except OSError as error:
            if not _is_transient_sidecar_error(error, path):
                raise
            if not blocking and create and getattr(error, "winerror", None) == 5 and nonblocking_av_tries < 4:
                nonblocking_av_tries += 1
                time.sleep(0.02 * nonblocking_av_tries)
                continue
            retry(error)
    with stream:
        while True:
            stream.seek(0)
            try:
                acquire(stream)
                break
            except OSError as error:
                winerror = getattr(error, "winerror", None)
                if (
                    not _is_transient_sidecar_error(error, path) if winerror is not None else
                    error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK, errno.EWOULDBLOCK)
                ):
                    raise
                retry(error)
        held[lock_key] = held.get(lock_key, 0) + 1
        try:
            if create and stream.seek(0, os.SEEK_END) == 0:
                stream.write(b"0")
                stream.flush()
            yield
        finally:
            held[lock_key] = held.get(lock_key, 1) - 1
            if held[lock_key] <= 0:
                held.pop(lock_key, None)
            stream.seek(0)
            release(stream)


def locked(job) -> bool:
    """Return True if *job/run.lock* is currently held by another active run."""
    path = Path(job) / "run.lock"
    try:
        with exclusive_sidecar(path, create=False):
            pass
        return False
    except SidecarBusy:
        return True
    except OSError as error:
        return getattr(error, 'winerror', None) in (32, 33)


def checked_tree(path, boundary) -> Path:
    """Refuse links/junctions before any recursive operation; never follow them."""
    path, boundary = Path(os.path.abspath(path)), Path(boundary).resolve()
    resolved = path.resolve()
    if resolved == boundary or not resolved.is_relative_to(boundary):
        raise ValueError("清理目标超出允许的目录。")
    for candidate in (path, *path.parents):
        if candidate == boundary:
            break
        try:
            info = os.lstat(native_path(candidate))
        except FileNotFoundError:
            continue
        if is_link_reparse(info, native_path(candidate)):
            raise ValueError("目录包含链接或重解析点，已跳过清理。")
    if os.path.isdir(native_path(path)):
        def raise_walk_error(error):
            raise error

        for directory, dirs, files in os.walk(native_path(path), followlinks=False, onerror=raise_walk_error):
            for name in dirs + files:
                candidate = os.path.join(directory, name)
                if is_link_reparse(os.lstat(candidate), candidate):
                    raise ValueError("目录包含链接或重解析点，已跳过清理。")
    return path


def file_hash(path, *, check=None) -> str:
    digest = hashlib.sha256()
    with open(native_path(path), "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            if check is not None and check():
                raise InterruptedError("已取消文件校验。")
            digest.update(block)
    return digest.hexdigest()


def cached_file_hash(path, stat_result=None, *, check=None) -> str:
    """Stat-fingerprinted SHA-256 cache; invalidates immediately on any file edit."""
    target = Path(path)
    st = stat_result if stat_result is not None else os.stat(native_path(target))
    key = (str(target), st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino)
    with _FILE_HASH_LOCK:
        hit = _FILE_HASH_CACHE.get(key)
    if hit is not None:
        return hit
    digest = file_hash(target, check=check)
    with _FILE_HASH_LOCK:
        if len(_FILE_HASH_CACHE) >= _FILE_HASH_MAX:
            for stale_key in list(_FILE_HASH_CACHE.keys())[: _FILE_HASH_MAX // 2]:
                _FILE_HASH_CACHE.pop(stale_key, None)
        _FILE_HASH_CACHE[key] = digest
    return digest


def clear_file_hash_cache() -> None:
    with _FILE_HASH_LOCK:
        _FILE_HASH_CACHE.clear()


def fast_json_loads(raw: bytes | bytearray | memoryview | str):
    """Parse UTF-8/UTF-8-BOM JSON using orjson when available, falling back to stdlib json."""
    if isinstance(raw, (bytes, bytearray, memoryview)):
        data = bytes(raw) if not isinstance(raw, bytes) else raw
        if data.startswith(b"\xef\xbb\xbf"):
            data = data[3:]
        if _orjson is not None:
            try:
                return _orjson.loads(data)
            except ValueError:
                pass
        return json.loads(data.decode("utf-8"))
    text = raw[1:] if isinstance(raw, str) and raw.startswith("\ufeff") else raw
    if _orjson is not None:
        try:
            return _orjson.loads(text)
        except ValueError:
            pass
    return json.loads(text)


def _has_nonfinite_float(obj) -> bool:
    """Fast iterative check for NaN/Inf floats without rebuilding JSON strings."""
    import math

    stack = [obj]
    while stack:
        cur = stack.pop()
        t = type(cur)
        if t is float:
            if not math.isfinite(cur):
                return True
        elif t is dict:
            stack.extend(cur.values())
        elif t is list or t is tuple:
            stack.extend(cur)
        elif isinstance(cur, float) and not math.isfinite(cur):
            return True
    return False


def fast_json_dumps_bytes(data, *, indent: bool = False, sort_keys: bool = False) -> bytes:
    """Serialize strict JSON (no NaN/Infinity) to UTF-8 bytes via orjson with stdlib fallback."""
    if _orjson is not None:
        option = 0
        if indent:
            option |= _orjson.OPT_INDENT_2
        if sort_keys:
            option |= _orjson.OPT_SORT_KEYS
        try:
            encoded = _orjson.dumps(data, option=option)
            # orjson silently converts non-finite floats to null. Only scan when
            # the output actually contains null, and never re-serialize the JSON.
            if b'null' in encoded and _has_nonfinite_float(data):
                raise ValueError('Out of range float values are not JSON compliant')
            return encoded
        except TypeError:
            pass
    if indent:
        text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=sort_keys, allow_nan=False)
    else:
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=sort_keys, allow_nan=False)
    return text.encode("utf-8")


def fingerprint(data) -> str:
    return hashlib.sha256(fast_json_dumps_bytes(data, sort_keys=True)).hexdigest()


def _replace_with_retry(source, target) -> None:
    target_native = native_path(target)
    source_native = native_path(source)
    for attempt in range(10):
        try:
            os.replace(source_native, target_native)
            return
        except OSError as error:
            if os.name != "nt" or getattr(error, "winerror", None) not in (5, 32, 33) or attempt == 9:
                raise
            time.sleep(min(0.35, 0.02 * 2**attempt))


replace_file = _replace_with_retry


def _write_temp_and_replace(path: Path, payload: bytes, *, before_replace=None) -> None:
    name = None
    replaced = False
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=native_path(path.parent),
            prefix=path.name + ".",
            suffix=".tmp",
            delete=False,
        ) as stream:
            name = stream.name
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if before_replace is not None:
            before_replace()
        _replace_with_retry(name, path)
        replaced = True
    finally:
        if name and not replaced:
            try:
                os.unlink(name)
            except OSError:
                pass


def _rotate_backups(path: Path, backups: int) -> None:
    if backups <= 0 or not os.path.isfile(native_path(path)):
        return
    for index in range(backups, 1, -1):
        older = path.with_name(f"{path.name}.bak-{index}")
        newer = path.with_name(f"{path.name}.bak-{index - 1}")
        if os.path.isfile(native_path(newer)):
            _replace_with_retry(newer, older)
    try:
        with open(native_path(path), "rb") as stream:
            existing = stream.read()
    except FileNotFoundError:
        return
    _write_temp_and_replace(path.with_name(f"{path.name}.bak-1"), existing)


def _atomic_lock(path: Path) -> threading.RLock:
    key = str(path.absolute()).casefold()
    with _ATOMIC_GUARD:
        lock = _ATOMIC_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _ATOMIC_LOCKS[key] = lock
        return lock


def atomic_write_bytes(path, data: bytes | bytearray | memoryview, *, backups: int = 0, before_replace=None) -> None:
    payload = data if isinstance(data, bytes) else bytes(data)
    target = Path(path)
    Path(native_path(target.parent)).mkdir(parents=True, exist_ok=True)
    with _atomic_lock(target):
        if int(backups) > 0:
            _rotate_backups(target, int(backups))
        _write_temp_and_replace(target, payload, before_replace=before_replace)


def atomic_json(path, data, *, backups: int = 0) -> None:
    payload = fast_json_dumps_bytes(data, indent=True)
    atomic_write_bytes(path, payload, backups=backups)


def _write_json(path, data) -> None:
    atomic_json(path, data)


def preserve_corrupt_file(path) -> Path | None:
    target = Path(path)
    if not os.path.isfile(native_path(target)):
        return None
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = target.with_name(f"{target.name}.corrupt-{stamp}")
    if os.path.exists(native_path(candidate)):
        candidate = target.with_name(f"{target.name}.corrupt-{stamp}-{uuid.uuid4().hex[:6]}")
    with _atomic_lock(target):
        if not os.path.isfile(native_path(target)):
            return None
        _replace_with_retry(target, candidate)
        return candidate


def read_json_with_recovery(path, *, backups: int = 2, validator=None) -> tuple[dict | None, str]:
    target = Path(path)
    candidates: list[tuple[str, Path]] = [("primary", target)]
    for index in range(1, max(0, int(backups)) + 1):
        candidates.append((f"bak-{index}", target.with_name(f"{target.name}.bak-{index}")))

    primary_corrupt = False
    for source, candidate in candidates:
        if not os.path.isfile(native_path(candidate)):
            continue
        try:
            text = candidate.read_text(encoding="utf-8-sig")
            parsed = fast_json_loads(text)
            if validator is None:
                valid = isinstance(parsed, dict)
            else:
                valid = bool(validator(parsed))
        except FutureSchemaError:
            if source == "primary":
                return parsed, "future_schema"
            continue
        except (OSError, UnicodeError, ValueError, TypeError):
            valid = False
        if not valid:
            if source == "primary":
                primary_corrupt = True
            continue
        if source != "primary":
            bak_bytes = candidate.read_bytes()
            if primary_corrupt and os.path.isfile(native_path(target)):
                preserve_corrupt_file(target)
            try:
                atomic_write_bytes(target, bak_bytes, backups=0)
            except OSError:
                pass
        return parsed, source
    return (None, "corrupt") if primary_corrupt else (None, "missing")


def cleanup_stale_temp_files(directories, max_age_seconds=3600, *, check=None):
    """Remove stale temporary files left by atomic JSON writes."""
    cutoff = time.time() - max_age_seconds
    for directory in directories:
        try:
            with os.scandir(native_path(directory)) as entries:
                for entry in entries:
                    if check is not None and check():
                        return
                    if not re.search(r'\.json\.[a-z0-9_]{8}\.tmp$', entry.name):
                        continue
                    try:
                        info = entry.stat(follow_symlinks=False)
                        if stat.S_ISREG(info.st_mode) and info.st_mtime <= cutoff and not is_link_reparse(info, entry.path):
                            os.unlink(entry.path)
                    except OSError:
                        continue
        except OSError:
            continue


class PausedError(InterruptedError):
    """Raised when a preparation task is safely paused at a resumable checkpoint."""


def hard_cancellation_requested(job) -> bool:
    job = Path(job)
    if Path(native_path(job / "cancel.flag")).exists():
        return True
    token = os.environ.get("VWA_RUN_CANCEL_TOKEN", "")
    return bool(re.fullmatch(r"[a-f0-9]{32}", token) and Path(native_path(job / f".cancel-{token}.flag")).exists())


def pause_requested(job) -> bool:
    job = Path(job)
    if Path(native_path(job / "pause.flag")).exists():
        return True
    token = os.environ.get("VWA_RUN_CANCEL_TOKEN", "")
    return bool(re.fullmatch(r"[a-f0-9]{32}", token) and Path(native_path(job / f".pause-{token}.flag")).exists())


def cancellation_requested(job) -> bool:
    return hard_cancellation_requested(job) or pause_requested(job)


def cancelled(job) -> None:
    if hard_cancellation_requested(job):
        raise InterruptedError("已取消任务；已完成的步骤可以继续使用。")
    if pause_requested(job):
        raise PausedError("已安全暂停任务；已完成的中间步骤已保留，可随时继续。")


def preserve_changed_file(job, path, expected_sha256=None, replacement_sha256=None):
    """Keep edits before regenerating an output; intact generated files need no copy."""
    job, path = Path(job).resolve(), Path(path).absolute()
    checked_tree(path, job)
    if not path.is_file() or path.stat().st_size == 0:
        return None
    current = file_hash(path)
    if current in (expected_sha256, replacement_sha256):
        return None
    stamp = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%y%m%d-%H%M%S")
    backup = job / "backups" / (stamp + "-" + uuid.uuid4().hex[:6] + "_" + path.stem[:60] + path.suffix)
    checked_tree(backup, job)
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, backup)
    if file_hash(backup) != current or file_hash(path) != current:
        raise OSError("备份期间文件发生变化，请重试：" + path.name)
    relative = backup.relative_to(job).as_posix()
    print("已保留原文件：" + relative, flush=True)
    return relative


def _clear_readonly(func, path, _exc_info):
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        func(path)
    except OSError:
        pass


def safe_rmtree(path, *, retries: int = 6, base_delay: float = 0.04) -> bool:
    """Remove a directory tree with bounded retry for transient Windows AV/handle locks."""
    target = Path(native_path(path))
    if not target.exists():
        return True
    for attempt in range(max(1, int(retries))):
        try:
            shutil.rmtree(target, onerror=_clear_readonly)
            if not target.exists():
                return True
        except FileNotFoundError:
            return True
        except OSError:
            pass
        if attempt + 1 < retries:
            time.sleep(min(0.4, base_delay * (2 ** attempt)))
    return not target.exists()


def rmtree_checked(path, *, retries: int = 5, base_delay: float = 0.08) -> None:
    """Remove a directory tree with bounded Windows lock retries, raising if still present."""
    target = Path(path)
    if not target.exists():
        return
    last_error = None
    for attempt in range(max(1, int(retries))):
        try:
            shutil.rmtree(native_path(target), onerror=_clear_readonly)
            if not target.exists():
                return
        except FileNotFoundError:
            return
        except OSError as exc:
            last_error = exc
        if attempt + 1 < retries:
            time.sleep(min(0.4, base_delay * (2 ** attempt)))
    if target.exists():
        if last_error is not None:
            raise last_error
        raise OSError(errno.EBUSY, f"无法删除目录（文件正被占用）：{target}")


def sweep_stale_tempdirs(parent, prefixes: tuple[str, ...], *, max_age_seconds: float = 900.0) -> int:
    """Best-effort cleanup of old leftover worker temp directories."""
    root = Path(parent)
    if not root.is_dir():
        return 0
    now = time.time()
    removed = 0
    try:
        entries = list(root.iterdir())
    except OSError:
        return 0
    for entry in entries:
        if not entry.is_dir():
            continue
        if prefixes and not any(entry.name.startswith(prefix) for prefix in prefixes):
            continue
        try:
            age = now - entry.stat().st_mtime
        except OSError:
            continue
        if age >= max_age_seconds and safe_rmtree(entry, retries=1, base_delay=0.0):
            removed += 1
    return removed


@contextmanager
def resilient_tempdir(parent=None, prefix: str = 'vwa-', *, stale_seconds: float = 900.0):
    """Temporary directory that tolerates transient Windows [WinError 32] locks during cleanup."""
    if parent is None:
        root = Path(tempfile.gettempdir())
    else:
        root = Path(parent)
        root.mkdir(parents=True, exist_ok=True)
        if stale_seconds > 0:
            sweep_stale_tempdirs(root, (prefix,), max_age_seconds=stale_seconds)
    folder = Path(tempfile.mkdtemp(dir=root, prefix=prefix))
    try:
        yield folder
    finally:
        safe_rmtree(folder)


def canonical_json(
    value: Any,
    *,
    pretty: bool = False,
    error_message: str = "值必须只包含有限的 JSON 数据。",
    error_factory: Callable[[Exception], Exception] | None = None,
) -> str:
    """Serialize *value* to deterministic JSON, rejecting NaN/Infinity."""
    options: dict[str, Any] = {
        "ensure_ascii": False,
        "allow_nan": False,
        "sort_keys": True,
    }
    if pretty:
        options["indent"] = 2
    else:
        options["separators"] = (",", ":")
    try:
        text = json.dumps(value, **options)
    except (TypeError, ValueError, UnicodeError, RecursionError) as error:
        if error_factory is not None:
            raise error_factory(error) from error
        raise ValueError(error_message) from error
    if pretty:
        text += "\n"
    return text


def canonical_json_bytes(
    value: Any,
    *,
    pretty: bool = False,
    error_message: str = "值必须只包含有限的 JSON 数据。",
    error_factory: Callable[[Exception], Exception] | None = None,
) -> bytes:
    """Serialize *value* to deterministic UTF-8 JSON bytes."""
    return canonical_json(
        value,
        pretty=pretty,
        error_message=error_message,
        error_factory=error_factory,
    ).encode("utf-8")


def json_digest(
    value: Any,
    *,
    error_message: str = "值必须只包含有限的 JSON 数据。",
) -> str:
    """Return the SHA-256 hex digest of *value*'s canonical JSON encoding."""
    return hashlib.sha256(canonical_json_bytes(value, error_message=error_message)).hexdigest()


REMEDIATION={
    'monophonic_overlap':['vwa_score_review','vwa_score_patch_plan','vwa_workflow_rebind_score'],
    'export_converter_rejected':['vwa_workflow_rebind_score','vwa_score_review'],
    'style_region_overlap':['vwa_context_read','vwa_style_plan'],
    'lyric_alignment_broken':['vwa_lyrics_review','vwa_score_patch_plan'],
    'model_missing':['vwa_preparation_plan'],
    'preparation_stage_missing':['vwa_jobs_get','vwa_preparation_reuse_plan'],
    'retry_requires_rebind':['vwa_workflow_rebind_score'],
    'stale_artifact':['vwa_artifacts_inspect'],
    'stale_workflow':['vwa_workflow_clone'],
    'workflow_conflict':['vwa_workflow_get'],
    'workflow_closed':['vwa_workflow_clone'],
    'pitch_source_missing':['vwa_jobs_get','vwa_preparation_reuse_plan','vwa_reference_import'],
    'pitch_source_unverified':['vwa_artifacts_inspect','vwa_reference_import'],
    'pitch_source_incomplete':['vwa_jobs_get','vwa_preparation_start'],
    'pitch_track_mapping_required':['vwa_score_read','vwa_reference_import','vwa_exports_plan'],
    'continuous_pitch_not_preserved':['vwa_exports_plan','vwa_workflow_get'],
}


def error_payload(error):
    message = str(error)
    code = getattr(error, 'code', None) or 'business_error'
    if code in ('business_error','invalid_request'):
        if '整音符对齐后风格片段' in message and '重叠' in message:
            code = 'style_region_overlap'
        elif 'LibreSVIP 无法导入' in message or 'Notes overlapped near bar' in message:
            code = 'export_converter_rejected'
    result = {
        'code': code,
        'message': message,
        'component': getattr(error, 'component', None) or 'vwa',
        'retryable': bool(getattr(error, 'retryable', False)),
        'remediation': getattr(error, 'remediation', None) or REMEDIATION.get(code, []),
    }
    if isinstance(getattr(error, 'details', None), dict):
        result['details'] = error.details
    return result


def publish_without_overwrite(temporary: Path, target: Path) -> bool:
    """Publish a prepared file exclusively and return whether it won the name."""
    target_io = Path(native_path(target))
    temporary_io = Path(native_path(temporary))
    target_io.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(str(temporary_io), str(target_io))
        return True
    except FileExistsError:
        return False
    except OSError as error:
        if os.name == "nt" and getattr(error, "winerror", None) not in (1, 5, 17, 32, 33, 50, 1142):
            raise
        if os.name == "nt":
            try:
                os.rename(str(temporary_io), str(target_io))
                return True
            except FileExistsError:
                return False
        # POSIX rename would replace an existing path. Fall back to an exclusive
        # create and copy rather than weakening the no-overwrite contract.
        try:
            descriptor = os.open(str(target_io), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return False
        try:
            with os.fdopen(descriptor, "wb") as output, temporary_io.open("rb") as source:
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    output.write(block)
                output.flush()
                os.fsync(output.fileno())
            return True
        except BaseException:
            try:
                target_io.unlink(missing_ok=True)
            except OSError:
                pass
            raise
