"""Non-destructive migration from legacy flat VWA installations into split DATA_ROOT."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
from typing import Iterable
import uuid

from vwa import APP_ROOT, DATA_ROOT, DEFAULT_JOBS_ROOT
from vwa.app.vwa_io import atomic_json
from vwa.app.vwa_paths import resolve_layout_roots

RECEIPT_REL = Path('cache') / 'migration-receipt.json'
_LEGACY_MARKERS = ('config.json', 'feedback-tickets.json', 'user-presets', 'jobs', 'cache/accounts')


def is_legacy_flat_root(candidate: Path | str) -> bool:
    """Return True if candidate looks like an existing legacy VWA directory with user state."""
    root = Path(candidate)
    if not root.is_dir():
        return False
    return any((root / marker).exists() for marker in _LEGACY_MARKERS)


def detect_legacy_install(candidates: Iterable[Path | str] = (),
                          *, data_root: Path | None = None) -> Path | None:
    """Find the first legacy flat VWA folder eligible for first-run import.

    Returns None when data_root already has a config.json or a migration receipt.
    """
    target = Path(DATA_ROOT if data_root is None else data_root).resolve()
    if (target / 'config.json').is_file() or (target / RECEIPT_REL).is_file():
        return None
    env_legacy = os.environ.get('VWA_LEGACY_INSTALL') or os.environ.get('BVWA_LEGACY_INSTALL') or ''
    search: list[Path] = []
    if env_legacy.strip():
        search.append(Path(env_legacy.strip()).expanduser())
    for item in candidates:
        if item:
            search.append(Path(item).expanduser())
    seen: set[str] = set()
    for folder in search:
        try:
            resolved = folder.resolve()
        except OSError:
            continue
        key = str(resolved).casefold()
        if key in seen or resolved == target:
            continue
        seen.add(key)
        if is_legacy_flat_root(resolved):
            return resolved
    return None


def _copy_tree_missing(src: Path, dst: Path) -> int:
    """Copy files from src to dst without overwriting existing destination files."""
    if not src.is_dir():
        return 0
    copied = 0
    for item in src.rglob('*'):
        rel = item.relative_to(src)
        target = dst / rel
        if item.is_symlink():
            continue
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif item.is_file() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            copied += 1
    return copied


def migrate_legacy_data(legacy_root: Path | str,
                        data_root: Path | str | None = None,
                        *,
                        jobs_target: Path | str | None = None,
                        copy_jobs: bool = False) -> dict:
    """Non-destructively migrate user state from a legacy flat VWA folder into DATA_ROOT.

    Never deletes or mutates files inside legacy_root.
    Idempotent: skips if a migration receipt already exists in data_root.
    """
    src = Path(legacy_root).expanduser().resolve()
    dst = Path(DATA_ROOT if data_root is None else data_root).expanduser().resolve()
    receipt_path = dst / RECEIPT_REL
    if receipt_path.is_file():
        try:
            existing = json.loads(receipt_path.read_text(encoding='utf-8'))
            if isinstance(existing, dict):
                return {**existing, 'skipped': True}
        except (OSError, ValueError):
            pass

    if not src.is_dir() or src == dst:
        raise ValueError('旧版 VWA 目录无效或与当前数据目录相同。')

    dst.mkdir(parents=True, exist_ok=True)
    migrated: dict[str, object] = {}

    # 1. config.json (normalized to schema v4 without mutating legacy_root)
    src_cfg = src / 'config.json'
    dst_cfg = dst / 'config.json'
    if src_cfg.is_file() and not dst_cfg.is_file():
        from vwa.app.vwa_config import load_validated_config, save_config_changes

        cfg, _warnings = load_validated_config(src, persist_migration=False)
        # Re-point default legacy jobs dir into registered_job_roots so existing songs remain visible!
        legacy_jobs = src / 'jobs'
        if legacy_jobs.is_dir():
            roots = list(cfg.get('network_storage', {}).get('registered_job_roots') or [])
            if not copy_jobs and str(legacy_jobs) not in roots:
                roots.append(str(legacy_jobs))
            cfg.setdefault('network_storage', {})['registered_job_roots'] = roots
            cfg['registered_job_roots'] = roots
            if not cfg.get('network_storage', {}).get('default_jobs_dir'):
                target_dir = str(
                    Path(jobs_target) if jobs_target else (legacy_jobs if not copy_jobs else DEFAULT_JOBS_ROOT)
                )
                cfg['network_storage']['default_jobs_dir'] = target_dir
                cfg['output_directory'] = target_dir
        save_config_changes(cfg, dst)
        migrated['config'] = True

    # 2. user-presets/
    presets_copied = _copy_tree_missing(src / 'user-presets', dst / 'user-presets')
    if presets_copied:
        migrated['user_presets_files'] = presets_copied

    # 3. cache/accounts/, cache/tuning-sessions/, & UI state JSONs
    accounts_copied = _copy_tree_missing(src / 'cache' / 'accounts', dst / 'cache' / 'accounts')
    if accounts_copied:
        migrated['account_files'] = accounts_copied
    sessions_copied = _copy_tree_missing(src / 'cache' / 'tuning-sessions', dst / 'cache' / 'tuning-sessions')
    if sessions_copied:
        migrated['tuning_session_files'] = sessions_copied
    state_copied = 0
    for rel_state in ('cache/workspace.json', 'cache/appearance.json', 'cache/ui-state.json', 'cache/recent-items.json',
                      'feedback-tickets.json'):
        src_state = src / rel_state
        dst_state = dst / rel_state
        if src_state.is_file() and not dst_state.exists():
            dst_state.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_state, dst_state)
            state_copied += 1
    if state_copied:
        migrated['state_json_files'] = state_copied

    # 4. Optional full jobs copy (default: keep legacy jobs in place and register as job root)
    if copy_jobs and (src / 'jobs').is_dir():
        target_jobs = Path(jobs_target) if jobs_target else (dst / 'jobs')
        jobs_copied = _copy_tree_missing(src / 'jobs', target_jobs)
        if jobs_copied:
            migrated['jobs_files'] = jobs_copied

    try:
        rel_src = os.path.relpath(src, dst)
    except ValueError:
        rel_src = ''
    receipt = {
        'schema_version': 2,
        'install_id': uuid.uuid4().hex,
        'migrated_at': datetime.now(timezone.utc).isoformat(),
        'source_root': str(src),
        'source_root_rel': rel_src,
        'data_root': str(dst),
        'items': migrated,
    }
    atomic_json(receipt_path, receipt, backups=2)
    return {**receipt, 'skipped': False}


def default_legacy_candidates(app_root: Path | str = APP_ROOT) -> list[Path]:
    """Return safe, non-destructive candidate folders for first-run legacy migration."""
    root = Path(app_root).expanduser().resolve()
    candidates: list[Path] = []
    if root.parent != root:
        candidates.append(root.parent)
    local_app = os.environ.get('LOCALAPPDATA') or ''
    if local_app.strip():
        base = Path(local_app.strip())
        candidates.extend([
            base / 'Programs' / 'Better-Vocaloid-Workflow-Assistant',
            base / 'Better-Vocaloid-Workflow-Assistant',
        ])
    return candidates


def auto_migrate_on_first_run(
    app_root: Path | str = APP_ROOT,
    data_root: Path | str | None = None,
    *,
    layout_mode: str | None = None,
    candidates: Iterable[Path | str] | None = None,
) -> dict | None:
    """Wire first-run non-destructive migration for split layouts (and legacy migration sources).

    Returns the migration receipt dict when migration runs, or None when running
    in flat/dev mode, testing mode, or when DATA_ROOT is already initialized.
    """
    if os.environ.get('VWA_TESTING') == '1':
        return None
    roots = resolve_layout_roots(app_root)
    mode = layout_mode or roots.mode
    if mode not in ('split_installed', 'split_portable', 'velopack_installed', 'velopack_portable'):
        return None
    target = Path(roots.data_root if data_root is None else data_root).expanduser().resolve()
    if (target / 'config.json').is_file() or (target / RECEIPT_REL).is_file():
        return None
    search = list(default_legacy_candidates(app_root) if candidates is None else candidates)
    legacy = detect_legacy_install(search, data_root=target)
    if legacy is None:
        return None
    try:
        return migrate_legacy_data(legacy, target, copy_jobs=False)
    except (OSError, ValueError):
        return None
