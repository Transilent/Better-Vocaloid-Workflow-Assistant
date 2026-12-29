"""Qt-free runtime discovery and file helpers for simple mixdown."""
from __future__ import annotations

from datetime import datetime
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Callable, Iterable

from vwa.mixdown.mixdown_ffmpeg import MixdownCancelled
from vwa.app.i18n import tr as _tr


PREVIEW_PREFIX = 'vwa-mx-'
_OPTIONAL_PACKAGES: str | None = None


def check_cancel(check: Callable[[], Any] | None) -> None:
    if check and check():
        raise MixdownCancelled('混音操作已取消。')


def application_root() -> Path | None:
    """Locate the app tree containing native mixdown component metadata."""
    try:
        from vwa.app.common import ROOT
        candidates = (Path(ROOT), Path(ROOT).parent)
    except Exception:
        candidates = (Path(__file__).resolve().parents[3],)
    for candidate in candidates:
        if ((candidate / 'components/native-audio/mixdown-core.json').is_file()
                or (candidate / 'components/catalog.json').is_file()):
            return candidate.resolve()
    return None


def component_manifest() -> tuple[Path | None, dict[str, Any] | None, Path | None]:
    root = application_root()
    if root is None:
        return root, None, None
    manifest = root / 'components/native-audio/mixdown-core.json'
    try:
        value = json.loads(manifest.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return root, None, None
    return root, value, None


def optional_packages(root: Path | None, spec: dict[str, Any] | None,
                      packages: str | os.PathLike[str] | None = None) -> Path | None:
    if packages:
        path = Path(packages).resolve()
    elif root is not None and spec:
        try:
            from vwa.app.vwa_paths import effective_components_root
            relative = Path(spec['install']['root']) / spec['install']['packages']
            path = None
            for base in (effective_components_root(root), root):
                candidate = (base / relative).resolve()
                if not candidate.is_relative_to(base.resolve()):
                    return None
                if candidate.is_dir() and any(candidate.iterdir()):
                    path = candidate
                    break
        except (KeyError, TypeError, OSError, ValueError):
            return None
    else:
        path = None
    return path if path and path.is_dir() else None


def cached_optional_packages() -> str | None:
    """Return only a still-present package directory from the last success."""
    global _OPTIONAL_PACKAGES
    value = _OPTIONAL_PACKAGES
    if value and Path(value).is_dir():
        return value
    _OPTIONAL_PACKAGES = None
    return None


def set_cached_optional_packages(packages: str | os.PathLike[str] | None) -> None:
    """Record a package path only after its isolated import check succeeds."""
    global _OPTIONAL_PACKAGES
    path = Path(packages).resolve() if packages else None
    _OPTIONAL_PACKAGES = str(path) if path and path.is_dir() else None


def child_python() -> Path:
    """Use a console Python for clean subprocesses, with an explicit fallback."""
    executable = Path(sys.executable).resolve()
    sibling = executable.with_name('python.exe')
    return sibling if sibling.is_file() else executable


def worker_environment(packages: str | os.PathLike[str] | None = None) -> dict[str, str]:
    """Build the isolated worker import path, reusing the last successful package."""
    selected = optional_packages(None, None, packages or cached_optional_packages()
                                 or os.environ.get('VWA_MIXDOWN_COMPONENT_PACKAGES'))
    if selected is None:
        root, spec, _ = component_manifest()
        selected = optional_packages(root, spec)
    env = dict(os.environ, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
    paths = []
    if selected:
        paths.append(str(Path(selected).resolve()))
    app_root = application_root()
    if app_root:
        paths.append(str(app_root))
        source = app_root / 'src'
        if source.is_dir():
            paths.append(str(source))
    paths.append(str(Path(__file__).resolve().parents[2]))
    paths.extend(str(path) for path in sys.path if path)
    previous = env.get('PYTHONPATH')
    if previous:
        paths.extend(part for part in previous.split(os.pathsep) if part)
    ordered = list(dict.fromkeys(paths))
    # Embedded Python ignores PYTHONPATH because python312._pth is present.
    # Child bootstraps explicitly insert this custom list before imports.
    env['VWA_MIXDOWN_EXTRA_PATHS'] = os.pathsep.join(ordered)
    env['PYTHONPATH'] = os.pathsep.join(ordered)
    if selected:
        env['VWA_MIXDOWN_COMPONENT_PACKAGES'] = str(selected)
    else:
        env.pop('VWA_MIXDOWN_COMPONENT_PACKAGES', None)
    return env


def _terminate_process(process: subprocess.Popen[Any]) -> None:
    if process.poll() is not None:
        return
    try:
        from vwa.app.process_control import terminate_tree
        terminate_tree(process)
    except Exception:
        try:
            process.kill()
        except OSError:
            pass


def file_sha256(path: str | os.PathLike[str],
                check: Callable[[], Any] | None = None) -> str:
    import hashlib
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        while True:
            check_cancel(check)
            block = stream.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def normal_path_key(path: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def same_path(left: Any, right: Any) -> bool:
    if left is None or right is None:
        return False
    try:
        return Path(left).resolve() == Path(right).resolve()
    except OSError:
        return False


def discard_preview_directory(path: Any) -> None:
    if not path:
        return
    try:
        candidate = Path(path).absolute()
        root = Path(tempfile.gettempdir()).resolve()
        if (candidate.parent.resolve() != root
                or not (candidate.name.startswith(PREVIEW_PREFIX)
                        or candidate.name.startswith('vwa-audio-mixdown-'))):
            return
        if candidate.is_symlink() or candidate.is_junction():
            return
        shutil.rmtree(candidate, ignore_errors=True)
    except (OSError, ValueError):
        pass


def task_source(job: Any, names: Iterable[str]) -> Path | None:
    if not job:
        return None
    job = Path(job)
    for name in names:
        path = job / name
        if path.is_file():
            return path.resolve()
    return None


def suggested_output(job: Any) -> Path:
    directory = (Path(job) / 'rendered') if job else Path.cwd()
    stem = 'simple-mixdown-' + datetime.now().strftime('%Y%m%d-%H%M%S')
    path = directory / (stem + '.wav')
    index = 2
    while path.exists():
        path = directory / (stem + '-' + str(index) + '.wav')
        index += 1
    return path


def report_detail(report: dict[str, Any]) -> str:
    parts = []
    try:
        parts.append(_tr('时长：{0:.3f} 秒').format(float(report['duration_seconds'])))
    except (KeyError, TypeError, ValueError):
        parts.append(_tr('时长：后端未报告'))
    try:
        peak = float(report['peak_dbfs'])
        value = (_tr('静音') if not math.isfinite(peak) or peak <= -143.0
                 else '{:.2f} dBFS'.format(peak))
        parts.append(_tr('峰值：') + value)
    except (KeyError, TypeError, ValueError):
        parts.append(_tr('峰值：后端未报告'))
    return '；'.join(parts)


__all__ = [
    'MixdownCancelled',
    'application_root',
    'cached_optional_packages',
    'check_cancel',
    'child_python',
    'component_manifest',
    'discard_preview_directory',
    'file_sha256',
    'normal_path_key',
    'optional_packages',
    'report_detail',
    'same_path',
    'set_cached_optional_packages',
    'suggested_output',
    'task_source',
    'worker_environment',
]
