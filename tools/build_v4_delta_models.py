"""Build the manifest-verified v4 delta model pack (kashi-g2p-onnx + tifa-1.0-onnx) for v3 -> v4 Core upgrades."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]
from vwa.app.common import atomic_json, native_path

ARCHIVE_NAME = 'VWA-v4-Delta-Models.zip'
METADATA_NAME = 'VWA-v4-Delta-Models.json'
BLOCK = 4 * 1024 * 1024
FIXED_ZIP_TIME = (2026, 1, 1, 0, 0, 0)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(native_path(path)).open('rb') as stream:
        for chunk in iter(lambda: stream.read(BLOCK), b''):
            h.update(chunk)
    return h.hexdigest()


def delta_model_entries(root: Path = ROOT) -> list[dict]:
    """Return pinned dependency manifest entries for v4_delta_model_directories."""
    rules = json.loads((root / 'packaging/migration-rules.json').read_text(encoding='utf-8'))
    prefixes = tuple(d.rstrip('/') + '/' for d in rules['v4_delta_model_directories'])
    manifest = json.loads((root / 'dependencies/manifest.json').read_text(encoding='utf-8'))
    selected = [
        entry for entry in manifest['entries']
        if isinstance(entry, dict) and str(entry.get('file', '')).startswith(prefixes)
    ]
    if not selected:
        raise ValueError('No manifest entries matched v4_delta_model_directories')
    missing_dirs = [p.rstrip('/') for p in prefixes if not any(e['file'].startswith(p) for e in selected)]
    if missing_dirs:
        raise ValueError('Manifest lacks v4 delta model directories: ' + ', '.join(missing_dirs))
    return sorted(selected, key=lambda item: item['file'])


def build_delta_pack(
    source_root: Path,
    output_dir: Path,
    *,
    repo_root: Path = ROOT,
    archive_name: str = ARCHIVE_NAME,
) -> dict:
    """Verify every v4 delta model file against dependencies/manifest.json and write a Core-overlay ZIP."""
    src_root = Path(source_root).resolve()
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    entries = delta_model_entries(repo_root)

    verified_files: list[tuple[str, Path, int, str]] = []
    for entry in entries:
        rel = str(entry['file'])
        pure = PurePosixPath(rel)
        if pure.is_absolute() or '..' in pure.parts or '\\' in rel:
            raise ValueError('Unsafe manifest entry path: ' + rel)
        src_file = (src_root / rel).resolve()
        if not src_file.is_relative_to(src_root) or not src_file.is_file():
            raise FileNotFoundError(f'Missing v4 delta model file under {src_root}: {rel}')
        actual_size = src_file.stat().st_size
        if actual_size != int(entry['bytes']):
            raise ValueError(f'Size mismatch for {rel}: got {actual_size}, expected {entry["bytes"]}')
        actual_sha = _sha256_file(src_file)
        if actual_sha != str(entry['sha256']).lower():
            raise ValueError(f'SHA-256 mismatch for {rel}: got {actual_sha}, expected {entry["sha256"]}')
        verified_files.append((rel, src_file, actual_size, actual_sha))

    archive_path = out_dir / archive_name
    tmp_path = out_dir / (archive_name + '.tmp')
    try:
        with zipfile.ZipFile(native_path(tmp_path), 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as zf:
            for rel, src_file, _size, _sha in verified_files:
                info = zipfile.ZipInfo(rel, date_time=FIXED_ZIP_TIME)
                info.compress_type = zipfile.ZIP_DEFLATED
                with Path(native_path(src_file)).open('rb') as inp, zf.open(info, 'w') as out:
                    for chunk in iter(lambda: inp.read(BLOCK), b''):
                        out.write(chunk)
        tmp_path.replace(archive_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    rules = json.loads((repo_root / 'packaging/migration-rules.json').read_text(encoding='utf-8'))
    metadata = {
        'schema': 1,
        'kind': 'v4_delta_models',
        'extract_to': 'VWA root directory (e.g. VWA 4.0 Core)',
        'directories': list(rules['v4_delta_model_directories']),
        'archive': {
            'name': archive_name,
            'bytes': archive_path.stat().st_size,
            'sha256': _sha256_file(archive_path),
        },
        'uncompressed_bytes': sum(size for _, _, size, _ in verified_files),
        'file_count': len(verified_files),
        'files': [
            {'file': rel, 'bytes': size, 'sha256': sha}
            for rel, _, size, sha in verified_files
        ],
    }
    atomic_json(out_dir / METADATA_NAME, metadata)
    return metadata


def main(argv: list[str] | None = None) -> int:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--source-root', type=Path, required=True, help='Read-only VWA runtime root containing the pinned v4 delta models')
    cli.add_argument('--output-dir', type=Path, required=True, help='Directory where VWA-v4-Delta-Models.zip and metadata JSON are written')
    cli.add_argument('--archive-name', default=ARCHIVE_NAME)
    args = cli.parse_args(argv)
    meta = build_delta_pack(args.source_root, args.output_dir, archive_name=args.archive_name)
    print(json.dumps({
        'archive': meta['archive'],
        'file_count': meta['file_count'],
        'uncompressed_bytes': meta['uncompressed_bytes'],
        'directories': meta['directories'],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
