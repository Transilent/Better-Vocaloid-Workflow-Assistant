"""Verified app updates; inference runtimes and user state remain local."""
import json
import os
from pathlib import Path

from vwa.app.vwa_io import atomic_json, installation_version_data, semver_key
import subprocess
from urllib.parse import quote

from vwa.app.vwa_paths import effective_data_root
from vwa.app.common import ROOT, file_hash, load_config, environment_value
from vwa.app.vwa_net import mirror_records, mirrored_asset
from vwa.preparation.download_sources import normalize_source, read_small
from vwa.app.vwa_paths import ensure_install_root_on_path


ensure_install_root_on_path()

REPO = 'Transilent/Better-Vocaloid-Workflow-Assistant'
RELEASES = 'https://github.com/' + REPO + '/releases'
API = 'https://api.github.com/repos/' + REPO + '/releases/latest'
CHANNELS_TAG = 'channels'
CHANNELS_NAME = 'channels.json'
CHANNELS_URL = RELEASES + '/download/' + CHANNELS_TAG + '/' + CHANNELS_NAME
MODELSCOPE_CHANNELS_URL = (
    'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/master/channels/channels.json'
)
MODELSCOPE_RELEASES = 'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/files'
UPDATE_NAME = 'VWA-App-Update.zip'
PROGRAM_UPDATE_NAME = 'VWA-Program-Update.zip'
MAX_UPDATE_BYTES = 64 * 1024**2


DEFAULT_FULL_PACKAGE_NOTICE = (
    '本次更新包含底层架构、更新器或运行库升级，需前往发布页下载最新完整便携包。'
    '迁移时请保留原目录中的 jobs、config.json 与 user-presets，即可完整保留任务与个人设置。'
)


def current_version():
    return installation_version_data(ROOT)['version']


def normalize_channel(value):
    text = str(value or 'stable').strip().lower()
    return 'beta' if text in ('beta', 'prerelease') else 'stable'


def infer_release_channel(version, declared=None):
    if isinstance(declared, str) and declared.strip().lower() in ('stable', 'beta', 'prerelease'):
        return normalize_channel(declared)
    if isinstance(version, str) and '-' in version:
        return 'beta'
    return 'stable'


def current_channel():
    try:
        data = installation_version_data(ROOT)
        declared = data.get('channel')
        return infer_release_channel(data.get('version'), declared)
    except (OSError, ValueError, TypeError):
        return 'stable'


version_key = semver_key


def is_newer(candidate, installed=None):
    return version_key(candidate) > version_key(installed or current_version())


def asset_url(version, name):
    return RELEASES + '/download/v' + version.removeprefix('v') + '/' + quote(name, safe='')


def release_page_url(version=None, source='auto'):
    """Return the browser-accessible release page matching the user's download route."""
    route = normalize_source(source)
    if route != 'direct':
        return MODELSCOPE_RELEASES
    clean = str(version or '').strip().removeprefix('v')
    return RELEASES + (f'/tag/v{clean}' if clean else '/latest')


def legacy_release(inventory):
    archive = inventory.get('archive') or {}
    if archive.get('name') not in ('VWA-Windows-x64.zip', 'BVWA-Windows-x64.zip') or not inventory.get('parts'):
        raise OSError('暂时无法读取版本信息，请切换下载方式后重试。')
    return {'version': None, 'available': False, 'legacy': True, 'update': None,
            'url': RELEASES + '/latest',
            'notes': '当前发布版尚未提供自动更新信息。请从发布页面查看版本并下载完整便携包。'}


def compatible_update(inventory, *, root=None):
    from tools.update_apply import desktop_identity, require_inplace_versions, runtime_patch_name
    root = Path(ROOT if root is None else root).resolve()
    version_meta = installation_version_data(root)
    installed_ver = version_meta.get('version')
    target_ver = inventory.get('version')
    if not isinstance(installed_ver, str) or not isinstance(target_ver, str):
        return None
    try:
        if version_key(target_ver) <= version_key(installed_ver):
            return None
    except ValueError:
        return None
    if inventory.get('full_package_required') is True:
        return None
    min_inplace = inventory.get('min_inplace_version')
    if isinstance(min_inplace, str) and min_inplace.strip() and installed_ver:
        try:
            if version_key(installed_ver) < version_key(min_inplace.strip()):
                return None
        except ValueError:
            pass
    try:
        require_inplace_versions(installed_ver, inventory.get('version'))
    except ValueError:
        return None
    installed = desktop_identity(version_meta)
    if not installed:
        return None
    local_runtime_sha = file_hash(root / 'dependencies/manifest.json')
    item = inventory.get('program_update')
    if (isinstance(item, dict) and desktop_identity(item) == installed
            and item.get('runtime_sha256') == local_runtime_sha):
        return mirrored_asset(item, inventory.get('mirror_bases'), immutable=True)
    patches = inventory.get('runtime_patches')
    if isinstance(patches, list):
        for patch in patches:
            if (isinstance(patch, dict) and desktop_identity(patch) == installed
                    and patch.get('source_runtime_sha256') == local_runtime_sha):
                try:
                    runtime_patch_name(patch)
                except ValueError:
                    continue
                return mirrored_asset(dict(patch, kind='runtime_patch'), inventory.get('mirror_bases'), immutable=True)
    return None


def channel_sources(source):
    """Return ordered static channels.json endpoints independently of reader identity."""
    source = normalize_source(source)
    if source == 'direct':
        return (CHANNELS_URL,)
    if source in ('auto', 'modelscope'):
        return (MODELSCOPE_CHANNELS_URL, CHANNELS_URL)
    return (CHANNELS_URL, MODELSCOPE_CHANNELS_URL)


def _release_status(release):
    if not release.get('available'):
        return 'up_to_date'
    explicit = release.get('status')
    if explicit in ('metadata_unavailable', 'metadata_invalid', 'signature_invalid', 'setup_required',
                    'incompatible_runtime', 'downloadable'):
        return explicit
    if isinstance(release.get('update'), dict):
        return 'downloadable'
    if release.get('full_package_required') is True:
        return 'setup_required'
    return 'incompatible_runtime'


def normalize_release(release):
    """Keep availability, downloadable payload and release notes on one source of truth."""
    if not isinstance(release, dict):
        return release
    result = dict(release)
    available = bool(result.get('available') and result.get('version'))
    result['available'] = available
    if not available:
        result['update'] = None
        if not result.get('legacy'):
            result['notes'] = ''
        result['full_package_required'] = False
        result['full_package_notice'] = ''
        result['metadata_error'] = ''
    elif result.get('full_package_required') is True:
        result['update'] = None
    if not isinstance(result.get('update'), dict):
        result['update'] = None
    result['status'] = _release_status(result)
    return result


def _channel_metadata(version, target_channel, requested_channel):
    installed_ch = current_channel()
    awaiting_graduation = False
    if version and requested_channel == 'stable' and installed_ch == 'beta':
        try:
            awaiting_graduation = version_key(version) < version_key(current_version())
        except (OSError, KeyError, ValueError, TypeError):
            awaiting_graduation = False
    return {
        'channel': infer_release_channel(version, target_channel),
        'requested_channel': requested_channel,
        'installed_channel': installed_ch,
        'awaiting_stable_graduation': awaiting_graduation,
    }


def _select_channel_entry(manifest, requested_channel):
    """Select the forward-only target entry from a static channels.json manifest."""
    if not isinstance(manifest, dict) or manifest.get('schema') != 1:
        return None
    channels = manifest.get('channels')
    if not isinstance(channels, dict):
        return None

    def clean(name):
        row = channels.get(name)
        if not isinstance(row, dict):
            return None
        ver = row.get('version')
        if not isinstance(ver, str) or not ver.strip():
            return None
        ver = ver.strip().removeprefix('v')
        try:
            key = version_key(ver)
        except ValueError:
            return None
        if name == 'stable' and key[3] == 0:
            # Stable slot must never point at a prerelease version.
            return None
        entry = {
            'version': ver,
            'channel': 'stable' if name == 'stable' else infer_release_channel(ver, row.get('channel')),
            'notes': str(row.get('notes') or ''),
            'assets_url': str(row.get('assets_url') or '').strip(),
        }
        if 'mirror_bases' in row:
            entry['mirror_bases'] = mirror_records(row['mirror_bases'], base=True, immutable=True)
        return entry

    stable_entry = clean('stable')
    if requested_channel == 'stable':
        return stable_entry
    beta_entry = clean('beta')
    candidates = [item for item in (stable_entry, beta_entry) if item is not None]
    if not candidates:
        return None
    # Strategy 1 (natural forward graduation): beta subscribers also graduate
    # to stable whenever stable has a higher SemVer than the latest beta.
    return max(candidates, key=lambda item: version_key(item['version']))


def _release_from_inventory(inventory, *, requested_channel='stable'):
    version = inventory.get('version')
    if not version:
        return legacy_release(inventory)
    version_key(version)
    full_required = bool(inventory.get('full_package_required') is True)
    full_notice = str(inventory.get('full_package_notice') or '').strip()
    if full_required and not full_notice:
        full_notice = DEFAULT_FULL_PACKAGE_NOTICE
    available = is_newer(version)
    return normalize_release({
        'version': version, 'notes': inventory.get('release_notes', ''),
        'url': RELEASES + '/tag/v' + version, 'available': available,
        'update': compatible_update(inventory) if available else None,
        'full_package_required': full_required,
        'full_package_notice': full_notice,
        **_channel_metadata(version, inventory.get('channel'), requested_channel),
    })


def _release_from_channel_entry(entry, source, reader, requested_channel):
    version = entry['version']
    available = is_newer(version)
    result = {
        'version': version,
        'notes': entry.get('notes', ''),
        'url': RELEASES + '/tag/v' + version,
        'available': available,
        'update': None,
        'full_package_required': False,
        'full_package_notice': '',
        **_channel_metadata(version, entry.get('channel'), requested_channel),
    }
    if not available:
        return normalize_release(result)
    inventory_url = asset_url(version, 'release-assets.json')
    try:
        options = {'mirror_bases': entry['mirror_bases']} if entry.get('mirror_bases') else {}
        inventory = json.loads(reader(inventory_url, source, **options))
    except InterruptedError:
        raise
    except OSError as exc:
        result['status'] = 'metadata_unavailable'
        result['metadata_error'] = str(exc)
        return normalize_release(result)
    except json.JSONDecodeError as exc:
        result['status'] = 'metadata_invalid'
        result['metadata_error'] = str(exc)
        return normalize_release(result)
    if not isinstance(inventory, dict):
        result['status'] = 'metadata_invalid'
        result['metadata_error'] = '更新清单格式无效。'
        return normalize_release(result)
    if inventory.get('version') and inventory['version'] != version:
        raise ValueError('更新清单与发布版本不一致。')
    if inventory.get('release_notes') and not result['notes']:
        result['notes'] = inventory['release_notes']
    if entry.get('mirror_bases'):
        bases = mirror_records(inventory.get('mirror_bases', []), base=True, immutable=True)
        combined = {row['base_url']: row for row in (*entry['mirror_bases'], *bases)}
        inventory['mirror_bases'] = list(combined.values())[:16]
    try:
        result['update'] = compatible_update(inventory)
    except OSError as exc:
        result['status'] = 'incompatible_runtime'
        result['metadata_error'] = str(exc)
        result['update'] = None
    if inventory.get('full_package_required') is True:
        result['full_package_required'] = True
        result['full_package_notice'] = str(inventory.get('full_package_notice') or DEFAULT_FULL_PACKAGE_NOTICE)
    return normalize_release(result)


def _discover_channel(source, reader, requested_channel):
    urls = channel_sources(source)
    for url in urls:
        try:
            selected = _select_channel_entry(json.loads(reader(url, source)), requested_channel)
            if selected is not None:
                return selected
        except InterruptedError:
            raise
        except (OSError, KeyError, ValueError, TypeError):
            continue
    return None


def check_release(source='auto', reader=read_small, *, channel=None, check=None, timeout=None):
    """Read release metadata using static manifests first to avoid GitHub API rate limits.

    - Routes explicitly by ``source`` (independent of whether ``reader`` is wrapped),
      preferring ModelScope static ``channels/channels.json`` for ``auto`` / ``modelscope``
      and ``beta`` subscribers before falling back to GitHub static manifests and REST API.
    - Forward-only Strategy 1: channel switches never downgrade; beta installs
      switched back to ``stable`` report ``awaiting_stable_graduation=True`` until
      a higher stable release ships.
    """
    source = normalize_source(source)
    requested_channel = normalize_channel(channel if channel is not None else current_channel())
    allow_pre = requested_channel != 'stable'
    using_default_reader = reader is read_small

    if using_default_reader and (check is not None or timeout is not None):
        def _bound_reader(url, route, **kwargs):
            opts = dict(kwargs)
            if timeout is not None:
                opts.setdefault('timeout', timeout)
            if check is not None:
                opts.setdefault('check', check)
            return read_small(url, route, **opts)
        active_reader = _bound_reader
    else:
        active_reader = reader

    if using_default_reader:
        from vwa.app import velopack_bridge
        if velopack_bridge.is_velopack_install():
            return normalize_release(velopack_bridge.check_update(source, channel=requested_channel, check=check))

    if allow_pre or source in ('auto', 'modelscope'):
        selected = _discover_channel(source, active_reader, requested_channel)
        if selected is not None:
            return _release_from_channel_entry(selected, source, active_reader, requested_channel)

    inventory_url = RELEASES + '/latest/download/release-assets.json'
    parsed = {}
    try:
        inventory = json.loads(active_reader(inventory_url, source))
        parsed = _release_from_inventory(inventory, requested_channel=requested_channel)
        if not allow_pre and (parsed.get('version') or parsed.get('legacy')):
            return parsed
    except InterruptedError:
        raise
    except (OSError, KeyError, ValueError, json.JSONDecodeError):
        pass

    if allow_pre:
        try:
            choices = json.loads(active_reader(API.removesuffix('/latest') + '?per_page=12', source))
            release = max((row for row in choices if isinstance(row, dict) and not row.get('draft')),
                          key=lambda row: version_key(row['tag_name']))
        except (ValueError, KeyError, TypeError, OSError) as error:
            if isinstance(error, InterruptedError):
                raise
            if not parsed:
                raise
            return parsed
    else:
        try:
            release = json.loads(active_reader(API, source))
        except InterruptedError:
            raise
        except (OSError, ValueError, json.JSONDecodeError):
            selected = _discover_channel(source, active_reader, requested_channel)
            if selected is not None:
                return _release_from_channel_entry(selected, source, active_reader, requested_channel)
            raise
    if release.get('draft') or (release.get('prerelease') and not allow_pre):
        raise ValueError('没有可用的正式版本。')
    version = release['tag_name'].removeprefix('v')
    version_key(version)
    target_ch = 'beta' if release.get('prerelease') else infer_release_channel(version)
    result = normalize_release({'version': version, 'notes': release.get('body', ''),
              'url': RELEASES + '/tag/v' + version, 'available': is_newer(version),
              'update': None, 'full_package_required': False, 'full_package_notice': '',
              **_channel_metadata(version, target_ch, requested_channel)})
    if result['available']:
        try:
            inventory = json.loads(active_reader(asset_url(version, 'release-assets.json'), source))
        except InterruptedError:
            raise
        except OSError as exc:
            result['status'] = 'metadata_unavailable'
            result['metadata_error'] = str(exc)
            return normalize_release(result)
        except json.JSONDecodeError as exc:
            result['status'] = 'metadata_invalid'
            result['metadata_error'] = str(exc)
            return normalize_release(result)
        if not isinstance(inventory, dict):
            result['status'] = 'metadata_invalid'
            result['metadata_error'] = '更新清单格式无效。'
            return normalize_release(result)
        if inventory.get('version') and inventory['version'] != version:
            raise ValueError('更新清单与发布版本不一致。')
        try:
            result['update'] = compatible_update(inventory)
        except OSError as exc:
            result['status'] = 'incompatible_runtime'
            result['metadata_error'] = str(exc)
            result['update'] = None
        if inventory.get('full_package_required') is True:
            result['full_package_required'] = True
            result['full_package_notice'] = str(inventory.get('full_package_notice') or DEFAULT_FULL_PACKAGE_NOTICE)
    return normalize_release(result)


SILENT_UPDATE_MAX_BYTES = 150 * 1024 * 1024


def update_download_bytes(release):
    """Return expected download byte count for a release update record, or 0 if unknown."""
    if not isinstance(release, dict):
        return 0
    item = release.get('update')
    if not isinstance(item, dict):
        return 0
    try:
        return max(0, int(item.get('download_bytes') or item.get('bytes') or 0))
    except (TypeError, ValueError):
        return 0


def is_silent_download_eligible(release, max_bytes=SILENT_UPDATE_MAX_BYTES):
    """True when an available program/patch update is small enough for silent background download."""
    if not isinstance(release, dict) or not release.get('available'):
        return False
    if not isinstance(release.get('update'), dict):
        return False
    size = update_download_bytes(release)
    return 0 < size < int(max_bytes)


def prepare_update(release, source='auto', progress=lambda *args: None, check=None,
                   root=None, downloader=None, workers=None):
    source = normalize_source(source)
    if not isinstance(release, dict):
        raise ValueError('更新信息无效，请重新检查更新。')
    if not release.get('available') or not isinstance(release.get('update'), dict):
        raise ValueError('当前没有可下载的可用更新，请重新检查更新。')
    root = Path(ROOT if root is None else root).resolve()
    version = release['version']
    version_key(version)
    installed = _installed_version(root)
    if not is_newer(version, installed):
        raise ValueError(f'更新目标 {version} 不高于当前安装版本 {installed}，无需下载；请重新检查更新。')
    if (downloader is None
            and (release.get('velopack')
                 or (isinstance(release.get('update'), dict)
                     and release['update'].get('kind') == 'velopack'))):
        from vwa.app import velopack_bridge
        return velopack_bridge.download_update(release, source, progress, check=check)
    from vwa.app.optional_components import download
    from tools.update_apply import prepare_program_update, prepare_runtime_patch
    item = mirrored_asset(dict(release.get('update') or {}), immutable=True)
    def fetch(record, folder, report, cancel, selected_source):
        record = dict(record, url=asset_url(version, record['name']))
        if downloader is not None:
            return downloader(record, folder, report, cancel, source=selected_source)
        return download(
            record, folder, report, cancel,
            workers=workers,
            source=selected_source,
        )
    if item.get('kind') == 'runtime_patch':
        plan = prepare_runtime_patch(version, item, root, progress, check, source, fetch)
    else:
        plan = prepare_program_update(version, item, root, progress, check, source, fetch)
    notes = str(release.get('notes') or '')[:200000]
    try:
        _write_cache_json(root, 'last-notice.json', {'version': version, 'notes': notes})
    except OSError:
        pass
    total = item.get('download_bytes', item.get('bytes', 1))
    progress(total, total, '下载完成，已校验全部更新文件')
    return plan


def _installed_version(root):
    data = installation_version_data(Path(root))
    if not isinstance(data, dict):
        raise ValueError('当前程序版本信息无效。')
    version = data.get('version')
    version_key(version)
    return version


def _write_cache_json(root, name, data):
    atomic_json(effective_data_root(root) / 'cache/updates' / name, data)


def cleanup_stale_updates(root=None):
    """Best-effort cleanup of unreferenced update stages and download archives."""
    try:
        from tools.update_apply import cleanup_stale_stages
        return cleanup_stale_stages(effective_data_root(ROOT if root is None else root).resolve())
    except (OSError, ValueError, ImportError):
        return 0


def discard_pending_plan(root, plan):
    """Drop a matching pending receipt and reclaim cache files that no active receipt references."""
    try:
        root = Path(root).resolve()
        target = Path(plan).resolve()
    except (OSError, TypeError, ValueError):
        return 0
    if target.name == 'velopack-pending.json':
        if target.parent.name == 'updates' and target.parent.parent.name == 'cache':
            root = target.parent.parent.parent
        try:
            from vwa.app import velopack_bridge
            velopack_bridge.clear_pending_velopack_update(root)
        except (OSError, ValueError, ImportError):
            pass
    else:
        if (target.name == 'plan.json' and target.parent.name.startswith(
                ('stage-', 'runtime-stage-', 'patch-stage-'))
                and target.parent.parent.name == 'updates'
                and target.parent.parent.parent.name == 'cache'):
            root = target.parents[3]
        path = effective_data_root(root) / 'cache/updates/pending.json'
        try:
            receipt = json.loads(path.read_text(encoding='utf-8-sig'))
            matches = (isinstance(receipt, dict) and isinstance(receipt.get('plan'), str)
                       and Path(receipt['plan']).resolve() == target)
        except (OSError, ValueError, KeyError, TypeError):
            matches = False
        if matches:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
    return cleanup_stale_updates(root)


def _discard_matching_pending(root, plan, version):
    path = effective_data_root(root) / 'cache/updates/pending.json'
    try:
        receipt = json.loads(path.read_text(encoding='utf-8'))
        matches = (isinstance(receipt, dict) and receipt.get('version') == version
                   and isinstance(receipt.get('plan'), str)
                   and Path(receipt['plan']).resolve() == Path(plan).resolve())
    except (OSError, ValueError, KeyError, TypeError):
        matches = False
    if matches:
        path.unlink(missing_ok=True)


def _reject_pending(root, plan, receipt, installed, reason, message, *, superseded=False):
    target = receipt.get('version') if isinstance(receipt, dict) else None
    # Remove only the receipt that points at this rejected plan. Staged files,
    # archives and a concurrently replaced pending receipt are left untouched.
    _discard_matching_pending(root, plan, target)
    diagnostic = {'state': 'superseded' if superseded else 'rejected', 'error_code': reason,
                  'reason': reason, 'plan': str(plan),
                  'version': target, 'installed_version': installed, 'message': message}
    try:
        _write_cache_json(root, 'pending-rejected.json', diagnostic)
        if not superseded:
            _write_cache_json(root, 'last-result.json', {
                'state': 'failed', 'error_code': reason, 'reason': reason, 'rolled_back': False,
                'version': target, 'installed_version': installed, 'error': message})
    except OSError:
        pass


def pending_update(root=None):
    explicit_root = root
    root = Path(ROOT if root is None else root).resolve()
    if root == effective_data_root(ROOT).resolve():
        root = Path(ROOT).resolve()
    from vwa.app import velopack_bridge
    from vwa import resolve_layout_roots
    try:
        installed_ver = str(installation_version_data(root).get('version') or '')
    except (OSError, ValueError):
        installed_ver = str(current_version() or '') if explicit_root is None else ''
    data_dir = effective_data_root(root)
    vpk_pending = velopack_bridge.pending_velopack_update(
        data_dir, installed_version=installed_ver,
    )
    if vpk_pending is None and explicit_root is not None:
        layout_data = resolve_layout_roots(root).data_root
        if layout_data != data_dir:
            vpk_pending = velopack_bridge.pending_velopack_update(
                layout_data, installed_version=installed_ver,
            )
    if vpk_pending is not None:
        return vpk_pending
    try:
        receipt = json.loads((effective_data_root(root) / 'cache/updates/pending.json').read_text(encoding='utf-8'))
        if (not isinstance(receipt, dict) or not isinstance(receipt.get('plan'), str)
                or not isinstance(receipt.get('version'), str)):
            return None
        version_key(receipt['version'])
        plan = Path(receipt['plan']).resolve()
        if not plan.is_relative_to(effective_data_root(root) / 'cache/updates') or plan.name != 'plan.json' or not plan.is_file():
            return None
        data = json.loads(plan.read_text(encoding='utf-8-sig'))
        if (not isinstance(data, dict) or not isinstance(data.get('root'), str)
                or not Path(data['root']).is_absolute() or Path(data['root']).resolve() != root):
            _reject_pending(root, plan, receipt, None, 'invalid_plan',
                            '更新计划格式或助手目录无效，已忽略该 pending 回执；暂存文件已保留。')
            return None
        from tools.update_apply import desktop_identity
        local_identity = desktop_identity(installation_version_data(root))
        if desktop_identity(data) != local_identity or (local_identity and (
                data.get('kind') == 'runtime_upgrade' or receipt.get('plan_sha256') != file_hash(plan))):
            _reject_pending(root, plan, receipt, None, 'desktop_identity_mismatch',
                            '待安装计划与当前界面或 Qt 版本不匹配；暂存文件已保留。')
            return None
        if not isinstance(data.get('version'), str):
            _reject_pending(root, plan, receipt, None, 'missing_plan_version',
                            '更新计划缺少目标版本，已忽略该 pending 回执；暂存文件已保留，请重新检查更新。')
            return None
        try:
            version_key(data['version'])
        except ValueError:
            _reject_pending(root, plan, receipt, None, 'invalid_plan_version',
                            '更新计划的目标版本无效，已忽略该 pending 回执；暂存文件已保留。')
            return None
        if data['version'] != receipt['version']:
            _reject_pending(root, plan, receipt, None, 'version_mismatch',
                            '更新回执与更新计划的目标版本不一致，已忽略该 pending 回执；暂存文件已保留。')
            return None
        try:
            installed = _installed_version(root)
        except (OSError, KeyError, TypeError, ValueError):
            _reject_pending(root, plan, receipt, None, 'invalid_installed_version',
                            '无法确认当前安装版本，已忽略该 pending 回执；暂存文件已保留，请重新检查更新。')
            return None
        if not is_newer(receipt['version'], installed):
            _reject_pending(
                root, plan, receipt, installed, 'target_not_newer',
                f'更新目标 {receipt["version"]} 不高于当前安装版本 {installed}，'
                '该旧计划已失效，已忽略 pending。', superseded=True)
            return None
        return receipt
    except (OSError, ValueError, KeyError, TypeError):
        return None


def restart_to_apply(plan):
    plan = Path(plan).resolve()
    if plan.name == 'velopack-pending.json':
        from vwa.app import velopack_bridge
        velopack_bridge.apply_update(plan)
        return
    if not plan.is_relative_to(effective_data_root(ROOT) / 'cache/updates'):
        raise ValueError('更新计划路径无效。')
    receipt = pending_update(ROOT)
    if not receipt or Path(receipt['plan']).resolve() != plan:
        raise ValueError('待安装计划已变化，请重新检查更新。')
    pythonw = Path(load_config()['python']).with_name('pythonw.exe')
    command = [str(pythonw), '-B', str(plan.parent / 'apply_helper.py'), '--plan', str(plan),
               '--parent', str(os.getpid()), '--launcher-parent', environment_value('VWA_LAUNCHER_PID', '0')]
    compat_pid = environment_value('VWA_COMPAT_LAUNCHER_PID', '0')
    if str(compat_pid or '').isdigit() and int(compat_pid) > 0:
        command.extend(['--compat-launcher-parent', str(int(compat_pid))])
    subprocess.Popen(command, cwd=ROOT, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                     env=dict(os.environ, PYTHONUTF8='1', PYTHONNOUSERSITE='1'))
