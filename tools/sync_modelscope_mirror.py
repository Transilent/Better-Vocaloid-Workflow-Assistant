"""Verify local delivery inputs and print ModelScope manifest fragments without uploading."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]
from tools.build_update_catalog import _verified_asset
from tools.verify_packaging_safety import NOTICE_TERMS, ROOT_NOTICES
from vwa.preparation.download_sources import mirror_records, mirrored_asset


def asset_groups(manifest):
    yield manifest
    for key in ('portable_variants', 'portable_downloads', 'variants'):
        if key in manifest:
            for variant in manifest[key].values():
                yield from asset_groups(variant)


def assets(manifest):
    for group in asset_groups(manifest):
        archive = group.get('archive')
        parts = group.get('parts', [])
        if archive:
            yield archive
        if parts:
            yield from parts
        if group.get('program_update'):
            yield group['program_update']
        yield from group.get('runtime_patches', ())


def plan(manifest, folder, base_url, notices):
    """Return mergeable bases and one mirror list per verified asset name."""
    base = mirror_records([{'id': 'modelscope', 'base_url': base_url, 'priority': 10, 'region': 'cn'}], base=True)
    for name in ROOT_NOTICES:
        text = (notices / name).read_text(encoding='utf-8-sig')
        if any(term not in text for term in NOTICE_TERMS):
            raise ValueError(f'Missing third-party source or license declaration in {name}')

    verified = {}
    for asset in assets(manifest):
        if not isinstance(asset, dict):
            raise ValueError('Invalid release asset record')
        name = asset.get('name')
        identity = asset.get('bytes'), asset.get('sha256')
        if name in verified:
            if verified[name] != identity:
                raise ValueError('Duplicate release asset has conflicting pins')
        else:
            _verified_asset(folder, asset)
            verified[name] = identity
    if not verified:
        raise ValueError('No pinned release assets found')

    checked_groups = set()
    for group in asset_groups(manifest):
        archive, parts = group.get('archive'), group.get('parts')
        if not parts:
            continue
        names = tuple(part['name'] for part in parts)
        if not archive or len(set(names)) != len(names) or archive['name'] in names:
            raise ValueError('Invalid split archive inventory')
        key = archive['name'], names
        if key in checked_groups:
            continue
        checked_groups.add(key)
        digest = hashlib.sha256()
        count = 0
        for name in names:
            with (folder / name).open('rb') as stream:
                for chunk in iter(lambda: stream.read(4 * 1024**2), b''):
                    digest.update(chunk)
                    count += len(chunk)
        if (count, digest.hexdigest()) != verified[archive['name']]:
            raise ValueError('Split parts do not reconstruct the pinned archive')

    return {'mirror_bases': base, 'assets': {
        name: mirrored_asset({'name': name, 'bytes': size, 'sha256': digest}, base)
        for name, (size, digest) in sorted(verified.items())
    }}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('--base-url', required=True, help='Public HTTPS ModelScope directory')
    parser.add_argument('--asset-dir', type=Path, help='Defaults to the manifest directory')
    parser.add_argument('--notices-dir', type=Path, default=ROOT)
    parser.add_argument('--dry-run', action='store_true', required=True, help='Verify and print JSON locally')
    args = parser.parse_args(argv)
    try:
        data = json.loads(args.manifest.read_text(encoding='utf-8-sig'))
        result = plan(data, (args.asset_dir or args.manifest.parent).resolve(), args.base_url, args.notices_dir)
    except (ValueError, TypeError, KeyError, OSError) as exc:
        parser.exit(1, f'Mirror validation failed: {exc}\n')
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
