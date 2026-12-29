"""Build standalone repair packs from an exact local release. Never uploads."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import zipfile
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from vwa.app import component_operations as ops

DATASET = "https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror"
TREE = "https://www.modelscope.cn/api/v1/datasets/Transilent/vwa-release-mirror/repo/tree"


def repair_member(member):
    # Preserve the metadata of the published Qwen archive in both build modes.
    qwen = member.startswith('VWA/dependencies/vocal2midi/inference/qwen3asr_dml/bin/')
    entry = zipfile.ZipInfo(member, (2026, 12, 13, 0, 0, 0) if qwen else (1980, 1, 1, 0, 0, 0))
    entry.create_system = 0
    entry.compress_type = zipfile.ZIP_DEFLATED
    entry.external_attr = (0o600 if qwen else 0o100644) << 16
    return entry


def build_pack_from_dir(source_dir, items, destination):
    """Build a verified standalone repair ZIP directly from a local VWA runtime directory."""
    source_dir = Path(source_dir).resolve()
    with TemporaryDirectory(dir=destination.parent, ignore_cleanup_errors=True) as scratch:
        staged = Path(scratch) / destination.name
        with zipfile.ZipFile(staged, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as pack:
            for item in sorted(items, key=lambda row: row['file']):
                src_file = (source_dir / item['file']).resolve()
                if not src_file.is_relative_to(source_dir) or not src_file.is_file():
                    raise FileNotFoundError(f'Missing runtime input file: {item["file"]}')
                if src_file.stat().st_size != item['bytes']:
                    raise ValueError(f'Wrong runtime input size: {item["file"]}')
                member = 'VWA/' + item['file']
                entry = repair_member(member)
                digest = hashlib.sha256()
                with src_file.open('rb') as src, pack.open(entry, 'w') as out:
                    while chunk := src.read(1024**2):
                        digest.update(chunk)
                        out.write(chunk)
                if digest.hexdigest() != item['sha256']:
                    raise ValueError(f'Wrong runtime input SHA-256: {item["file"]}')
        with staged.open('rb') as stream:
            pin = hashlib.file_digest(stream, 'sha256').hexdigest()
        if destination.exists():
            with destination.open('rb') as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() != pin:
                    raise FileExistsError(destination)
        else:
            staged.rename(destination)
    return {'name': destination.name, 'sha256': pin, 'bytes': destination.stat().st_size}


def build_pack(archive, items, destination):
    with TemporaryDirectory(dir=destination.parent, ignore_cleanup_errors=True) as scratch:
        staged = Path(scratch) / destination.name
        with zipfile.ZipFile(staged, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as pack:
            for item in sorted(items, key=lambda row: row['file']):
                member = 'VWA/' + item['file']
                if archive.getinfo(member).file_size != item['bytes']:
                    raise ValueError(f'Wrong release input size: {member}')
                entry = repair_member(member)
                digest = hashlib.sha256()
                with archive.open(member) as src, pack.open(entry, 'w') as out:
                    while chunk := src.read(1024**2):
                        digest.update(chunk)
                        out.write(chunk)
                if digest.hexdigest() != item['sha256']:
                    raise ValueError(f'Wrong release input SHA-256: {member}')
        with staged.open('rb') as stream:
            pin = hashlib.file_digest(stream, 'sha256').hexdigest()
        if destination.exists():
            with destination.open('rb') as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() != pin:
                    raise FileExistsError(destination)
        else:
            staged.rename(destination)
    return {'name': destination.name, 'sha256': pin, 'bytes': destination.stat().st_size}



def verify_public(built, out, revision):
    if not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('Expected the full immutable ModelScope commit')
    directory = 'components/core-repair'
    query = urlencode({'Revision': revision, 'Root': directory})
    with urlopen(f'{TREE}?{query}', timeout=20) as response:
        metadata = {entry['Path']: entry for entry in json.load(response)['Data']['Files']}
    for row in built.values():
        asset = row['asset']
        path = f"{directory}/{asset['name']}"
        entry = metadata.get(path, {})
        if (entry.get('Size'), entry.get('Sha256')) != (asset['bytes'], asset['sha256']):
            raise ValueError(f'Missing public pack or unexpected size/SHA-256: {path}')
        url = f'{DATASET}/resolve/{revision}/{quote(path, safe="/")}'
        length = asset['bytes']
        with (out / asset['name']).open('rb') as local:
            for first in (0, max(0, length - 1024)):
                size = min(1024, length - first)
                last = first + size - 1
                local.seek(first)
                request = Request(url, headers={'Range': f'bytes={first}-{last}', 'Accept-Encoding': 'identity'})
                with urlopen(request, timeout=25) as response:
                    if (response.status != 206
                            or response.getheader('Content-Range') != f'bytes {first}-{last}/{length}'
                            or response.read(size + 1) != local.read(size)):
                        raise ValueError(f'Public pack fails Range verification: {path}')
        asset.update(url=url, mirrors=[{'id': 'modelscope', 'url': url, 'priority': 5, 'region': 'cn'}])
    return {'core_repair_packs': built}


def repair_pin(key, items):
    if key == 'qwen_runtime':
        return ops.feature_components._runtime_inventory_sha(items)
    return ops._core_inventory_pin(items)


def repair_items(key, entries):
    if key == 'qwen_runtime':
        data = json.loads((ROOT / 'components/runtime-features.json').read_text(encoding='utf-8'))
        items = data['features']['chinese']['runtime_files']
        pins = {row['file']: (row['bytes'], row['sha256']) for row in entries}
        if any(pins.get(row['file']) != (row['bytes'], row['sha256']) for row in items):
            raise ValueError('Qwen runtime inventory mismatch')
        return items
    selectors = ops._CORE_FILES[key]
    return [item for item in entries if any(
        item['file'] == selector or (selector.endswith('/') and item['file'].startswith(selector))
        for selector in selectors)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    src_group = parser.add_mutually_exclusive_group(required=True)
    src_group.add_argument('--core', type=Path, help='Release Core/Full ZIP archive')
    src_group.add_argument('--from-dir', type=Path, help='Local verified VWA runtime directory')
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--component', action='append', choices=(*ops._CORE_FILES, 'qwen_runtime'), required=True)
    parser.add_argument('--verify-public', metavar='MODELSCOPE_COMMIT')
    args = parser.parse_args()
    if len(set(args.component)) != len(args.component):
        parser.error('Duplicate --component')
    args.out.mkdir(parents=True, exist_ok=True)
    built = {}
    source_manifest = json.loads((ROOT / 'dependencies/manifest.json').read_text(encoding='utf-8-sig'))
    if args.from_dir is not None:
        for key in args.component:
            items = repair_items(key, source_manifest['entries'])
            if not items:
                raise ValueError(f'{key} has no entries in dependencies/manifest.json')
            inventory = repair_pin(key, items)
            destination = args.out / f'VWA-Repair-{key}-{inventory[:16]}.zip'
            built[key] = {'inventory_sha256': inventory, 'files': len(items),
                          'asset': build_pack_from_dir(args.from_dir, items, destination)}
    else:
        with zipfile.ZipFile(args.core) as archive:
            member_manifest = json.loads(archive.read('VWA/dependencies/manifest.json'))
            remote_pins = {item['file']: (item['bytes'], item['sha256']) for item in member_manifest['entries']}
            for key in args.component:
                items = repair_items(key, source_manifest['entries'])
                if not items or any(remote_pins.get(item['file']) != (item['bytes'], item['sha256']) for item in items):
                    raise ValueError(f'{key} does not match the packaged release inventory')
                inventory = repair_pin(key, items)
                destination = args.out / f'VWA-Repair-{key}-{inventory[:16]}.zip'
                built[key] = {'inventory_sha256': inventory, 'files': len(items),
                              'asset': build_pack(archive, items, destination)}
    # Local receipt only. Runtime must not use an entry until it has a verified public URL.
    (args.out / 'STAGED-RECEIPT.json').write_text(json.dumps(built, indent=2) + '\n', encoding='utf8')
    result = verify_public(built, args.out, args.verify_public) if args.verify_public else built
    if args.verify_public:
        (args.out / 'PUBLIC-ROUTES.json').write_text(json.dumps(result, indent=2) + '\
', encoding='utf8')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
