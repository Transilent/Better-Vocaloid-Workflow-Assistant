"""Check staged ModelScope component assets and derive immutable download routes.

Without --revision this is a local dry run. With --revision, verify anonymously.
This tool never uploads, and changes the runtime manifest only with --attach.
"""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sys
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

REPO = 'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror'
TREE = 'https://www.modelscope.cn/api/v1/datasets/Transilent/vwa-release-mirror/repo/tree'
HEX = re.compile(r'[a-f0-9]{64}')


def inventories(plan, stage):
    rows = json.loads(plan.read_text(encoding='utf-8-sig'))
    seen = set()
    for row in rows:
        name = row['path']
        path = PurePosixPath(name)
        if (len(path.parts) < 3 or path.parts[0] != 'components' or name != path.as_posix()
                or re.search(r'[\\:*?\x00-\x1f]', name) or '..' in path.parts or name in seen
                or type(row['bytes']) is not int or row['bytes'] <= 0 or not HEX.fullmatch(row['sha256'])):
            raise ValueError(f'Unsafe or duplicate inventory item: {name}')
        local = stage.joinpath(*path.parts).resolve(strict=True)
        if not local.is_relative_to(stage) or local.stat().st_size != row['bytes']:
            raise ValueError(f'Wrong staging path or size: {name}')
        with local.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != row['sha256']:
                raise ValueError(f'Wrong staging hash: {name}')
        seen.add(name)
    actual = {item.relative_to(stage).as_posix() for item in stage.rglob('*') if item.is_file()}
    if actual != seen:
        raise ValueError('Stage contains missing or unreviewed files.')
    return rows


def remote_tree(revision, folder):
    query = urlencode({'Revision': revision, 'Root': str(folder)})
    with urlopen(f'{TREE}?{query}', timeout=20) as response:
        payload = json.loads(response.read(4 * 1024**2))
    return {entry['Path']: entry for entry in payload['Data']['Files']}


def verify_remote(row, stage, revision, listing):
    name, size, sha = row['path'], row['bytes'], row['sha256']
    remote = listing.get(name, {})
    if (remote.get('Size'), remote.get('Sha256', '').lower()) != (size, sha):
        raise ValueError(f'Public inventory does not match: {name}')
    url = f'{REPO}/resolve/{revision}/{quote(name, safe="/")}'
    if size <= 65536:
        with urlopen(Request(url, headers={'Accept-Encoding': 'identity'}), timeout=25) as response:
            raw = response.read(size + 1)
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != sha:
            raise ValueError(f'Public download hash mismatch: {name}')
    else:
        with (stage / name).open('rb') as local:
            for offset in (0, size - 1024):
                end = offset + 1023
                local.seek(offset)
                request = Request(url, headers={'Range': f'bytes={offset}-{end}', 'Accept-Encoding': 'identity'})
                with urlopen(request, timeout=25) as response:
                    if (response.status != 206 or response.getheader('Content-Range') != f'bytes {offset}-{end}/{size}'
                            or response.read(1025) != local.read(1024)):
                        raise ValueError(f'Public Range mismatch: {name}, offset {offset}')
    return {**row, 'url': url}


def attach(routes, receipt, path):
    data = json.loads(path.read_bytes())
    for row in routes:
        if row['mode'] == 'notice':
            continue
        identity = {'bytes': row['bytes'], 'sha256': row['sha256']}
        url = row['url']
        mirror = {'id': 'modelscope', 'url': url, 'priority': 5, 'region': 'cn'}
        if row['mode'] == 'repair':
            source = receipt[row['component']]
            name = PurePosixPath(row['path']).name
            if (source['asset']['name'] != name or any(source['asset'][key] != value for key, value in identity.items())):
                raise ValueError(f'Archive identity differs from build receipt: {name}')
            data.setdefault('core_repair_packs', {})[row['component']] = {
                'inventory_sha256': source['inventory_sha256'],
                'asset': {'name': name, **identity, 'url': url, 'mirrors': [mirror]},
            }
        elif row['mode'] == 'file':
            catalog = data.setdefault('component_mirrors', [])
            item = next((entry for entry in catalog if all(entry.get(k) == v for k, v in identity.items())), None)
            if item is None:
                item = {**identity, 'mirrors': []}
                catalog.append(item)
            if all(existing['url'] != url for existing in item['mirrors']):
                item['mirrors'].append(mirror)
        else:
            raise ValueError('Unknown asset mode.')
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n', encoding='utf8')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('plan', type=Path)
    p.add_argument('stage', type=Path)
    p.add_argument('--revision')
    p.add_argument('--repair-build-receipt', type=Path)
    p.add_argument('--attach', type=Path)
    args = p.parse_args()
    stage = args.stage.resolve(strict=True)
    rows = inventories(args.plan, stage)
    if args.revision:
        if not re.fullmatch(r'[a-f0-9]{40}', args.revision):
            p.error('Provide the immutable ModelScope commit ID.')
        folders = {str(PurePosixPath(row['path']).parent) for row in rows}
        listings = {folder: remote_tree(args.revision, folder) for folder in sorted(folders)}
        rows = [verify_remote(row, stage, args.revision, listings[str(PurePosixPath(row['path']).parent)]) for row in rows]
    if args.attach:
        if not args.revision or not args.repair_build_receipt:
            p.error('--attach requires --revision and --repair-build-receipt')
        attach(rows, json.loads(args.repair_build_receipt.read_bytes()), args.attach)
    print(json.dumps({'revision': args.revision, 'verified': rows}, indent=2))


if __name__ == '__main__':
    main()
