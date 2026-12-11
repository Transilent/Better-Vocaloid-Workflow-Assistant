"""Persistent multi-song preparation batch queue.

Pure-Python domain module (zero Qt imports). Stores queued songs under
``cache/prep-queue.json`` so users can drop or queue multiple songs and let
the preparation pipeline advance sequentially.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import time
from typing import Any
from uuid import uuid4

from vwa.app.vwa_io import StatCache, atomic_json, exclusive_sidecar
from vwa.app.vwa_paths import DATA_ROOT, ROOT

QUEUE_SCHEMA = 'vwa-prep-queue/1'
MAX_QUEUE_ITEMS = 32
_QUEUE_CACHE = StatCache()


def queue_path(root: Path = DATA_ROOT) -> Path:
    return Path(root).resolve() / 'cache' / 'prep-queue.json'


class PrepQueueStore:
    """File-backed FIFO queue for sequential multi-song preparation tasks."""

    def __init__(self, root: Path = DATA_ROOT) -> None:
        self._path = queue_path(root)

    def _read_file(self) -> list[dict[str, Any]]:
        path = self._path
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError, TypeError):
            return []
        if not isinstance(data, dict) or data.get('schema') != QUEUE_SCHEMA:
            return []
        rows = data.get('items')
        return [dict(r) for r in rows if isinstance(r, dict) and r.get('id') and r.get('music_path')] if isinstance(rows, list) else []

    def _write(self, items: list[dict[str, Any]]) -> None:
        atomic_json(self._path, {'schema': QUEUE_SCHEMA, 'items': items[:MAX_QUEUE_ITEMS]})
        _QUEUE_CACHE.invalidate(self._path)

    def _read(self):
        return _QUEUE_CACHE.read(self._path, (self._path,), self._read_file)

    def _mutation(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        return exclusive_sidecar(self._path.with_suffix('.lock'), blocking=True)

    def list_items(self) -> list[dict[str, Any]]:
        return self._read()

    def enqueue(
        self,
        music_path: str | Path,
        *,
        title: str = '',
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        resolved = str(Path(str(music_path)).expanduser().resolve())
        with self._mutation():
            items = self._read()
            if len(items) >= MAX_QUEUE_ITEMS:
                raise ValueError(f'等待队列已满（最多 {MAX_QUEUE_ITEMS} 首）。')
            entry = {
                'id': uuid4().hex[:12],
                'music_path': resolved,
                'fileName': Path(resolved).name,
                'title': str(title or '').strip() or Path(resolved).stem,
                'options': dict(options or {}),
                'queued_at': time.time(),
            }
            items.append(entry)
            self._write(items)
            return entry

    def dequeue(self) -> dict[str, Any] | None:
        with self._mutation():
            items = self._read()
            if not items:
                return None
            first = items.pop(0)
            self._write(items)
            return first

    def remove(self, item_id: str) -> bool:
        with self._mutation():
            items = self._read()
            updated = [row for row in items if row.get('id') != item_id]
            if len(updated) == len(items):
                return False
            self._write(updated)
            return True

    def move(self, item_id: str, delta: int) -> bool:
        with self._mutation():
            items = self._read()
            idx = next((i for i, row in enumerate(items) if row.get('id') == item_id), -1)
            if idx < 0:
                return False
            target = max(0, min(len(items) - 1, idx + int(delta)))
            if target == idx:
                return False
            row = items.pop(idx)
            items.insert(target, row)
            self._write(items)
            return True

    def clear(self) -> int:
        with self._mutation():
            count = len(self._read())
            self._path.unlink(missing_ok=True)
            _QUEUE_CACHE.invalidate(self._path)
            return count
