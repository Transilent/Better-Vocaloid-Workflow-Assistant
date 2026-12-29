"""Generate canonical Protocol v2 app-manifest.json (schema 2) with deterministic runtime_id."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))

from vwa.app.release_signing import compute_runtime_id

MANIFEST_SCHEMA = 2
LAYOUT_SCHEMA = 2
PRODUCT_ID = 'Transilent.VWA'
PLATFORM_ID = 'windows-x64'
PYTHON_ABI = 'cp312-win_amd64'
VALID_CLASSES = frozenset(('program', 'runtime', 'native', 'resource', 'license'))
_RESERVED_NAMES = frozenset({
    'CON', 'PRN', 'AUX', 'NUL',
    *(f'COM{i}' for i in range(1, 10)),
    *(f'LPT{i}' for i in range(1, 10)),
})
_EXCLUDED_TOP_DIRS = frozenset({'cache', 'jobs', 'data', 'components-data', '.vwa', '__pycache__'})
_NATIVE_SUFFIXES = frozenset({'.dll', '.pyd', '.so'})


def validate_manifest_rel_path(rel: str) -> str:
    if (not isinstance(rel, str) or not rel or rel.startswith('/') or rel.endswith('/')
            or '\\' in rel or ':' in rel or any(ord(c) < 32 or ord(c) == 127 for c in rel)):
        raise ValueError(f'Illegal manifest relative path: {rel!r}')
    parts = rel.split('/')
    for part in parts:
        if not part or part in ('.', '..') or part.endswith(('.', ' ')):
            raise ValueError(f'Illegal path segment in manifest path: {rel!r}')
        if part.split('.', 1)[0].upper() in _RESERVED_NAMES:
            raise ValueError(f'Reserved Windows device name in manifest path: {rel!r}')
    p = PurePosixPath(rel)
    if p.is_absolute() or '.' in p.parts or '..' in p.parts:
        raise ValueError(f'Illegal normalized manifest path: {rel!r}')
    return rel


def classify_app_file(rel: str) -> str:
    """Classify an app/ relative POSIX path into program|runtime|native|resource|license."""
    low = rel.casefold()
    name = low.rsplit('/', 1)[-1]
    if (name in ('license', 'license.txt', 'third_party_notices.md', 'third_party_notices.zh-cn.md')
            or name.endswith('-license.txt') or low == 'models/来源说明.md'):
        return 'license'
    if (low.startswith('components/native-audio/') or low.startswith('components/swift-f0/')
            or Path(low).suffix in _NATIVE_SUFFIXES):
        return 'native'
    if low.startswith('dependencies/vocal2midi2/resources/'):
        return 'resource'
    if low.startswith(('runtime/', 'dependencies/')):
        return 'runtime'
    if low.startswith(('assets/', 'docs/', 'components/', 'packaging/')) or low == 'config.example.json':
        return 'resource'
    return 'program'


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def build_app_manifest(
    app_dir: Path | str,
    *,
    version: str | None = None,
    qt_version: str | None = None,
    desktop_frontend: str = 'quick',
    output: Path | str | None = None,
) -> dict[str, Any]:
    """Scan an immutable app/ directory and emit a deterministic schema=2 app-manifest.json."""
    base = Path(app_dir).resolve()
    if not base.is_dir():
        raise FileNotFoundError(f'App directory not found: {base}')

    ver_meta: dict[str, Any] = {}
    ver_file = base / 'version.json'
    if ver_file.is_file():
        ver_meta = json.loads(ver_file.read_text(encoding='utf-8-sig'))
    elif (ROOT / 'packaging/version.json').is_file():
        ver_meta = json.loads((ROOT / 'packaging/version.json').read_text(encoding='utf-8-sig'))

    resolved_version = str(version or ver_meta.get('version') or '').strip().removeprefix('v')
    if not resolved_version or not re.fullmatch(r'\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?', resolved_version):
        raise ValueError(f'Invalid version for app-manifest.json: {resolved_version!r}')
    resolved_qt = str(qt_version or ver_meta.get('qt_version') or '6.10.3').strip()
    resolved_frontend = str(ver_meta.get('desktop_frontend') or desktop_frontend or 'quick').strip()

    records: list[dict[str, Any]] = []
    seen_folded: set[str] = set()

    for item in sorted(base.rglob('*')):
        if item.is_symlink() or not item.is_file():
            continue
        rel = item.relative_to(base).as_posix()
        parts = rel.split('/')
        if rel == 'app-manifest.json':
            continue
        if parts[0].casefold() in _EXCLUDED_TOP_DIRS or '__pycache__' in parts or rel.casefold().endswith('.pyc'):
            continue
        validate_manifest_rel_path(rel)
        folded = rel.casefold()
        if folded in seen_folded:
            raise ValueError(f'Case-colliding file path in app directory: {rel}')
        seen_folded.add(folded)
        records.append({
            'path': rel,
            'bytes': item.stat().st_size,
            'sha256': _sha256_file(item),
            'class': classify_app_file(rel),
        })

    records.sort(key=lambda r: r['path'])
    runtime_id = compute_runtime_id(records)
    manifest: dict[str, Any] = {
        'schema': MANIFEST_SCHEMA,
        'product': PRODUCT_ID,
        'version': resolved_version,
        'platform': PLATFORM_ID,
        'layout_schema': LAYOUT_SCHEMA,
        'desktop_frontend': resolved_frontend,
        'python_abi': PYTHON_ABI,
        'qt_version': resolved_qt,
        'runtime_id': runtime_id,
        'files': records,
    }
    if output is not None:
        out_path = Path(output).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app-dir', type=Path, required=True, help='Path to staged app/ directory')
    parser.add_argument('--output', type=Path, required=True, help='Output path for app-manifest.json')
    parser.add_argument('--version', default=None, help='Override version string')
    parser.add_argument('--qt-version', default=None, help='Override Qt version string')
    args = parser.parse_args(argv)
    manifest = build_app_manifest(
        args.app_dir,
        version=args.version,
        qt_version=args.qt_version,
        output=args.output,
    )
    print(json.dumps({
        'output': str(args.output.resolve()),
        'version': manifest['version'],
        'runtime_id': manifest['runtime_id'],
        'file_count': len(manifest['files']),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
