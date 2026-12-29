"""Generate a verified Protocol v2 file-level delta archive (VWA-Delta-<from>-to-<to>.zip)."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
from typing import Any
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.build_app_manifest import PRODUCT_ID, VALID_CLASSES, validate_manifest_rel_path
from vwa.app.release_signing import compute_runtime_id

DELTA_SCHEMA = 2


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def _load_validated_manifest(path: Path) -> tuple[dict[str, Any], bytes, dict[str, dict[str, Any]]]:
    raw = path.read_bytes()
    doc = json.loads(raw.decode('utf-8-sig'))
    if (not isinstance(doc, dict) or doc.get('schema') != 2 or doc.get('layout_schema') != 2
            or doc.get('product') != PRODUCT_ID or not isinstance(doc.get('files'), list)):
        raise ValueError(f'Invalid schema=2 app-manifest.json: {path}')
    by_path: dict[str, dict[str, Any]] = {}
    seen_folded: set[str] = set()
    for row in doc['files']:
        if not isinstance(row, dict):
            raise ValueError(f'Invalid file entry in {path}')
        rel = validate_manifest_rel_path(str(row.get('path') or ''))
        folded = rel.casefold()
        if folded in seen_folded:
            raise ValueError(f'Case collision in manifest {path}: {rel}')
        seen_folded.add(folded)
        cls = str(row.get('class') or '')
        if cls not in VALID_CLASSES:
            raise ValueError(f'Invalid file class in {path}: {cls!r}')
        by_path[rel] = {
            'path': rel,
            'bytes': int(row['bytes']),
            'sha256': str(row['sha256']).lower(),
            'class': cls,
        }
    expected_rt = compute_runtime_id(list(by_path.values()))
    if doc.get('runtime_id') != expected_rt:
        raise ValueError(f'Manifest runtime_id mismatch in {path}: expected {expected_rt}, got {doc.get("runtime_id")}')
    return doc, raw, by_path


def build_delta(
    base_manifest_path: Path | str,
    target_manifest_path: Path | str,
    target_dir: Path | str,
    output: Path | str,
) -> dict[str, Any]:
    """Compute file-level added/changed/removed diff and emit VWA-Delta-<from>-to-<to>.zip."""
    base_path = Path(base_manifest_path).resolve()
    target_path = Path(target_manifest_path).resolve()
    target_root = Path(target_dir).resolve()
    out_path = Path(output).resolve()

    base_doc, base_raw, base_files = _load_validated_manifest(base_path)
    target_doc, target_raw, target_files = _load_validated_manifest(target_path)

    base_sha = _sha256_bytes(base_raw)
    target_sha = _sha256_bytes(target_raw)
    if base_sha == target_sha:
        raise ValueError('Base and target manifests are identical; refusing to build empty delta')

    added: list[dict[str, Any]] = []
    changed: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []

    for rel in sorted(target_files):
        t_rec = target_files[rel]
        b_rec = base_files.get(rel)
        if b_rec is None:
            added.append(dict(t_rec))
        elif b_rec['sha256'] != t_rec['sha256'] or b_rec['bytes'] != t_rec['bytes']:
            changed.append({**t_rec, 'base_sha256': b_rec['sha256']})

    # Only files explicitly declared in base_manifest can ever be marked removed.
    for rel in sorted(base_files):
        if rel not in target_files:
            removed.append(dict(base_files[rel]))

    # Verify zero case collisions across added/changed/removed
    seen_all: set[str] = set()
    for bucket in (added, changed, removed):
        for rec in bucket:
            folded = rec['path'].casefold()
            if folded in seen_all:
                raise ValueError(f'Case collision across delta operations: {rec["path"]}')
            seen_all.add(folded)

    delta_manifest: dict[str, Any] = {
        'schema': DELTA_SCHEMA,
        'product': PRODUCT_ID,
        'from_version': str(base_doc['version']),
        'to_version': str(target_doc['version']),
        'base_manifest_sha256': base_sha,
        'target_manifest_sha256': target_sha,
        'base_runtime_id': str(base_doc['runtime_id']),
        'target_runtime_id': str(target_doc['runtime_id']),
        'added': added,
        'changed': changed,
        'removed': removed,
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()

    with zipfile.ZipFile(out_path, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr('delta-manifest.json', json.dumps(delta_manifest, ensure_ascii=False, indent=2) + '\n')
        zf.writestr('app-manifest.json', target_raw)
        for rec in (*added, *changed):
            src = (target_root / rec['path']).resolve()
            if not src.is_relative_to(target_root) or src.is_symlink() or not src.is_file():
                raise FileNotFoundError(f'Target file missing or unsafe for delta: {rec["path"]}')
            if src.stat().st_size != rec['bytes'] or _sha256_file(src) != rec['sha256']:
                raise ValueError(f'Target file hash/size disagrees with target manifest: {rec["path"]}')
            zf.write(src, 'files/' + rec['path'])

    return {
        'name': out_path.name,
        'bytes': out_path.stat().st_size,
        'sha256': _sha256_file(out_path),
        'from_version': delta_manifest['from_version'],
        'to_version': delta_manifest['to_version'],
        'base_manifest_sha256': base_sha,
        'target_manifest_sha256': target_sha,
        'base_runtime_id': delta_manifest['base_runtime_id'],
        'target_runtime_id': delta_manifest['target_runtime_id'],
        'added_count': len(added),
        'changed_count': len(changed),
        'removed_count': len(removed),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-manifest', type=Path, required=True)
    parser.add_argument('--target-manifest', type=Path, required=True)
    parser.add_argument('--target-dir', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    record = build_delta(args.base_manifest, args.target_manifest, args.target_dir, args.output)
    print(json.dumps(record, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
