"""Frozen VWA v4.2.4 client update discovery & compatibility contract."""
from __future__ import annotations

import json
import re

ALLOWED_MIRROR_KEYS = frozenset(('id', 'base_url', 'priority', 'region'))
MODELSCOPE_RELEASES = 'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/files'
GITHUB_RELEASES = 'https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases'
_SEMVER_RE = re.compile(r'^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$')


def semver_key(ver: str):
    m = _SEMVER_RE.fullmatch(str(ver or '').strip())
    if not m:
        raise ValueError(f'Invalid version: {ver!r}')
    pre = m.group(4) or ''
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), 0 if pre else 1, pre)


def validate_mirror_bases(rows):
    if not isinstance(rows, list) or len(rows) > 16:
        raise ValueError('Invalid mirror_bases list')
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('Invalid mirror record')
        extra = set(row.keys()) - ALLOWED_MIRROR_KEYS
        if extra:
            raise ValueError(f'Unknown mirror_bases keys rejected by v4.2.4 vwa_net: {sorted(extra)}')
        url = str(row.get('base_url') or '')
        if not url.startswith('https://'):
            raise ValueError('Mirror base_url must be HTTPS')
        if 'modelscope.cn' in url and not re.search(r'/resolve/[0-9a-fA-F]{40}(/|$)', url):
            raise ValueError('ModelScope mirror_bases must be pinned to 40-hex commit SHA')
    return rows


def evaluate_cutover(channels_bytes: bytes, assets_bytes: bytes, *, installed='4.2.4', channel='stable', source='auto'):
    """Simulate a shipped v4.2.4 client reading v4.3.x channels.json + release-assets.json."""
    ch_doc = json.loads(channels_bytes.decode('utf-8-sig'))
    if not isinstance(ch_doc, dict) or ch_doc.get('schema') != 1:
        raise ValueError('v4.2.4 requires channels.json schema == 1')
    channels = ch_doc.get('channels') or {}
    if channel == 'beta':
        candidates = [channels[k] for k in ('stable', 'beta') if isinstance(channels.get(k), dict)]
        entry = max(candidates, key=lambda r: semver_key(r['version'])) if candidates else None
    else:
        entry = channels.get('stable')
    if not isinstance(entry, dict):
        raise ValueError(f'Missing channel {channel}')
    if 'mirror_bases' in entry:
        validate_mirror_bases(entry['mirror_bases'])

    target = str(entry['version']).removeprefix('v')
    available = semver_key(target) > semver_key(installed)
    if not available:
        return {'available': False, 'version': target, 'update': None, 'full_package_required': False}

    try:
        inv = json.loads(assets_bytes.decode('utf-8-sig'))
    except (UnicodeError, json.JSONDecodeError) as exc:
        return {
            'available': True, 'version': target, 'update': None,
            'full_package_required': False, 'status': 'metadata_invalid', 'error': str(exc),
        }
    if not isinstance(inv, dict):
        return {
            'available': True, 'version': target, 'update': None,
            'full_package_required': False, 'status': 'metadata_invalid', 'error': 'not_object',
        }
    if 'mirror_bases' in inv:
        validate_mirror_bases(inv['mirror_bases'])

    full_required = inv.get('full_package_required') is True
    # v4.2.4 ignores unknown "v2" key and rejects top-level program_update when full_package_required is True
    update = None if full_required else inv.get('program_update')
    release_url = MODELSCOPE_RELEASES if source != 'direct' else f'{GITHUB_RELEASES}/tag/v{target}'
    return {
        'available': True,
        'version': target,
        'update': update,
        'full_package_required': full_required,
        'full_package_notice': str(inv.get('full_package_notice') or ''),
        'status': 'setup_required' if full_required else ('downloadable' if isinstance(update, dict) else 'incompatible_runtime'),
        'release_url': release_url,
    }
