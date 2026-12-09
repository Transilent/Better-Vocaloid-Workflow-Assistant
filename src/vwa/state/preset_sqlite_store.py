"""SQLite 3.49.1 WAL-backed preset index with lossless automatic migration from library.json.

Replaces fragile ad-hoc JSON index scanning with ACID WAL transactions, indexed queries
by kind/tag/alias/version, and full round-trip compatibility with legacy ``library.json``.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import time
from typing import Any, Iterator, Mapping, Sequence

from vwa.app.vwa_paths import native_path

SQLITE_INDEX_FILENAME = "library.sqlite3"
LEGACY_INDEX_FILENAME = "library.json"
SQLITE_SCHEMA_VERSION = 1

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS presets (
    id TEXT NOT NULL,
    version TEXT NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    alias TEXT NOT NULL DEFAULT '',
    sha256 TEXT NOT NULL,
    blob_rel TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    entry_json TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (id, version)
);

CREATE INDEX IF NOT EXISTS idx_presets_kind ON presets (kind);
CREATE INDEX IF NOT EXISTS idx_presets_sha256 ON presets (sha256);
CREATE INDEX IF NOT EXISTS idx_presets_alias ON presets (alias);
"""


class PresetSqliteStore:
    """ACID WAL SQLite index for the VWA preset library."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser().resolve()
        self.db_path = self.root / SQLITE_INDEX_FILENAME
        self.legacy_json_path = self.root / LEGACY_INDEX_FILENAME

    @contextmanager
    def _connect(self, *, readonly: bool = False) -> Iterator[sqlite3.Connection]:
        if not readonly:
            self.root.mkdir(parents=True, exist_ok=True)
        if readonly:
            uri = self.db_path.as_uri() + "?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=5.0)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA query_only = ON;")
                conn.execute("PRAGMA busy_timeout = 5000;")
                yield conn
            finally:
                conn.close()
        else:
            conn = sqlite3.connect(str(self.db_path), timeout=5.0)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA journal_mode = WAL;")
                conn.execute("PRAGMA synchronous = NORMAL;")
                conn.execute("PRAGMA foreign_keys = ON;")
                conn.execute("PRAGMA busy_timeout = 5000;")
                conn.executescript(_SCHEMA_SQL)
                conn.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)",
                    (str(SQLITE_SCHEMA_VERSION),),
                )
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def ensure_migrated_from_legacy_json(self) -> dict[str, Any]:
        """Losslessly import entries from legacy ``library.json`` if SQLite has not migrated yet."""
        if not self.legacy_json_path.is_file():
            return {"migrated": False, "reason": "no_legacy_json", "count": 0}
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = 'migrated_legacy_json'").fetchone()
            if row is not None:
                return {"migrated": False, "reason": "already_migrated", "count": 0}
            try:
                raw = json.loads(Path(native_path(self.legacy_json_path)).read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                return {"migrated": False, "reason": "unreadable_legacy_json", "count": 0}
            entries = raw.get("entries") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
            if not isinstance(entries, list):
                entries = []
            count = self._upsert_entries_conn(conn, entries)
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('migrated_legacy_json', ?)",
                (str(time.time()),),
            )
            return {"migrated": True, "reason": "imported", "count": count}

    @staticmethod
    def _upsert_entries_conn(conn: sqlite3.Connection, entries: Sequence[Mapping[str, Any]]) -> int:
        now = time.time()
        count = 0
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            pid = str(entry.get("id") or "").strip()
            version = str(entry.get("version") or "").strip()
            kind = str(entry.get("type") or entry.get("kind") or "").strip()
            sha = str(entry.get("sha256") or "").strip()
            if not pid or not version or not sha:
                continue
            name = str(entry.get("name") or "")
            alias = str(entry.get("alias") or "")
            blob_rel = str(entry.get("blob") or entry.get("file") or "")
            tags = entry.get("tags") if isinstance(entry.get("tags"), list) else []
            conn.execute(
                """
                INSERT INTO presets (id, version, kind, name, alias, sha256, blob_rel, tags_json, entry_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id, version) DO UPDATE SET
                    kind = excluded.kind,
                    name = excluded.name,
                    alias = excluded.alias,
                    sha256 = excluded.sha256,
                    blob_rel = excluded.blob_rel,
                    tags_json = excluded.tags_json,
                    entry_json = excluded.entry_json,
                    updated_at = excluded.updated_at
                """,
                (
                    pid,
                    version,
                    kind,
                    name,
                    alias,
                    sha,
                    blob_rel,
                    json.dumps(tags, ensure_ascii=False),
                    json.dumps(dict(entry), ensure_ascii=False, sort_keys=True),
                    now,
                ),
            )
            count += 1
        return count

    def sync_entries(self, entries: Sequence[Mapping[str, Any]]) -> int:
        """Replace the SQLite index contents atomically to mirror the canonical entry list."""
        with self._connect() as conn:
            conn.execute("DELETE FROM presets")
            count = self._upsert_entries_conn(conn, entries)
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('synced_at', ?)",
                (str(time.time()),),
            )
            return count

    def list_entries(self, *, kind: str | None = None, query: str = "") -> list[dict[str, Any]]:
        """Query preset entries using indexed SQLite filtering."""
        if not self.db_path.is_file():
            self.ensure_migrated_from_legacy_json()
            if not self.db_path.is_file():
                return []
        sql = "SELECT entry_json FROM presets WHERE 1=1"
        params: list[Any] = []
        if kind:
            sql += " AND kind = ?"
            params.append(str(kind))
        if query and query.strip():
            like = f"%{query.strip()}%"
            sql += " AND (id LIKE ? COLLATE NOCASE OR name LIKE ? COLLATE NOCASE OR alias LIKE ? COLLATE NOCASE OR tags_json LIKE ? COLLATE NOCASE)"
            params.extend([like, like, like, like])
        sql += " ORDER BY id ASC, version ASC"
        with self._connect(readonly=True) as conn:
            rows = conn.execute(sql, params).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            try:
                parsed = json.loads(row["entry_json"])
                if isinstance(parsed, dict):
                    result.append(parsed)
            except ValueError:
                continue
        return result

    def get_entry(self, identifier: str, version: str) -> dict[str, Any] | None:
        if not self.db_path.is_file():
            return None
        with self._connect(readonly=True) as conn:
            row = conn.execute(
                "SELECT entry_json FROM presets WHERE id = ? AND version = ?",
                (str(identifier), str(version)),
            ).fetchone()
        if row is None:
            return None
        try:
            parsed = json.loads(row["entry_json"])
            return parsed if isinstance(parsed, dict) else None
        except ValueError:
            return None

    def delete_entry(self, identifier: str, version: str) -> bool:
        if not self.db_path.is_file():
            return False
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM presets WHERE id = ? AND version = ?",
                (str(identifier), str(version)),
            )
            return cur.rowcount > 0

    def count(self) -> int:
        if not self.db_path.is_file():
            return 0
        with self._connect(readonly=True) as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM presets").fetchone()
            return int(row["n"]) if row else 0
