"""Unified structured error taxonomy, rotating log helper, and dynamic telemetry allowlist.

Replaces scattered string-matching error handling with a single ``VwaError`` base class
that bridges ``error_recovery`` and ``operation_diagnostics``, derives safe telemetry
identifiers dynamically from ``components/catalog.json``, and provides bounded rotating
file logging.
"""
from __future__ import annotations

from functools import lru_cache
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Mapping

from vwa import APP_ROOT

DEFAULT_LOG_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_LOG_BACKUP_COUNT = 3

_CORE_TELEMETRY_KEYS = frozenset({
    "app_version",
    "channel",
    "platform",
    "stage",
    "error_code",
    "action",
    "recoverable",
    "duration_ms",
    "effects_backend",
    "device_backend",
    "layout_mode",
    "sample_rate",
    "channels",
    "component_id",
    "format",
    "status",
})


class VwaError(RuntimeError):
    """Canonical structured error across VWA backend, formats, components, and UI bridges."""

    def __init__(
        self,
        code: str,
        user_key: str,
        details: Mapping[str, Any] | None = None,
        *,
        title: str = "",
        stage: str = "",
        action: str = "resume",
        recoverable: bool = True,
        cause: BaseException | None = None,
    ) -> None:
        self.code = str(code or "vwa_error").strip()
        self.user_key = str(user_key or "处理未完成").strip()
        self.title = str(title or self.user_key).strip()
        self.details: dict[str, Any] = dict(details) if isinstance(details, Mapping) else {}
        self.stage = str(stage or "").strip()
        self.action = str(action or "resume").strip()
        self.recoverable = bool(recoverable)
        if cause is not None:
            self.__cause__ = cause
        super().__init__(self.user_key)

    def explain(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "title": self.title,
            "message": self.user_key,
            "action": self.action,
            "recoverable": self.recoverable,
            "stage": self.stage,
            "details": dict(self.details),
        }

    def to_dict(self) -> dict[str, Any]:
        payload = self.explain()
        if self.__cause__ is not None:
            payload["cause_type"] = type(self.__cause__).__name__
            payload["cause_message"] = str(self.__cause__)
        return payload


@lru_cache(maxsize=8)
def _catalog_component_ids(catalog_path_str: str, stamp: tuple[int, int]) -> frozenset[str]:
    del stamp
    try:
        data = json.loads(Path(catalog_path_str).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return frozenset()
    components = data.get("components")
    ids: set[str] = set()
    if isinstance(components, dict):
        ids.update(str(k) for k in components.keys() if k)
    elif isinstance(components, list):
        for row in components:
            if isinstance(row, Mapping) and row.get("id"):
                ids.add(str(row["id"]))
    return frozenset(ids)


def dynamic_telemetry_allowlist(root: str | Path | None = None) -> frozenset[str]:
    """Return telemetry field/component keys derived dynamically from ``components/catalog.json``."""
    base = Path(APP_ROOT if root is None else root).resolve()
    catalog = base / "components" / "catalog.json"
    component_ids: frozenset[str] = frozenset()
    try:
        st = catalog.stat()
        component_ids = _catalog_component_ids(str(catalog), (st.st_size, st.st_mtime_ns))
    except OSError:
        pass
    return _CORE_TELEMETRY_KEYS | frozenset(f"component:{cid}" for cid in component_ids) | component_ids


def sanitize_telemetry_payload(
    payload: Mapping[str, Any],
    *,
    root: str | Path | None = None,
) -> dict[str, Any]:
    """Filter a diagnostics/telemetry dict down to allowlisted keys only."""
    allowed = dynamic_telemetry_allowlist(root=root)
    return {
        str(k): v
        for k, v in payload.items()
        if str(k) in allowed
    }


def configure_rotating_file_handler(
    log_path: str | Path,
    *,
    max_bytes: int = DEFAULT_LOG_MAX_BYTES,
    backup_count: int = DEFAULT_LOG_BACKUP_COUNT,
    level: int = logging.INFO,
) -> RotatingFileHandler:
    """Create a UTF-8 RotatingFileHandler with automatic parent directory creation."""
    path = Path(log_path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        str(path),
        maxBytes=max(64 * 1024, int(max_bytes)),
        backupCount=max(1, int(backup_count)),
        encoding="utf-8",
        delay=True,
    )
    handler.setLevel(level)
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    return handler
