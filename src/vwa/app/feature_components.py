"""Pinned, resumable installation for optional runtime model features."""
import hashlib
import json
import re
import shutil
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from vwa.app.common import ROOT, atomic_json, dependency_manifest, native_path
from vwa.app.vwa_paths import effective_components_root, effective_data_root

_SHA256 = re.compile(r'[a-f0-9]{64}')
_REVISION = re.compile(r'[a-f0-9]{40}')
_FEATURE = re.compile(r'[a-z0-9_-]+')


def _state_path(root, feature):
    return Path(root) / 'cache/feature-state' / (feature + '.json')


def _state_parent(root):
    folder = Path(root) / 'cache/feature-state'
    for candidate in (Path(root) / 'cache', folder):
        if candidate.exists() and _is_link(candidate):
            raise ValueError('组件状态目录不能经过链接或重解析点。')
    return folder


def _load_state(root, feature, spec):
    try:
        _state_parent(root)
    except ValueError:
        return {}
    path = _state_path(root, feature)
    if _is_link(path) or not path.is_file():
        return {}
    try:
        state = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        return {}
    if (not isinstance(state, dict) or state.get('schema') != 1
            or state.get('revision') != spec.get('revision')
            or not isinstance(state.get('failed_files'), list)):
        return {}
    return state


def _save_state(root, feature, spec, failed_files):
    failed_files = sorted({str(value) for value in failed_files if isinstance(value, str)})
    state = {'schema': 1, 'revision': spec.get('revision'), 'failed_files': failed_files}
    folder = _state_parent(root)
    folder.mkdir(parents=True, exist_ok=True)
    from vwa.app.vwa_io import checked_tree
    checked_tree(folder, Path(root).resolve())
    atomic_json(_state_path(root, feature), state)


def specification(feature, root=None):
    if not isinstance(feature, str) or not _FEATURE.fullmatch(feature):
        raise ValueError('未知的组件标识。')
    root = Path(ROOT if root is None else root)
    data = json.loads((root / 'components/runtime-features.json').read_text(encoding='utf-8'))
    try:
        return data['features'][feature]
    except (KeyError, TypeError) as exc:
        raise ValueError('组件清单中没有此功能。') from exc


def _is_link(path):
    from vwa.app.vwa_paths import is_link_reparse

    try:
        return is_link_reparse(path.lstat(), path)
    except OSError:
        return False


def _safe_target(root, item):
    relative = PurePosixPath(str(item.get('file', '')))
    if (not relative.parts or relative.is_absolute() or '\\' in str(relative)
            or any(part in ('', '.', '..') or ':' in part or '\x00' in part
                   for part in relative.parts)):
        raise ValueError('组件安装路径无效。')
    target = Path(root).joinpath(*relative.parts)
    resolved = target.resolve(strict=False)
    if not resolved.is_relative_to(Path(root).resolve()):
        raise ValueError('依赖安装路径超出助手目录。')
    current = Path(root)
    for part in relative.parts:
        current = current / part
        if current.exists() and _is_link(current):
            raise ValueError('依赖安装目标不能经过链接或重解析点。')
    return target


def _roots(root=None):
    if root is not None:
        resolved = Path(root).resolve()
        return resolved, resolved, resolved
    return (
        Path(ROOT).resolve(),
        Path(effective_data_root(ROOT)).resolve(),
        Path(effective_components_root(ROOT)).resolve(),
    )


def _validated(feature, root=None):
    manifest_root, _data_root, comp_root = _roots(root)
    spec = specification(feature, manifest_root)
    if not isinstance(spec, dict) or not isinstance(spec.get('files'), list) or not spec['files']:
        raise ValueError('组件清单中的文件列表无效。')
    revision = spec.get('revision')
    if not isinstance(revision, str) or not _REVISION.fullmatch(revision):
        raise ValueError('组件清单缺少固定的版本 SHA。')
    catalog = {entry.get('file'): entry for entry in dependency_manifest().get('entries', [])
               if isinstance(entry, dict)}
    seen = set()
    items = []
    total = 0
    for raw in spec['files']:
        if not isinstance(raw, dict):
            raise ValueError('组件清单中的文件记录无效。')
        item = dict(raw)
        relative = str(item.get('file', ''))
        target = _safe_target(comp_root, item)
        bundled_target = _safe_target(manifest_root, item) if comp_root != manifest_root else None
        name = Path(relative).name
        size = item.get('bytes')
        digest = item.get('sha256')
        url = item.get('url')
        if relative in seen or not name or name in ('.', '..'):
            raise ValueError('组件清单包含重复或无效的文件名。')
        if not isinstance(size, int) or isinstance(size, bool) or size < 1:
            raise ValueError('组件清单中的文件大小无效。')
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            raise ValueError('组件清单中的 SHA-256 无效。')
        if not isinstance(url, str):
            raise ValueError('组件下载地址无效。')
        try:
            parsed = urlsplit(url)
            port = parsed.port
        except ValueError as exc:
            raise ValueError('组件下载地址无效。') from exc
        if (parsed.scheme != 'https' or parsed.hostname != 'huggingface.co'
                or parsed.username or parsed.password or port not in (None, 443)
                or parsed.fragment or parsed.query):
            raise ValueError('组件下载地址必须是固定的公开 HTTPS 文件。')
        if '/resolve/' + revision + '/' not in parsed.path or parsed.path.rsplit('/', 1)[-1] != name:
            raise ValueError('组件下载地址没有固定到清单版本。')
        pinned = catalog.get(relative, {})
        if (item.get('bytes'), item.get('sha256')) != (pinned.get('bytes'), pinned.get('sha256')):
            raise ValueError('组件清单与原始模型校验信息不一致，已停止安装。')
        item['file'] = relative
        item['name'] = name
        item['target'] = target
        item['bundled_target'] = bundled_target
        items.append(item)
        seen.add(relative)
        total += size
    if spec.get('bytes') != total:
        raise ValueError('组件总大小与文件清单不一致。')
    runtime_items = []
    runtime_total = 0
    for raw in (spec.get('runtime_files') or ()):
        if not isinstance(raw, dict):
            raise ValueError('组件清单中的运行库记录无效。')
        item = dict(raw)
        relative = str(item.get('file', ''))
        target = _safe_target(comp_root, item)
        bundled_target = _safe_target(manifest_root, item) if comp_root != manifest_root else None
        name = Path(relative).name
        size = item.get('bytes')
        digest = item.get('sha256')
        if relative in seen or not name or name in ('.', '..'):
            raise ValueError('组件清单包含重复或无效的运行库文件名。')
        if not isinstance(size, int) or isinstance(size, bool) or size < 1:
            raise ValueError('组件清单中的运行库文件大小无效。')
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            raise ValueError('组件清单中的运行库 SHA-256 无效。')
        pinned = catalog.get(relative, {})
        if (item.get('bytes'), item.get('sha256')) != (pinned.get('bytes'), pinned.get('sha256')):
            raise ValueError('组件清单与原始运行库校验信息不一致，已停止安装。')
        item['file'] = relative
        item['name'] = name
        item['target'] = target
        item['bundled_target'] = bundled_target
        item['kind'] = 'runtime'
        runtime_items.append(item)
        seen.add(relative)
        runtime_total += size
    if runtime_items and spec.get('runtime_bytes') not in (None, runtime_total):
        raise ValueError('组件运行库总大小与文件清单不一致。')
    # Inference opens a single directory per group. Mixing valid files from
    # two incomplete directories would produce an unusable "ready" result.
    for group in (items, runtime_items):
        if comp_root == manifest_root or not group:
            continue
        for key in ('target', 'bundled_target'):
            if all(_matches_size(item[key], item['bytes']) for item in group):
                for item in group:
                    item['probe_target'] = item[key]
                break
    return spec, items, runtime_items


def _matches_size(path, size):
    try:
        return path.is_file() and not _is_link(path) and path.stat().st_size == size
    except OSError:
        return False


def _runtime_inventory_sha(runtime_items):
    payload = [
        {'file': item['file'], 'bytes': item['bytes'], 'sha256': item['sha256']}
        for item in sorted(runtime_items, key=lambda row: row['file'])
    ]
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(',', ':')).encode('utf-8')
    ).hexdigest()


def _runtime_archive_asset(feature, manifest_root, runtime_items):
    if not runtime_items:
        return None
    try:
        data = json.loads((manifest_root / 'components/runtime-features.json').read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        return None
    packs = data.get('core_repair_packs') if isinstance(data, dict) else None
    pack_key = 'qwen_runtime' if feature == 'chinese' else f'{feature}_runtime'
    row = packs.get(pack_key) if isinstance(packs, dict) else None
    if not isinstance(row, dict):
        spec = (data.get('features') or {}).get(feature) if isinstance(data, dict) else None
        row = spec.get('runtime_archive') if isinstance(spec, dict) else None
    if not isinstance(row, dict):
        return None
    asset = row.get('asset') if isinstance(row.get('asset'), dict) else row
    if not isinstance(asset, dict):
        return None
    if row.get('inventory_sha256') and row.get('inventory_sha256') != _runtime_inventory_sha(runtime_items):
        return None
    if not asset.get('url') or not _SHA256.fullmatch(str(asset.get('sha256', ''))):
        return None
    return dict(asset)


def _read_segment_bytes(folder, item):
    stage = folder / (item['name'] + '.segments')
    if not stage.is_dir() or _is_link(stage):
        return 0
    data = stage / 'data.part'
    receipt = stage / 'segments.json'
    if not data.is_file() or _is_link(data) or not receipt.is_file() or _is_link(receipt):
        return 0
    try:
        saved = json.loads(receipt.read_text(encoding='utf-8'))
        lengths = saved.get('lengths')
        if (saved.get('bytes') != item['bytes'] or saved.get('sha256') != item['sha256']
                or not isinstance(lengths, list)
                or any(not isinstance(value, int) or value < 0 for value in lengths)):
            return 0
        return min(item['bytes'], sum(lengths))
    except (OSError, ValueError, TypeError):
        return 0


def resumable_cache_bytes(folder, item):
    """Count only resumable bytes owned by this feature's download cache."""
    if _is_link(folder):
        return 0
    completed = folder / item['name']
    if completed.is_file() and not _is_link(completed) and completed.stat().st_size == item['bytes']:
        return item['bytes']
    partial = folder / (item['name'] + '.partial')
    if partial.is_file() and not _is_link(partial):
        return min(item['bytes'], max(0, partial.stat().st_size))
    return _read_segment_bytes(folder, item)


def _hash_file(path, check=None, progress=None, base=0, total=None):
    digest = hashlib.sha256()
    read = 0
    last_report = 0
    with open(native_path(path), 'rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            if check and check():
                raise InterruptedError('已取消操作。已下载并校验的 Qwen3-ASR 模型文件可继续使用。')
            digest.update(block)
            read += len(block)
            if progress and (read - last_report >= 8 * 1024**2):
                progress(base + read, total)
                last_report = read
    if progress:
        progress(base + read, total)
    return digest.hexdigest()


def _raise_if_cancelled(check):
    if check and check():
        raise InterruptedError('已取消下载；已下载部分会保留，可稍后继续。')


def status(feature, verify=False, check=None, root=None):
    """Return a fast size-based state; verify=True performs a cancellable SHA pass."""
    manifest_root, data_root, comp_root = _roots(root)
    try:
        spec, items, runtime_items = _validated(feature, root)
    except InterruptedError:
        raise
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {'feature': feature, 'ready': False, 'verified': False, 'state': 'error',
                'error': str(exc), 'bytes': 0, 'files': 0, 'missing': [], 'missing_files': [],
                'invalid_files': [], 'complete_files': 0, 'installed_files': 0,
                'present_files': 0, 'installed': False,
                'complete_bytes': 0, 'partial_bytes': 0, 'resumable_bytes': 0,
                'downloaded_bytes': 0, 'runtime_missing': [], 'runtime_ready': False}
    folder = data_root / 'cache/feature-downloads' / feature
    state = _load_state(data_root, feature, spec)
    failed = set(state.get('failed_files', ()))
    all_items = [*items, *runtime_items]
    total_bytes = spec['bytes'] + sum(item['bytes'] for item in runtime_items)
    missing, invalid, runtime_missing = [], [], []
    complete = 0
    present = 0
    complete_bytes = 0
    cache_bytes = 0
    for item in all_items:
        _raise_if_cancelled(check)
        target = item['target']
        probe_target = item.get('probe_target', target)
        valid = _matches_size(probe_target, item['bytes'])
        if valid and verify:
            valid = _hash_file(probe_target, check) == item['sha256']
        if valid:
            present += 1
        if valid and item['file'] in failed and not verify:
            valid = False
        if valid:
            complete += 1
            complete_bytes += item['bytes']
        else:
            missing.append(item['file'])
            if item.get('kind') == 'runtime':
                runtime_missing.append(item['file'])
            if target.exists() or item['file'] in failed:
                invalid.append(item['file'])
            if item.get('kind') != 'runtime':
                try:
                    cache_bytes += resumable_cache_bytes(folder, item)
                except OSError:
                    pass
    downloaded = min(total_bytes, complete_bytes + cache_bytes)
    ready = complete == len(all_items)
    if ready:
        state = 'ready'
    elif invalid:
        state = 'damaged'
    elif complete or cache_bytes:
        state = 'partial'
    else:
        state = 'missing'
    installed = present == len(all_items)
    return {'feature': feature, 'name': spec.get('name', feature), 'revision': spec.get('revision'),
            'ready': ready, 'installed': installed, 'verified': bool(verify and ready), 'state': state,
            'present_files': present,
            'bytes': total_bytes, 'files': len(all_items), 'missing': missing,
            'missing_files': missing, 'invalid_files': invalid, 'complete_files': complete,
            'installed_files': complete, 'complete_bytes': complete_bytes,
            'partial_bytes': cache_bytes, 'resumable_bytes': cache_bytes,
            'downloaded_bytes': downloaded,
            'runtime_missing': runtime_missing, 'runtime_ready': not runtime_missing,
            'progress': round(downloaded * 100 / max(total_bytes, 1))}


def verify(feature, progress=None, check=None, root=None):
    state = status(feature, verify=True, check=check, root=root)
    if progress:
        progress(state['downloaded_bytes'], state['bytes'], 'Qwen3-ASR 模型校验通过' if state['ready']
                 else 'Qwen3-ASR 模型校验未完成')
    if not state['ready']:
        raise ValueError('Qwen3-ASR 模型缺失或文件校验失败，请点击“校验 / 修复”恢复。')
    try:
        manifest_root, data_root, _comp_root = _roots(root)
        spec = specification(feature, manifest_root)
        if _load_state(data_root, feature, spec).get('failed_files'):
            _save_state(data_root, feature, spec, ())
    except (OSError, ValueError, TypeError):
        pass
    return state


def uninstall(feature, root=None):
    """Remove only the listed model files, using the same lock as installation."""
    from vwa.app.process_control import job_lock
    from vwa.app.vwa_io import checked_tree

    _manifest_root, data_root, comp_root = _roots(root)
    spec, items, runtime_items = _validated(feature, root)
    folder = data_root / 'cache/feature-downloads' / feature
    checked_tree(folder, data_root)
    folder.mkdir(parents=True, exist_ok=True)
    with job_lock(folder):
        for item in (*items, *runtime_items):
            target = _safe_target(comp_root, item)
            target.unlink(missing_ok=True)
        if _load_state(data_root, feature, spec):
            _save_state(data_root, feature, spec, ())


def install(feature, progress, check=None, source='auto'):
    """Install into component targets through the original pinned downloader.

    Each target is activated only after the returned cache file has the exact
    pinned size and SHA-256. A later failure leaves earlier valid targets and
    the remaining resumable cache in place; success is reported only after the
    complete feature passes a fresh size check.
    """
    from vwa.app.optional_components import download
    from vwa.preparation.download_sources import normalize_component_source, pinned_component_item
    from vwa.app.process_control import job_lock
    from vwa.app.vwa_io import checked_tree

    manifest_root, data_root, comp_root = _roots(None)
    spec, items, runtime_items = _validated(feature, None)
    # Reject an unsupported source before creating the cache directory.
    source = normalize_component_source(source)
    folder = data_root / 'cache/feature-downloads' / feature
    folder.mkdir(parents=True, exist_ok=True)
    checked_tree(folder, data_root)
    all_items = [*items, *runtime_items]
    total = spec['bytes'] + sum(item['bytes'] for item in runtime_items)
    with job_lock(folder):
        _raise_if_cancelled(check)
        progress(0, total, '正在校验 Qwen3-ASR 模型')
        state = _load_state(data_root, feature, spec)
        failed = set(state.get('failed_files', ()))
        required = []
        required_runtime = []
        done = 0
        for index, item in enumerate(all_items, 1):
            _raise_if_cancelled(check)
            target = item['target']
            probe_target = item.get('probe_target', target)
            valid = _matches_size(probe_target, item['bytes'])
            if valid:
                progress(done, total, f'正在检查 Qwen3-ASR 模型 · {index}/{len(all_items)}')
                valid = _hash_file(
                    probe_target, check,
                    lambda current, size, base=done, index=index: progress(
                        min(total, current), total, f'正在检查 Qwen3-ASR 模型 · {index}/{len(all_items)}'),
                ) == item['sha256']
                _raise_if_cancelled(check)
            if valid:
                failed.discard(item['file'])
                done += item['bytes']
                progress(done, total, f'已校验 Qwen3-ASR 模型 · {index}/{len(all_items)}')
            else:
                if target.exists():
                    failed.add(item['file'])
                if item.get('kind') == 'runtime':
                    required_runtime.append(item)
                else:
                    required.append(item)
        _save_state(data_root, feature, spec, failed)
        comp_root.mkdir(parents=True, exist_ok=True)
        runtime_asset = _runtime_archive_asset(feature, manifest_root, runtime_items) if required_runtime else None
        if required_runtime and runtime_asset is None:
            raise ValueError('缺少 Qwen3-ASR 本地运行库（qwen3asr_dml/bin），当前清单未配置运行库下载包；请使用 VWA-Setup 安装 Full 版或修复运行库。')
        needed = sum(item['bytes'] - resumable_cache_bytes(folder, item) for item in required) + 64 * 1024**2
        if required_runtime:
            needed += sum(item['bytes'] for item in required_runtime) + int(runtime_asset.get('bytes') or 0)
        if (required or required_runtime) and shutil.disk_usage(comp_root).free < needed:
            raise OSError('安装 Qwen3-ASR 模型的可用空间不足。清理缓存后可继续现有下载。')

        for item in required:
            _raise_if_cancelled(check)
            start = done

            def update(current, size, message):
                try:
                    current = max(0, min(int(current), item['bytes']))
                except (TypeError, ValueError):
                    current = 0
                progress(min(total, start + current), total, message)

            item_for_download = pinned_component_item(
                {key: item[key] for key in ('name', 'bytes', 'sha256', 'url', 'mirrors', 'mirror_bases') if key in item},
                root=manifest_root,
            )
            downloaded = download(item_for_download, folder, update, check, source=source)
            # Cancellation is checked at the activation boundary. A stopped
            # download remains in cache and is reused on the next attempt.
            _raise_if_cancelled(check)
            try:
                downloaded = Path(downloaded)
                resolved = downloaded.resolve(strict=True)
            except OSError as exc:
                raise ValueError('下载器未返回可读取的 Qwen3-ASR 模型文件。') from exc
            if (not resolved.is_relative_to(folder.resolve()) or resolved.is_symlink()
                    or not resolved.is_file() or resolved.stat().st_size != item['bytes']
                    or _hash_file(
                        resolved, check,
                        lambda current, size: progress(min(total, start + current), total,
                                                       '正在确认 Qwen3-ASR 模型文件')) != item['sha256']):
                if resolved.is_relative_to(folder.resolve()) and resolved.is_file() and not resolved.is_symlink():
                    resolved.unlink(missing_ok=True)
                raise ValueError('下载的 Qwen3-ASR 模型文件 SHA-256 校验失败。')
            _raise_if_cancelled(check)
            target = item['target']
            target.parent.mkdir(parents=True, exist_ok=True)
            checked_tree(target.parent, comp_root)
            if target.exists() and _is_link(target):
                raise ValueError('依赖安装目标不能是链接。')
            try:
                resolved.replace(target)
            except OSError:
                tmp_target = target.with_name(target.name + '.staging')
                shutil.copy2(resolved, tmp_target)
                tmp_target.replace(target)
                resolved.unlink(missing_ok=True)
            failed.discard(item['file'])
            _save_state(data_root, feature, spec, failed)
            done += item['bytes']
            progress(done, total, 'Qwen3-ASR 模型校验通过')

        if required_runtime:
            _raise_if_cancelled(check)
            rt_start = done
            rt_span = sum(item['bytes'] for item in required_runtime)
            archive_cache = folder / 'runtime-archive' / runtime_asset['sha256']
            checked_tree(archive_cache, data_root)
            archive_cache.mkdir(parents=True, exist_ok=True)

            def update_rt(current, size, message):
                try:
                    ratio = max(0.0, min(1.0, int(current) / max(int(size or runtime_asset.get('bytes') or 1), 1)))
                except (TypeError, ValueError):
                    ratio = 0.0
                progress(min(total, rt_start + int(rt_span * ratio * 0.8)), total, message)

            archive_item = pinned_component_item(dict(runtime_asset), root=manifest_root)
            archive_path = Path(download(archive_item, archive_cache, update_rt, check, source=source))
            _raise_if_cancelled(check)
            staged_rt = []
            with zipfile.ZipFile(archive_path) as zf:
                names = set(zf.namelist())
                for index, item in enumerate(required_runtime, 1):
                    _raise_if_cancelled(check)
                    member_name = item['file'] if item['file'] in names else ('VWA/' + item['file'])
                    member = zf.getinfo(member_name)
                    if member.file_size != item['bytes']:
                        raise ValueError('下载的 Qwen3-ASR 运行库文件大小与清单不符。')
                    stage_file = archive_cache / f'verified-rt-{index}'
                    digest = hashlib.sha256()
                    with zf.open(member) as inp, open(native_path(stage_file), 'wb') as out:
                        for block in iter(lambda: inp.read(1024 * 1024), b''):
                            _raise_if_cancelled(check)
                            digest.update(block)
                            out.write(block)
                    if digest.hexdigest() != item['sha256']:
                        stage_file.unlink(missing_ok=True)
                        raise ValueError('下载的 Qwen3-ASR 运行库文件 SHA-256 校验失败。')
                    staged_rt.append((item, stage_file))
            for item, stage_file in staged_rt:
                target = item['target']
                target.parent.mkdir(parents=True, exist_ok=True)
                checked_tree(target.parent, comp_root)
                if target.exists() and _is_link(target):
                    raise ValueError('依赖安装目标不能是链接。')
                try:
                    stage_file.replace(target)
                except OSError:
                    tmp_target = target.with_name(target.name + '.staging')
                    shutil.copy2(stage_file, tmp_target)
                    tmp_target.replace(target)
                    stage_file.unlink(missing_ok=True)
                failed.discard(item['file'])
                done += item['bytes']
            _save_state(data_root, feature, spec, failed)
            progress(min(total, done), total, 'Qwen3-ASR 运行库校验通过')

        # Once every target is verified and atomically activated, a late stop
        # request cannot turn a complete installation into a partial result.
        final = status(feature, verify=False, root=None)
        if not final['ready']:
            raise OSError('Qwen3-ASR 模型安装尚未完成。可继续下载剩余文件。')
        _save_state(data_root, feature, spec, ())
        progress(total, total, 'Qwen3-ASR 模型已就绪，可离线使用')
    return {'ready': True, 'verified': True, 'feature': feature, 'files': len(all_items),
            'bytes': total, 'repaired': bool(required or required_runtime)}
