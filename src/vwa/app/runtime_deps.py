"""Lazy access to bundled runtime packages (Pydantic v2, xsdata, optional lxml).

Every VWA Core and Full build already ships ``pydantic`` (>= 2.x), ``pydantic_core``,
and ``xsdata`` inside ``dependencies/export/`` (alongside ``libresvip``).  This module
exposes a clean, thread-safe, lazy loader so Wave 3B/3C schemas and XML converters can
use Pydantic v2 without duplicating wheels, bloating Core packages, or mutating any
read-only legacy installation.
"""
from __future__ import annotations

from importlib import import_module
import os
from pathlib import Path
import sys
import threading
from typing import Any, Mapping

from vwa import APP_ROOT, COMPONENTS_ROOT

_PATH_LOCK = threading.Lock()


def export_runtime_dir(
    root: str | Path | None = None,
    environment: Mapping[str, str] | None = None,
) -> Path | None:
    """Locate the bundled ``dependencies/export`` directory without mutating disk."""
    env = os.environ if environment is None else environment
    candidates: list[Path] = []
    explicit = str(env.get("VWA_EXPORT_RUNTIME", "")).strip()
    if explicit:
        candidates.append(Path(explicit).expanduser())
    if root is not None:
        base = Path(root).expanduser()
        candidates.append(base / "dependencies" / "export")
    candidates.append(APP_ROOT / "dependencies" / "export")
    if COMPONENTS_ROOT != APP_ROOT:
        candidates.append(COMPONENTS_ROOT / "dependencies" / "export")
    # Dev checkout fallback: resolve portable Python's sibling dependencies/export
    # (read-only lookup; works in worktrees where dependencies/ lives in legacy_installation).
    try:
        py_exe = Path(sys.executable).resolve()
        for parent in py_exe.parents:
            if parent.name.lower() == "dependencies":
                candidates.append(parent / "export")
                break
    except OSError:
        pass

    seen: set[str] = set()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        key = str(resolved).casefold()
        if key in seen:
            continue
        seen.add(key)
        if resolved.is_dir() and (resolved / "pydantic" / "__init__.py").is_file():
            return resolved
    return None


def ensure_export_runtime_on_path(
    root: str | Path | None = None,
    environment: Mapping[str, str] | None = None,
) -> Path | None:
    """Idempotently append ``dependencies/export`` to ``sys.path`` if found."""
    runtime = export_runtime_dir(root=root, environment=environment)
    if runtime is None:
        return None
    text = str(runtime)
    with _PATH_LOCK:
        if text not in sys.path:
            sys.path.append(text)
    return runtime


def import_pydantic(
    root: str | Path | None = None,
    environment: Mapping[str, str] | None = None,
) -> Any:
    """Lazily import and verify Pydantic v2 (>= 2.0)."""
    try:
        mod = import_module("pydantic")
    except ImportError:
        ensure_export_runtime_on_path(root=root, environment=environment)
        try:
            mod = import_module("pydantic")
        except ImportError as exc:
            raise ImportError(
                "未找到 Pydantic v2 运行库（dependencies/export/pydantic）。"
            ) from exc
    version = str(getattr(mod, "__version__", "0"))
    major = int(version.split(".", 1)[0]) if version and version[0].isdigit() else 0
    if major < 2:
        raise ImportError(f"需要 Pydantic >= 2.0，当前版本：{version}")
    return mod


def xml_backend_info(
    root: str | Path | None = None,
    environment: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Report available XML parsing backends (lxml if installed, else C pyexpat ElementTree + xsdata)."""
    ensure_export_runtime_on_path(root=root, environment=environment)
    lxml_ver = None
    try:
        lxml_mod = import_module("lxml.etree")
        lxml_ver = str(getattr(lxml_mod, "__version__", "unknown"))
    except ImportError:
        pass
    xsdata_available = False
    try:
        import_module("xsdata")
        xsdata_available = True
    except ImportError:
        pass
    return {
        "preferred": "lxml" if lxml_ver else "xml.etree.ElementTree",
        "lxml_version": lxml_ver,
        "xsdata_available": xsdata_available,
        "stdlib_etree_available": True,
    }


def runtime_dependency_report(
    root: str | Path | None = None,
    environment: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Return structured readiness summary for Wave 3A/3B runtime capabilities."""
    export_dir = export_runtime_dir(root=root, environment=environment)
    pydantic_ver = None
    pydantic_core_ver = None
    try:
        pyd = import_pydantic(root=root, environment=environment)
        pydantic_ver = str(getattr(pyd, "__version__", ""))
        try:
            pyd_core = import_module("pydantic_core")
            pydantic_core_ver = str(getattr(pyd_core, "__version__", ""))
        except ImportError:
            pass
    except ImportError:
        pass
    from vwa.mixdown.mixdown_native_core import mixdown_core_available, mixdown_core_dll_path

    dll = mixdown_core_dll_path(root=root, environment=environment)
    return {
        "export_runtime_dir": str(export_dir) if export_dir else None,
        "pydantic_v2_available": bool(pydantic_ver),
        "pydantic_version": pydantic_ver,
        "pydantic_core_version": pydantic_core_ver,
        "xml": xml_backend_info(root=root, environment=environment),
        "native_mixdown_core_available": mixdown_core_available(root=root, environment=environment),
        "native_mixdown_core_dll": str(dll) if dll else None,
    }
