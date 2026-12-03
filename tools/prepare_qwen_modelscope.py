import argparse, hashlib, json, re
from pathlib import Path, PurePosixPath
import sys
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from vwa.preparation.download_sources import mirror_records

DATASET = 'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror'
API = 'https://www.modelscope.cn/api/v1/datasets/Transilent/vwa-release-mirror/repo/tree'
DIRECTORY = 'components/qwen3-asr-dml/ba77390c544ce36b6736d95a1c25adcf4651566c'

def qwen_inputs(installed):
    features = json.loads((ROOT / 'components/runtime-features.json').read_text(encoding='utf8'))
    deps = {entry['file']: entry for entry in json.loads(
        (ROOT / 'dependencies/manifest.json').read_text(encoding='utf8'))['entries']}
    result = []
    for item in features['features']['chinese']['files']:
        name = PurePosixPath(item['file']).name
        manifest = deps[item['file']]
        identity = item['bytes'], item['sha256']
        if identity != (manifest['bytes'], manifest['sha256']):
            raise ValueError('Qwen dependency pin mismatch')
        source = (installed / item['file']).resolve(strict=True)
        if not source.is_relative_to(installed) or source.stat().st_size != identity[0]:
            raise ValueError(f'Wrong local file: {name}')
        with source.open('rb') as f:
            if hashlib.file_digest(f, 'sha256').hexdigest() != identity[1]:
                raise ValueError(f'Local asset SHA-256 mismatch: {name}')
        result.append({'name': name, 'bytes': identity[0], 'sha256': identity[1],
                       'source': str(source), 'upstream': item['url'], 'repository_path': DIRECTORY + '/' + name})
    return result

def verify_public(rows, revision):
    if not re.fullmatch(r'[a-f0-9]{40}', revision):
        raise ValueError('Use the full immutable ModelScope commit ID')
    query = urlencode({'Revision': revision, 'Root': DIRECTORY})
    with urlopen(API + '?' + query, timeout=15) as response:
        files = {entry['Path']: entry for entry in json.loads(response.read(2 * 1024**2))['Data']['Files']}
    result = []
    for entry in rows:
        path = entry['repository_path']
        if path != DIRECTORY + '/' + entry['name']:
            raise ValueError('Unexpected repository path')
        remote = files.get(path)
        if not remote or (remote['Size'], remote['Sha256']) != (entry['bytes'], entry['sha256']):
            raise ValueError(f'ModelScope metadata does not match VWA pins: {path}')
        url = f'{DATASET}/resolve/{revision}/{quote(path, safe="/")}'
        request = Request(url, headers={'Range': 'bytes=0-0', 'Accept-Encoding': 'identity', 'User-Agent': 'VWA-component-mirror-check'})
        with urlopen(request, timeout=15) as response:
            if (response.status != 206 or response.headers.get('Content-Range') != f"bytes 0-0/{entry['bytes']}"
                    or len(response.read(2)) != 1):
                raise ValueError(f'ModelScope did not honor Range: {path}')
        result.append({'bytes': entry['bytes'], 'sha256': entry['sha256'],
                       'mirrors': mirror_records([{'id':'modelscope', 'url':url, 'region':'cn','priority':10}])})
    return result

def main():
    p = argparse.ArgumentParser(description='Prepare or verify a public Qwen3-ASR ModelScope mirror; does not upload.')
    p.add_argument('--installed', type=Path, required=True)
    p.add_argument('--verify-public', metavar='MODELSCOPE_COMMIT')
    args = p.parse_args()
    rows = qwen_inputs(args.installed.resolve(strict=True))
    result = {'assets': rows, 'upstream_license_notice_required': True}
    if args.verify_public:
        result['component_mirrors'] = verify_public(rows, args.verify_public)
    print(json.dumps(result, indent=2, ensure_ascii=False))
if __name__ == '__main__':
    main()
