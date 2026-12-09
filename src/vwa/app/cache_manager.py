"""Unified quota-aware LRU/TTL CacheManager for VWA cache namespaces.

Covers:
  - ``mixdown-preview`` (float32 decoded WAV sessions)
  - ``analysis`` (``cache/analysis/*.npz``, ``reverb-edc-*.json``)
  - ``chorus-cas`` (content-addressed chorus stretch cache)

Never follows symlinks or directory junctions (uses ``vwa_paths.is_link_reparse``) and
skips locked/in-use files cleanly on Windows.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import time
from typing import Iterable, Mapping

from vwa import DATA_ROOT
from vwa.app.vwa_paths import is_link_reparse, native_path


@dataclass(frozen=True)
class CachePolicy:
    name: str
    rel_dir: str
    max_bytes: int
    max_age_seconds: int | None = None


DEFAULT_CACHE_POLICIES: dict[str, CachePolicy] = {
    "mixdown-preview": CachePolicy(
        name="mixdown-preview",
        rel_dir="cache/mixdown-preview",
        max_bytes=1536 * 1024 * 1024,  # 1.5 GiB
        max_age_seconds=14 * 86400,
    ),
    "analysis": CachePolicy(
        name="analysis",
        rel_dir="cache/analysis",
        max_bytes=512 * 1024 * 1024,   # 512 MiB
        max_age_seconds=30 * 86400,
    ),
    "chorus-cas": CachePolicy(
        name="chorus-cas",
        rel_dir="cache/chorus-cas",
        max_bytes=1024 * 1024 * 1024,  # 1.0 GiB
        max_age_seconds=30 * 86400,
    ),
}


def _scan_regular_files(root: Path) -> list[tuple[Path, int, float]]:
    """Return ``(path, size_bytes, mtime)`` for regular non-reparse files under ``root``."""
    entries: list[tuple[Path, int, float]] = []
    if not root.is_dir():
        return entries
    stack: list[Path] = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(native_path(current)) as it:
                for entry in it:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if is_link_reparse(info, entry.path):
                        continue
                    p = Path(entry.path)
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(p)
                    elif entry.is_file(follow_symlinks=False):
                        entries.append((p, int(info.st_size), float(info.st_mtime)))
        except OSError:
            continue
    return entries


def _prune_empty_dirs(root: Path) -> None:
    if not root.is_dir():
        return
    dirs: list[Path] = []
    stack: list[Path] = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(native_path(current)) as it:
                for entry in it:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if is_link_reparse(info, entry.path):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        p = Path(entry.path)
                        dirs.append(p)
                        stack.append(p)
        except OSError:
            continue
    for folder in sorted(dirs, key=lambda item: len(item.parts), reverse=True):
        try:
            folder.rmdir()
        except OSError:
            pass


class CacheManager:
    """Quota-enforcing LRU + TTL cache manager scoped to ``DATA_ROOT``."""

    def __init__(
        self,
        data_root: str | Path | None = None,
        policies: Mapping[str, CachePolicy] | None = None,
    ) -> None:
        self.data_root = Path(DATA_ROOT if data_root is None else data_root).expanduser().resolve()
        self.policies: dict[str, CachePolicy] = dict(DEFAULT_CACHE_POLICIES if policies is None else policies)

    def namespace_dir(self, name: str) -> Path:
        policy = self.policies[name]
        return (self.data_root / policy.rel_dir).resolve()

    def stats(self, name: str) -> dict[str, int | str]:
        folder = self.namespace_dir(name)
        files = _scan_regular_files(folder)
        return {
            "namespace": name,
            "path": str(folder),
            "files": len(files),
            "bytes": sum(size for _, size, _ in files),
            "max_bytes": int(self.policies[name].max_bytes),
        }

    def enforce(
        self,
        name: str,
        *,
        now: float | None = None,
        protected: Iterable[str | Path] = (),
        max_bytes: int | None = None,
        max_age_seconds: int | None = None,
    ) -> dict[str, int | str]:
        """Evict expired (TTL) then oldest (LRU) files until usage fits ``max_bytes``."""
        policy = self.policies[name]
        folder = self.namespace_dir(name)
        budget = int(policy.max_bytes if max_bytes is None else max_bytes)
        ttl = policy.max_age_seconds if max_age_seconds is None else max_age_seconds
        current_time = time.time() if now is None else float(now)

        protected_resolved = {
            str(Path(p).expanduser().resolve()).casefold()
            for p in protected
            if p
        }

        def _is_protected(file_path: Path) -> bool:
            if file_path.name.endswith(".lock"):
                return True
            key = str(file_path.resolve()).casefold()
            if key in protected_resolved:
                return True
            for parent in file_path.parents:
                if str(parent.resolve()).casefold() in protected_resolved:
                    return True
            return False

        files = _scan_regular_files(folder)
        total_bytes = sum(size for _, size, _ in files)
        removed_files = 0
        removed_bytes = 0
        remaining: list[tuple[Path, int, float]] = []

        # Pass 1: TTL expiration
        for path, size, mtime in files:
            if ttl is not None and ttl > 0 and (current_time - mtime) > ttl and not _is_protected(path):
                try:
                    Path(native_path(path)).unlink()
                    removed_files += 1
                    removed_bytes += size
                    total_bytes -= size
                    continue
                except OSError:
                    pass
            remaining.append((path, size, mtime))

        # Pass 2: LRU eviction when total_bytes exceeds budget
        if budget >= 0 and total_bytes > budget:
            remaining.sort(key=lambda item: item[2])  # oldest mtime first
            for path, size, _mtime in remaining:
                if total_bytes <= budget:
                    break
                if _is_protected(path):
                    continue
                try:
                    Path(native_path(path)).unlink()
                    removed_files += 1
                    removed_bytes += size
                    total_bytes -= size
                except OSError:
                    continue

        if removed_files > 0:
            _prune_empty_dirs(folder)

        return {
            "namespace": name,
            "removed_files": removed_files,
            "removed_bytes": removed_bytes,
            "remaining_bytes": max(0, total_bytes),
            "max_bytes": budget,
        }

    def enforce_all(self, *, now: float | None = None, protected: Iterable[str | Path] = ()) -> dict[str, dict[str, int | str]]:
        return {
            name: self.enforce(name, now=now, protected=protected)
            for name in self.policies
        }
