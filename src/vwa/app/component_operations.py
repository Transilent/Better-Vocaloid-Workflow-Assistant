"""Qt-free operations shared by the desktop and Qt Quick component pages.

This module projects the existing component services into one small UI
contract.  It owns status projection and dispatch only; installation,
transaction, receipt and SHA-256 verification algorithms remain in the
respective services.
"""
from __future__ import annotations

from pathlib import Path
import hashlib
import json
import zipfile
import os
import shutil
from stat import S_ISDIR, S_ISREG

from vwa import APP_ROOT as ROOT
from vwa.app.vwa_io import file_hash
from vwa.app.vwa_paths import (
    dependency_manifest, effective_components_root, effective_data_root,
    is_link_reparse, native_path, relative_file_stat, resolved_root,
)
from vwa.preparation import check_dependencies
from vwa.app import dependency_profiles
from vwa.preparation import dereverb_analysis
from vwa.delivery import jizura_studio, pv_optional_components
from vwa.preparation import download_sources
from vwa.analysis import expression_component
from vwa.app import feature_components
from vwa.app import gpu_backend
from vwa.app import optional_components
from vwa.preparation import ort_webgpu_runtime
from vwa.preparation import roformer_onnx_component
from vwa.preparation.preparation_languages import (
    KASHI_G2P_MODEL, QWEN_MODEL, ROMAJI_MODEL, TIFA_MODEL,
)


_CATEGORIES = {
    'separation': '人声分离', 'lyrics': '歌词与语言',
    'analysis': '扒谱与对齐', 'delivery': '交付与 PV', 'runtime': '基础引擎',
}
_COMPONENTS = {
    'builtin': ('separation', '内置快速分离（Karaoke 2）', '快速拆分主唱与和声'),
    'roformer': ('separation', '旧版人声分离（BS-RoFormer PyTorch）', '体积较大（5.8 GB），已建议改用「高质三轨人声分离」'),
    'chinese': ('lyrics', '中/英/粤自动听词（Qwen3-ASR）', '自动识别中文、英文与粤语歌词'),
    'expression': ('analysis', '唱腔与参数提取（WORLD）', '提取原唱响度、张力、气声与实声比例'),
    'roformer_onnx': ('separation', '和声深度精修（BS-RoFormer ONNX）', '支持全品牌显卡加速，适合多层叠唱精修'),
    'duality_kara2': ('separation', '高质三轨人声分离（Mel-Band RoFormer）', '推荐：约 230 MB，一步分离主唱、和声与伴奏'),
    'dereverb_foxjoy': ('analysis', '扒谱前自动去混响（FoxJoy）', '约 64 MB：仅用于提升扒谱与音高纯度，不改动导出干声'),
    'jizura_pv': ('delivery', '动态文字 PV 工作台（JIZURA）', '约 3.2 MB：纯本地离线动态歌词 PV 创作工具'),
    'pv_jianying': ('delivery', '剪映草稿导出（pyJianYingDraft）', '约 12.6 MB：一键生成含音频、字幕与音符切片轨的剪映草稿（实验性）'),
    'pv_midivisualizer': ('delivery', '3D 钢琴瀑布流（MIDIVisualizer）', '约 7.2 MB：开源 3D 钢琴粒子瀑布流透明 PNG 序列渲染器（MIT）'),
    'uvr_inst': ('separation', '人声伴奏基础分离（UVR Inst HQ 3）', '把完整原曲拆为人声和伴奏'),
    'romaji_asr': ('lyrics', '日语自动听词（RomajiASR）', '按节拍识别日语歌词'),
    'kashi_g2p': ('lyrics', '日语汉字读音（kashi-g2p）', '自动判断日语歌词中汉字的假名读音'),
    'tifa': ('analysis', '歌词时间轴对齐（TiFA）', '把歌词精准对齐到实际演唱时刻'),
    'game': ('analysis', '人声自动扒谱（GAME）', '从干声中识别音符与节奏'),
    'rmvpe': ('analysis', '音高曲线提取（RMVPE）', '从干声中提取连续音高线'),
    'ffmpeg': ('runtime', '音视频编解码工具（FFmpeg）', '读写音频与无损合成导出视频'),
    'export_engine': ('runtime', '工程格式互转引擎（LibreSVIP）', '支持多种虚拟歌手工程格式互转'),
}
_CORE_FILES = {
    'builtin': ('models/UVR_MDXNET_KARA_2.onnx', 'models/mdx-model-data.json'),
    'uvr_inst': ('dependencies/models/UVR-MDX-NET-Inst_HQ_3.onnx',
                 'dependencies/models/mdx-model-data.json'),
    'romaji_asr': ('dependencies/vocal2midi/' + ROMAJI_MODEL + '/',),
    'kashi_g2p': ('dependencies/vocal2midi2/' + KASHI_G2P_MODEL + '/',),
    'tifa': ('dependencies/vocal2midi2/' + TIFA_MODEL + '/',),
    'game': ('dependencies/vocal2midi/experiments/GAME-1.0.3-medium-onnx/',),
    'rmvpe': ('dependencies/vocal2midi/experiments/RMVPE/',),
    'ffmpeg': ('dependencies/ffmpeg/',),
    'export_engine': ('dependencies/export/',),
}
_QWEN_DIR = 'dependencies/vocal2midi/' + QWEN_MODEL + '/'
COMPONENT_IDS = tuple(_COMPONENTS)
CORE_COMPONENT_IDS = frozenset((*_CORE_FILES, 'expression'))
ROW_KEYS = (
    'id', 'title', 'summary', 'status', 'status_text', 'detail',
    'download_bytes', 'installed_bytes', 'required_bytes',
    'can_install', 'can_verify', 'can_use', 'model', 'health', 'download_sources',
    'category', 'category_label', 'managed_kind', 'install_path', 'can_open', 'can_remove',
    'disk_bytes', 'search_files',
)
STATUSES = ('ready', 'missing', 'partial', 'damaged', 'error')
_STATUS_TEXT = {
    'ready': '已就绪',
    'missing': '未安装',
    'partial': '部分就绪',
    'damaged': '需要修复',
    'error': '检查失败',
}
_FEATURE_STATUS = {'ready', 'missing', 'partial', 'damaged', 'error'}


def _runtime(value):
    if value not in ('cpu', 'cuda'):
        raise ValueError('请选择 CPU 或 NVIDIA CUDA 运行库。')
    return value


def _nonnegative_int(value):
    if type(value) is int and value >= 0:
        return value
    return 0


def _message(exc, limit=500):
    text = ' '.join(str(exc).splitlines()).strip() or exc.__class__.__name__
    return text[:limit]


def _progress(callback):
    return callback if callable(callback) else (lambda done, total, text: None)


def _row(component_id, status, *, detail, download=0, installed=0,
         required=0, can_install=False, can_verify=False, can_use=False,
         model=None, status_text=None, health=None, download_items=()):
    if status not in STATUSES:
        raise ValueError('无效的组件状态。')
    category, title, summary = _COMPONENTS[component_id]
    return {
        'id': component_id,
        'title': title,
        'summary': summary,
        'status': status,
        'status_text': status_text or _STATUS_TEXT[status],
        'detail': detail,
        'download_bytes': _nonnegative_int(download),
        'installed_bytes': _nonnegative_int(installed),
        'required_bytes': _nonnegative_int(required),
        'can_install': bool(can_install),
        'can_verify': bool(can_verify),
        'can_use': bool(can_use),
        'model': model,
        'health': health or {},
        'download_sources': download_sources.component_source_options(download_items) if can_install else (),
        'category': category,
        'category_label': _CATEGORIES[category],
        'managed_kind': 'builtin_core' if component_id in CORE_COMPONENT_IDS else 'optional',
        'install_path': '',
        'can_open': False,
        'can_remove': False,
        'disk_bytes': 0,
        'search_files': ' '.join(str(item.get('name') or '') for item in download_items),
    }


def _error_row(component_id, exc, model=None):
    return _row(
        component_id, 'error',
        detail='状态读取失败：' + _message(exc),
        model=model,
    )


def _path_has_entries(path):
    try:
        path = Path(path)
        return path.is_dir() and next(path.iterdir(), None) is not None
    except OSError:
        return False


def _install_volume(root):
    """Read the volume used by the installer's disk preflight, without creating it."""
    root = Path(root).absolute()
    for path in (root, *root.parents):
        try:
            if not S_ISDIR(path.stat().st_mode):
                break
        except FileNotFoundError:
            continue
        except OSError:
            break
        try:
            return {'path': str(root), 'free_bytes': shutil.disk_usage(path).free}
        except OSError:
            break
    return {'path': str(root), 'free_bytes': None}


def _tree_presence(root, *, damaged_names=('current',), partial_names=('downloads', 'staging', 'previous')):
    root = Path(root)
    if any((root / name).exists() for name in damaged_names):
        return 'damaged'
    if any(_path_has_entries(root / name) for name in partial_names):
        return 'partial'
    return 'missing'


_SEPARATION_TOOL_PATHS = ('python', 'ffmpeg', 'mdx_model', 'mdx_metadata', 'chorus_model', 'chorus_metadata')
_SEPARATION_PAYLOAD = frozenset((
    'dependencies/models/UVR-MDX-NET-Inst_HQ_3.onnx', 'dependencies/models/mdx-model-data.json',
    'models/UVR_MDXNET_KARA_2.onnx', 'models/mdx-model-data.json',
    *('dependencies/vocal2midi/python/Lib/site-packages/' + name for name in (
        'numpy/__init__.py', 'scipy/__init__.py', 'soundfile.py', '_soundfile_data/libsndfile_x64.dll',
        'onnxruntime/capi/onnxruntime_pybind11_state.pyd',
    )),
))


def _builtin_row(check=None):
    model = 'dual'
    try:
        # Check the actual audio feature. The legacy UI and installer files
        # in the core manifest are not requirements of the separation engine.
        statuses = dependency_profiles.status(
            ['core', 'uvr_inst', 'builtin'],
            file_filter=_SEPARATION_PAYLOAD.__contains__,
            check=check,
        )
        groups = [statuses[k] for k in ('core', 'uvr_inst', 'builtin') if isinstance(statuses.get(k), dict)]
        if len(groups) == 1:
            profile = groups[0]
        else:
            missing_files = [item for g in groups for item in (g.get('missing') or ())]
            errors = [g.get('error') for g in groups if g.get('state') == 'error' or g.get('error')]
            damaged = any(g.get('state') == 'damaged' for g in groups)
            req_total = sum(_nonnegative_int(g.get('bytes')) for g in groups)
            inst_total = sum(_nonnegative_int(g.get('installed_bytes')) for g in groups)
            all_ready = bool(groups) and all(
                bool(g.get('ready', g.get('state') == 'ready' and not g.get('missing')))
                for g in groups
            )
            state_val = (
                'error' if errors else 'ready' if all_ready else 'damaged' if damaged
                else 'partial' if inst_total else 'missing'
            )
            profile = {
                'bytes': req_total,
                'installed_bytes': inst_total,
                'missing': missing_files,
                'state': state_val,
                'ready': all_ready,
                'error': errors[0] if errors else '',
            }
        report = check_dependencies.check(features={'core', 'uvr_inst', 'builtin'}, tool_paths=_SEPARATION_TOOL_PATHS)
    except InterruptedError:
        raise
    except Exception as exc:
        return _error_row('builtin', exc, model=model)

    required = _nonnegative_int(profile.get('bytes'))
    installed = _nonnegative_int(profile.get('installed_bytes'))
    profile_state = profile.get('state')
    profile_ready = bool(profile.get('ready', profile_state == 'ready' and not profile.get('missing')))
    check_passed = report.get('state') == 'passed'
    if check_passed and profile_ready:
        status = 'ready'
        detail = '内置分离的工具、模型和关键运行文件已通过文件检查。'
    elif profile_state == 'error':
        status = 'error'
        detail = profile.get('error') or '基础依赖清单无法读取。'
    elif profile_state == 'partial':
        status = 'partial'
        detail = f'基础依赖仅部分存在（{installed} / {required} 字节）；当前不能声明内置方案就绪。'
    elif profile_state == 'damaged' or installed:
        status = 'damaged'
        detail = '基础依赖文件存在，但工具或内置依赖检查未通过；内置方案暂不可用。'
    else:
        errors = report.get('errors') or ()
        first = errors[0] if errors else {}
        problem = first.get('file') or first.get('reason') if isinstance(first, dict) else str(first) if first else ''
        detail = '基础依赖缺失' + (f'：{problem}' if problem else '；内置方案暂不可用。')
        status = 'missing'
    return _row(
        'builtin', status, detail=detail,
        download=0, installed=installed, required=required,
        can_install=False, can_verify=False, can_use=status == 'ready',
        model=model,
    )


def _manifest_items(selectors, check=None):
    by_path, _, _ = dependency_profiles.manifest_index(dependency_manifest)
    seen = set()
    for key in selectors:
        for item in by_path.get(key, ()):
            if check is not None and check():
                raise InterruptedError('已取消组件检查。')
            if item['file'] not in seen:
                seen.add(item['file'])
                yield item


def _local_path(relative):
    path = Path(relative)
    comp_root = effective_components_root(ROOT)
    if path.is_absolute():
        if path.is_relative_to(comp_root):
            path = path.relative_to(comp_root)
        elif path.is_relative_to(ROOT):
            path = path.relative_to(ROOT)
        else:
            raise ValueError('组件路径超出安装目录。')
    if comp_root != ROOT:
        comp_path = relative_file_stat(resolved_root(comp_root), path, set())[0]
        if comp_path.exists():
            return comp_path
    return relative_file_stat(resolved_root(ROOT), path, set())[0]


def _path_fields(folder):
    return {'install_path': str(folder), 'can_open': folder.is_dir()}


def _core_report(component_id, check=None, progress=None):
    """Use the same pinned file list for fast size checks and explicit SHA-256 checks."""
    selectors = _CORE_FILES[component_id]
    items = list(_manifest_items(selectors, check))
    names = {item['file'] for item in items}
    if not items or any(key not in names for key in selectors if not key.endswith('/')):
        raise ValueError('组件清单中没有文件。')
    fast = progress is None
    # The development tree and partial installs often omit the whole component.
    # A single directory check avoids thousands of redundant path probes.
    folder = None
    if len(selectors) == 1 and selectors[0].endswith('/'):
        folder = _local_path(selectors[0])
    missing_folder = folder is not None and not folder.is_dir()
    installed = complete = checked = 0
    root, verified_dirs = resolved_root(ROOT), set()
    eff_comp = effective_components_root(ROOT)
    split_components = (eff_comp != ROOT)
    comp_root, comp_verified = (resolved_root(eff_comp), set()) if split_components else (None, None)
    if split_components and folder is not None:
        # A component must be usable from one directory. Never report a union
        # of two incomplete trees as ready or repair only half of that union.
        def complete_tree(base, verified):
            for item in items:
                _, info = relative_file_stat(base, item['file'], verified)
                if info is None or not S_ISREG(info.st_mode) or info.st_size != item['bytes']:
                    return False
            return True

        if complete_tree(comp_root, comp_verified) or not complete_tree(root, verified_dirs):
            root, verified_dirs = comp_root, comp_verified
        comp_root = None
        folder = root / selectors[0]
        missing_folder = not folder.is_dir()
    issues = []
    for index, item in enumerate(items, 1):
        if check is not None and check():
            raise InterruptedError('已取消组件检查。')
        name = item['file']
        try:
            path, info = None, None
            if not missing_folder:
                if comp_root is not None:
                    c_path, c_info = relative_file_stat(comp_root, name, comp_verified)
                    if c_info is not None:
                        path, info = c_path, c_info
                if info is None:
                    path, info = relative_file_stat(root, name, verified_dirs)
            size = info.st_size if info is not None and S_ISREG(info.st_mode) else None
            installed += size or 0
            if size is None:
                reason = '文件缺失'
            elif size != item['bytes']:
                reason = '文件大小不符'
            elif not fast:
                actual = file_hash(path, check=check)
                checked += 1
                reason = '' if actual.casefold() == item['sha256'].casefold() else 'SHA-256 不符'
            else:
                reason = ''
        except InterruptedError:
            raise
        except (OSError, ValueError):
            reason = '无法读取文件'
        if reason:
            issues.append({'path': name, 'reason': reason})
        else:
            complete += 1
        if not fast and (index == 1 or index == len(items) or index % 16 == 0):
            progress(index, len(items), '正在检查组件文件…')
    return {
        'items': items, 'errors': issues, 'complete': complete, 'installed': installed, 'folder': folder,
        'progress': {'files_expected': len(items), 'sha256_checked': checked},
    }


def _core_inventory_pin(items):
    return hashlib.sha256(''.join(
        f"{row['file']}|{row['bytes']}|{row['sha256']}\n"
        for row in sorted(items, key=lambda item: item['file'])
    ).encode('utf-8')).hexdigest()


def _archive_item(component_id, items):
    """Prefer a standalone repair pack; keep the old full Core as a fallback."""
    path = ROOT / 'components/runtime-features.json'
    try:
        registry = json.loads(path.read_text(encoding='utf-8-sig'))
        digest = _core_inventory_pin(items)
        standalone = registry.get('core_repair_packs', {}).get(component_id, {})
        legacy = registry.get('core_repair_archive', {})
        fallbacks = (
            (standalone.get('inventory_sha256'), standalone.get('asset'), True),
            (legacy.get('component_pins', {}).get(component_id), legacy.get('asset'), False),
        )
        for pin, asset, standalone_pack in fallbacks:
            if pin != digest or not isinstance(asset, dict):
                continue
            try:
                item = download_sources.mirrored_asset(asset)
                if not any(row['id'] == 'modelscope' for row in item['mirrors']):
                    continue
                if not item.get('url'):
                    continue
                return {**item, 'standalone_repair': standalone_pack}
            except (ValueError, TypeError, KeyError, AttributeError):
                continue
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return None


def _core_download_items(report):
    """A repair is offered only if every file needed by this installation is published."""
    missing = {row['path'] for row in report['errors']}
    items = [
        download_sources.pinned_component_item({**item, 'name': Path(item['file']).name}, root=ROOT)
        for item in report['items'] if item['file'] in missing
    ]
    if any('modelscope' not in download_sources.component_stations(item) or not item.get('url') for item in items):
        return ()
    return items


def _repair_core(component_id, source, progress, check):
    from vwa.app.process_control import job_lock
    from vwa.app.vwa_io import checked_tree
    from vwa.app.feature_components import _safe_target, resumable_cache_bytes
    data_root = effective_data_root(ROOT).resolve()
    comp_root = effective_components_root(ROOT).resolve()
    folder = data_root / 'cache/feature-downloads' / ('core-' + component_id)
    checked_tree(folder, data_root)
    folder.mkdir(parents=True, exist_ok=True)
    checked_tree(folder, data_root)
    with job_lock(folder):
        report = _core_report(component_id, check, progress)
        if not report['errors']:
            return {'ready': True, 'component': component_id}
        items = _core_download_items(report)
        staged = []
        if not items:
            asset = _archive_item(component_id, report['items'])
            if not asset:
                raise ValueError('缺失文件没有完整、已校验的魔搭副本；请用匹配的安装包修复。')
            archive_cache = folder.parent / 'core-archive' / asset['sha256']
            checked_tree(archive_cache, data_root)
            archive_cache.mkdir(parents=True, exist_ok=True)
            missing = {row['path'] for row in report['errors']}
            items = [item for item in report['items'] if item['file'] in missing]
            needed = sum(item['bytes'] for item in items) + 32 * 1024**2 + asset['bytes'] - resumable_cache_bytes(archive_cache, asset)
            comp_root.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(comp_root).free < needed:
                raise OSError('空间不足，已下载的文件会保留。')
            with job_lock(archive_cache):
                archive = optional_components.download(asset, archive_cache, progress, check, source=source)
            with zipfile.ZipFile(archive) as zf:
                for index, item in enumerate(items, 1):
                    target = _safe_target(comp_root, item)
                    member = zf.getinfo('VWA/' + item['file'])
                    if member.file_size != item['bytes']:
                        raise ValueError('Core 包内的文件不符合本机清单。')
                    cache = folder / item['sha256']
                    checked_tree(cache, data_root)
                    cache.mkdir(exist_ok=True)
                    from vwa.app.vwa_paths import is_link_reparse
                    got = cache / f'verified-content-{index}'
                    if got.exists() and is_link_reparse(got.lstat(), got):
                        raise ValueError('修复缓存不能是链接。')
                    digest = hashlib.sha256()
                    with zf.open(member) as inp, got.open('wb') as out:
                        for block in iter(lambda: inp.read(1024**2), b''):
                            if check is not None and check():
                                raise InterruptedError('解包已取消，安装包仍保留。')
                            out.write(block)
                            digest.update(block)
                    if digest.hexdigest() != item['sha256']:
                        raise ValueError('Core 包内文件 SHA-256 不符。')
                    progress(index, len(items), '正在逐项校验 Core 安装包中的文件。')
                    staged.append((item, got, target))
        else:
            done = 0
            total = sum(item['bytes'] for item in items)
            caches = [folder / f"{item['sha256']}-{index}" for index, item in enumerate(items)]
            needed = sum(item['bytes'] - resumable_cache_bytes(cache, item) for item, cache in zip(items, caches))
            comp_root.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(comp_root).free < needed + 32 * 1024**2:
                raise OSError('空间不足，已下载的文件会保留。')
            for item, cache in zip(items, caches):
                target = _safe_target(comp_root, item)
                checked_tree(cache, data_root)
                got = optional_components.download(
                    item, cache, lambda n, t, message: progress(done + n, total, message),
                    check, source=source,
                )
                staged.append((item, got, target))
                done += item['bytes']
        if check is not None and check():
            raise InterruptedError('修复已取消；已下载文件仍可使用。')
        for item, got, target in staged:
            target = _safe_target(comp_root, item)
            target.parent.mkdir(parents=True, exist_ok=True)
            _safe_target(comp_root, item)
            try:
                got.replace(target)
            except OSError:
                tmp_target = target.with_name(target.name + '.staging')
                shutil.copy2(got, tmp_target)
                tmp_target.replace(target)
                got.unlink(missing_ok=True)
        return {'ready': True, 'component': component_id}


def _core_row(component_id, check=None, *, include_download=True):
    try:
        report = _core_report(component_id, check)
        selector = _CORE_FILES[component_id][0]
        folder = report.get('folder') or _local_path(selector if selector.endswith('/') else str(Path(selector).parent))
        fields = _path_fields(folder)
    except InterruptedError:
        raise
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return _error_row(component_id, exc)
    items, issues = report['items'], report['errors']
    download_items = _core_download_items(report) if include_download else ()
    from_archive = _archive_item(component_id, items) if include_download and issues and not download_items else None
    if from_archive:
        download_items = (from_archive,)
    if not issues:
        status, detail = 'ready', '文件已就绪，可以检查完整性。'
    elif any(issue['reason'] != '文件缺失' for issue in issues):
        status, detail = 'damaged', '有文件无法读取或大小不符。'
    elif report['complete']:
        status, detail = 'partial', '部分组件文件缺失。'
    else:
        status, detail = 'missing', '此安装目录缺少组件文件。'
    if from_archive:
        detail += (' 从魔搭下载独立组件修复包，不需要重新下载 Core。'
                   if from_archive['standalone_repair']
                   else ' 此版本暂用魔搭 Core 整包修复，只替换需修复的文件。')
    return {
        **_row(component_id, status, detail=detail, installed=report['installed'],
               required=sum(item['bytes'] for item in items), can_verify=True,
               can_install=bool(download_items), download=sum(item['bytes'] for item in download_items),
               download_items=download_items),
        **fields, 'disk_bytes': report['installed'],
        'search_files': ' '.join(Path(item['file']).name for item in items),
    }


def _directory_bytes(folder, check):
    total = 0
    pending = [native_path(folder)]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if check is not None and check():
                    raise InterruptedError('已取消组件检查。')
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if is_link_reparse(info, entry.path):
                    continue
                if S_ISDIR(info.st_mode):
                    pending.append(entry.path)
                elif S_ISREG(info.st_mode):
                    total += info.st_size
    return total


def _optional_storage(row, root, check, *, include_disk_usage):
    component_id = row['id']
    if component_id == 'chinese':
        items = list(_manifest_items((_QWEN_DIR,), check))
        folder = _local_path(_QWEN_DIR)
        comp_base = resolved_root(effective_components_root(ROOT))
        pkg_base = resolved_root(ROOT)
        verified_comp, verified_pkg = set(), set()
        files = []
        for item in items:
            info = relative_file_stat(comp_base, item['file'], verified_comp)[1]
            if (info is None or not S_ISREG(info.st_mode)) and comp_base != pkg_base:
                info = relative_file_stat(pkg_base, item['file'], verified_pkg)[1]
            if info is not None and S_ISREG(info.st_mode):
                files.append(info)
        size = sum(info.st_size for info in files)
        removable = bool(files)
        names = [folder.name, *(Path(item['file']).name for item in items)]
    else:
        names = [component_id, row['search_files']]
        if not root.is_dir() or root.is_symlink() or root.is_junction():
            return {**_path_fields(root), 'can_open': False}
        if component_id == 'roformer':
            folder = optional_components.current(root, row['health'].get('target_runtime', 'cpu'))
            versions = ('current', 'current-cpu', 'current-cuda')
        elif component_id == 'roformer_onnx':
            folder = roformer_onnx_component.precision_directory(row['health'].get('target_precision'), root)
            versions = tuple('current-' + p for p in roformer_onnx_component.PRECISIONS)
        else:
            folder, versions = root / 'current', ('current',)
        removable = folder.is_dir() and not folder.is_symlink() and not folder.is_junction()
        size = row['installed_bytes']
        if include_disk_usage:
            size = sum(_directory_bytes(path, check) for name in versions if (path := root / name).is_dir()
                       and not path.is_symlink() and not path.is_junction())
    return {**_path_fields(folder), 'can_remove': removable and component_id not in CORE_COMPONENT_IDS, 'disk_bytes': size, 'search_files': ' '.join(names)}


def _roformer_manifest_items(spec, runtime):
    rows = []
    for key in ('weights', 'shared_wheels'):
        value = spec.get(key)
        if not isinstance(value, list):
            raise ValueError(f'BS-RoFormer 清单缺少 {key}。')
        rows.extend(value)
    torch_wheels = spec.get('torch_wheels')
    if not isinstance(torch_wheels, dict) or not isinstance(torch_wheels.get(runtime), dict):
        raise ValueError(f'BS-RoFormer 清单缺少 {runtime} 运行库。')
    rows.append(torch_wheels[runtime])
    for item in rows:
        if not isinstance(item, dict) or type(item.get('bytes')) is not int or item['bytes'] < 0:
            raise ValueError('BS-RoFormer 清单文件大小无效。')
    return rows


def _roformer_row(runtime):
    model = 'roformer'
    try:
        state = optional_components.status()
        spec = optional_components.manifest()
        if runtime == 'auto':
            installed = state.get('installed_runtimes')
            if installed is None:
                installed = [state.get('runtime')] if state.get('ready') else []
            runtime = 'cuda' if 'cuda' in installed else 'cpu'
        items = _roformer_manifest_items(spec, runtime)
        download = sum(item['bytes'] for item in items)
        install_sizes = spec.get('install_bytes')
        expanded = install_sizes.get(runtime) if isinstance(install_sizes, dict) else None
        expanded = _nonnegative_int(expanded)
        required = download + expanded + 512 * 1024**2
    except Exception as exc:
        return _error_row('roformer', exc, model=model)

    ready = bool(state.get('ready'))
    installed_runtimes = state.get('installed_runtimes')
    if isinstance(installed_runtimes, (list, tuple)):
        installed_runtimes = [rt for rt in ('cuda', 'cpu') if rt in installed_runtimes]
    else:
        rt_single = state.get('runtime') if state.get('runtime') in ('cpu', 'cuda') else None
        installed_runtimes = [rt_single] if (ready and rt_single) else []
    target_ready = runtime in installed_runtimes
    installed_runtime = runtime if target_ready else (installed_runtimes[0] if installed_runtimes else None)
    runtime_states = {rt: ('ready' if rt in installed_runtimes else 'missing') for rt in ('cuda', 'cpu')}
    verification = state.get('verification') if isinstance(state.get('verification'), dict) else {}
    cached = 0
    for item in items:
        name = item.get('name')
        if not isinstance(name, str) or not name or Path(name).name != name:
            continue
        try:
            cached += feature_components.resumable_cache_bytes(optional_components.COMPONENT / 'downloads', item)
        except OSError:
            cached = None
            break
    health = {'runtime': installed_runtime or '', 'ready_runtime': (installed_runtime or '') if installed_runtimes else '',
              'installed_runtimes': installed_runtimes,
              'runtimes': runtime_states,
              'target_runtime': runtime,
              'deprecated': True,
              'cache_bytes': cached,
              'installed_estimate': bool(target_ready),
              'scope': '安装收据、文件路径与大小；完整校验另行执行',
              'source': '当前固定组件清单（旧版 PyTorch）'}
    if target_ready:
        installed = expanded
        if verification.get('content_verified') or verification.get('sha256_checked'):
            verify_note = '元数据与完整 SHA-256 校验通过；不会加载模型。'
        else:
            verify_note = '元数据检查通过；尚未执行完整 SHA-256 校验。'
        if len(installed_runtimes) == 2:
            status_text = '已就绪（CUDA+CPU）'
            detail = f'GPU (CUDA) 与 CPU 运行库均已独立安装，可自由切换无需重新下载。{verify_note}'
        elif runtime == 'cuda':
            status_text = '已就绪（CUDA）'
            detail = f'GPU (CUDA) 运行库已安装（同时支持 CPU 推理，无需另装 CPU 版）；CPU 独立版未安装。{verify_note}'
        else:
            status_text = '已就绪（CPU）'
            detail = f'CPU 运行库已安装；GPU (CUDA) 运行库未安装（后续加装 CUDA 不会覆盖现有 CPU 版）。{verify_note}'
        return _row(
            'roformer', 'ready', status_text=status_text, detail=detail,
            download=download, installed=installed, required=required,
            can_install=True, can_verify=True, can_use=True, model=model, health=health, download_items=items,
        )

    if installed_runtimes:
        other_runtime = installed_runtimes[0]
        if other_runtime == 'cuda' and runtime == 'cpu':
            status_text = '已装 CUDA · CPU 未装'
            detail = (
                '已安装 GPU (CUDA) 运行库（已自带 CPU 推理能力，在准备工作流中可直接选择 CPU，无需另行下载 CPU 版）；'
                '当前查看的 CPU 独立运行库未安装，若加装也会独立保存，不会覆盖 CUDA 版。'
            )
        else:
            status_text = '已装 CPU · CUDA 未装'
            detail = (
                '已安装 CPU 运行库；当前选择的 GPU (CUDA) 运行库尚未安装。'
                '下载安装 CUDA 版会独立保存，不会覆盖已安装的 CPU 版。'
            )
        return _row(
            'roformer', 'missing',
            status_text=status_text,
            detail=detail,
            download=download, installed=0, required=required,
            can_install=True, can_verify=False, can_use=False, model=model, health=health, download_items=items,
        )

    state_value = state.get('state') or verification.get('state')
    if state_value in _FEATURE_STATUS:
        status = state_value
    elif state_value == 'corrupt':
        status = 'damaged'
    else:
        status = _tree_presence(
            optional_components.COMPONENT,
            damaged_names=(f'current-{runtime}', 'current'),
            partial_names=('downloads', f'staging-{runtime}', f'previous-{runtime}', 'staging', 'previous'),
        )
    if status == 'ready':
        status = 'damaged'
    if status == 'damaged':
        detail = 'BS-RoFormer 安装目录存在，但元数据或收据检查未通过；可修复或完整校验。'
        can_verify = True
    elif status == 'partial':
        detail = '检测到未完成的 BS-RoFormer 下载或暂存；当前目标尚未就绪。'
        can_verify = False
    elif status == 'error':
        detail = 'BS-RoFormer 状态报告为错误；请检查清单或安装目录。'
        can_verify = False
    else:
        detail = '当前运行库尚未安装；可直接开始下载并安装。'
        can_verify = False
    return _row(
        'roformer', status, detail=detail,
        download=download, installed=0, required=required,
        can_install=status != 'error', can_verify=can_verify, can_use=False,
        model=model, health=health, download_items=items,
    )


def _chinese_row():
    try:
        state = feature_components.status('chinese')
        download_items = () if state.get('state') == 'error' else tuple(
            download_sources.pinned_component_item({**item, 'name': Path(item['file']).name}, root=ROOT)
            for item in feature_components.specification('chinese')['files']
        )
        if state.get('runtime_missing'):
            runtime = feature_components.specification('chinese')['runtime_files']
            asset = feature_components._runtime_archive_asset('chinese', ROOT, runtime)
            if asset:
                download_items += (download_sources.pinned_component_item(asset, root=ROOT),)
    except Exception as exc:
        return _error_row('chinese', exc)
    status = state.get('state')
    if status == 'corrupt':
        status = 'damaged'
    if status not in _FEATURE_STATUS:
        status = 'ready' if state.get('ready') else 'missing'
    if status == 'ready' and not state.get('ready'):
        status = 'damaged'

    total = _nonnegative_int(state.get('bytes'))
    installed = _nonnegative_int(state.get('complete_bytes'))
    complete = _nonnegative_int(state.get('complete_files'))
    files = _nonnegative_int(state.get('files'))
    cached = _nonnegative_int(state.get('partial_bytes'))
    can_verify = status in {'ready', 'partial', 'damaged'} and (installed > 0 or cached > 0)
    if status == 'ready':
        detail = 'Qwen3-ASR 模型文件已就绪；完整校验会逐文件核对固定 SHA-256。'
    elif status == 'error':
        detail = state.get('error') or 'Qwen3-ASR 模型清单或路径状态无法读取。'
    elif status == 'damaged':
        detail = f'Qwen3-ASR 模型文件需要修复（{complete} / {files} 个文件完整）；可继续下载并重新校验。'
    elif status == 'partial':
        detail = f'Qwen3-ASR 模型已准备 {complete} / {files} 个文件；下载缓存可断点续传。'
    else:
        detail = 'Qwen3-ASR 模型尚未安装；下载后可离线使用，完整校验会逐文件核对 SHA-256。'
    return _row(
        'chinese', status, detail=detail,
        download=total, installed=installed, required=total,
        can_install=status != 'error', can_verify=can_verify,
        can_use=status == 'ready', model=None, download_items=download_items,
        health={'version': str(state.get('revision') or '')[:16], 'cache_bytes': cached,
                'complete_files': complete, 'expected_files': files,
                'scope': '清单与本地文件检查；完整校验另行执行', 'source': '固定模型版本'},
    )


def _expression_row():
    try:
        state = expression_component.status()
        spec = expression_component.SPEC
        download = _nonnegative_int(spec.get('bytes')) if isinstance(spec, dict) else 0
    except Exception as exc:
        return _error_row('expression', exc)
    ready = bool(state.get('ready'))
    if ready:
        status = 'ready'
        detail = ('WORLD 已由 Python 运行库提供。' if state.get('source') == 'bundled'
                  else 'WORLD 安装收据与列出的文件摘要检查通过；校验不会加载扩展。')
    else:
        status_value = state.get('state')
        if status_value in _FEATURE_STATUS and status_value != 'ready':
            status = status_value
        elif status_value == 'corrupt':
            status = 'damaged'
        else:
            status = _tree_presence(expression_component.COMPONENT)
        detail = {
            'damaged': 'WORLD 组件目录存在，但收据或文件摘要检查未通过；可重新安装修复。',
            'partial': '检测到未完成的 WORLD 下载或暂存；组件尚未就绪。',
            'error': 'WORLD 组件状态报告为错误；请检查安装目录。',
            'missing': expression_component.REPAIR_GUIDANCE,
        }.get(status, 'WORLD 参考音色组件尚未就绪。')
    bundled = ready and state.get('source') == 'bundled'
    if bundled:
        download = 0
    installed = _nonnegative_int(state.get('bytes')) if ready else 0
    can_verify = ready or status == 'damaged'
    row = _row(
        'expression', status, detail=detail,
        download=download, installed=installed, required=max(16 * 1024**2, download, installed),
        can_install=not bundled and status != 'error', can_verify=can_verify,
        can_use=status == 'ready', model=None,
        download_items=() if bundled else (spec,),
        health={'version': str(state.get('version') or ''), 'scope': '安装收据和列出的文件摘要',
                'source': state.get('source', ''), 'path': state.get('path', '')},
    )
    if state.get('path'):
        row.update(_path_fields(Path(state['path'])))
    return row


def _roformer_onnx_row(precision=None):
    model = 'roformer_onnx'
    try:
        recommendation = gpu_backend.recommend_roformer_onnx()
        recommended = recommendation['recommended_precision']
        state = roformer_onnx_component.status(recommended_precision=recommended)
        target_prec = roformer_onnx_component.normalize_precision(
            (state.get('precision') or recommended) if precision in (None, 'auto') else precision
        )
        spec = roformer_onnx_component.manifest()
        items = roformer_onnx_component.manifest_items(spec, target_prec)
        if ort_webgpu_runtime.status(ort_webgpu_runtime.RUNTIME_ROOT)['ready']:
            items.remove(spec['runtime_wheel'])
        download = sum(item['bytes'] for item in items)
        install_sizes = spec.get('install_bytes')
        expanded = _nonnegative_int(install_sizes.get(target_prec) if isinstance(install_sizes, dict) else 0)
        required = download + expanded + 512 * 1024**2
    except Exception as exc:
        return _error_row('roformer_onnx', exc, model=model)

    installed_precisions = [
        p for p in roformer_onnx_component.PRECISIONS
        if p in (state.get('installed_precisions') or ())
    ]
    prec_states = {p: ('ready' if p in installed_precisions else 'missing') for p in roformer_onnx_component.PRECISIONS}
    target_ready = target_prec in installed_precisions
    cached = 0
    for item in items:
        name = item.get('name')
        if not isinstance(name, str) or not name or Path(name).name != name:
            continue
        try:
            cached += feature_components.resumable_cache_bytes(roformer_onnx_component.COMPONENT / 'downloads', item)
        except OSError:
            cached = None
            break
    health = {
        'experimental': True,
        'target_precision': target_prec,
        'installed_precisions': installed_precisions,
        'precisions': prec_states,
        'recommendation': recommendation,
        'cache_bytes': cached,
        'installed_estimate': bool(target_ready),
        'scope': 'ONNX 权重、配置与隔离 onnxruntime-webgpu 1.27.0 校验；不影响原版 PyTorch CUDA 与 DirectML',
        'source': '实验性固定组件清单（致谢 AU-ki 导出）',
    }
    label_map = {'fp16_10s': '10s FP16', 'fp16': '20s FP16'}
    target_label = label_map[target_prec]
    if target_ready:
        onnx_status = (
            '已就绪（10s+20s）' if len(installed_precisions) == 2
            else ('已就绪（10s）' if target_prec == 'fp16_10s' else '已就绪（20s）')
        )
        detail = (
            f'实验性 {target_label} 与隔离 WebGPU 运行库已就绪（默认不启用，可在准备工作流中手动选用）。'
            f'{recommendation["reason"]}'
        )
        return _row(
            'roformer_onnx', 'ready', status_text=onnx_status, detail=detail,
            download=download, installed=expanded, required=required,
            can_install=True, can_verify=True, can_use=True, model=model,
            health=health, download_items=items,
        )
    if installed_precisions:
        other = label_map[installed_precisions[0]]
        other_short = '10s' if installed_precisions[0] == 'fp16_10s' else '20s'
        target_short = '10s' if target_prec == 'fp16_10s' else '20s'
        detail = (
            f'已安装实验性 {other}；当前选中的 {target_label} 尚未安装（两档独立存储互不覆盖）。'
            f'{recommendation["reason"]}'
        )
        return _row(
            'roformer_onnx', 'missing', status_text=f'已装 {other_short} · {target_short} 未装', detail=detail,
            download=download, installed=0, required=required,
            can_install=True, can_verify=False, can_use=False, model=model,
            health=health, download_items=items,
        )
    status = _tree_presence(
        roformer_onnx_component.COMPONENT,
        damaged_names=(f'current-{target_prec}',),
        partial_names=('downloads', f'staging-{target_prec}', f'previous-{target_prec}'),
    )
    if status == 'damaged':
        detail = 'BS-RoFormer ONNX（实验性）目录存在但校验未通过；可重新安装或校验。'
        can_verify = True
    elif status == 'partial':
        detail = '检测到未完成的 BS-RoFormer ONNX（实验性）下载或暂存；可继续下载。'
        can_verify = False
    else:
        detail = (
            f'实验性跨厂商 WebGPU / ONNX 后端，默认不启用。{recommendation["reason"]}'
            ' 8 GB 及以下显存请仅用 10s FP16；20s FP16 需 12 GB+ 独立显存。'
        )
        can_verify = False
    return _row(
        'roformer_onnx', status, detail=detail,
        download=download, installed=0, required=required,
        can_install=True, can_verify=can_verify, can_use=False, model=model,
        health=health, download_items=items,
    )


def _duality_kara2_row():
    model = 'duality'
    try:
        state = roformer_onnx_component.duality_status()
        spec = roformer_onnx_component.duality_spec()
        items = list(spec.get('files') or spec.get('weights') or ())
        rt_state = ort_webgpu_runtime.status()
        if not rt_state.get('ready'):
            rt_spec = ort_webgpu_runtime.wheel_spec()
            if rt_spec:
                items.append(rt_spec)
        download = sum(_nonnegative_int(item.get('bytes')) for item in items)
        expanded = _nonnegative_int(spec.get('install_bytes')) or download
        required = download + expanded + 256 * 1024**2
    except Exception as exc:
        return _error_row('duality_kara2', exc, model=model)

    ready = bool(state.get('ready'))
    cached = 0
    for item in items:
        name = item.get('name')
        if not isinstance(name, str) or not name or Path(name).name != name:
            continue
        try:
            cached += feature_components.resumable_cache_bytes(
                roformer_onnx_component.DUALITY_COMPONENT / 'downloads', item,
            )
        except OSError:
            cached = None
            break
    health = {
        'recommended': True,
        'runtime_ready': bool(state.get('runtime_ready')),
        'weights_ready': bool(state.get('weights_ready')),
        'cache_bytes': cached,
        'installed_estimate': ready,
        'scope': 'Duality+KARA2 FP16 ONNX 权重与共享 onnxruntime-webgpu 1.27.0 校验',
        'source': 'Apache-2.0（致谢 Mel-Band RoFormer / Duality+KARA2）',
    }
    if ready:
        return _row(
            'duality_kara2', 'ready',
            detail='一步三轨（主唱 / 和声 / 伴奏）与共享 WebGPU 运行库已就绪，支持全品牌显卡与 CPU。',
            download=download, installed=expanded, required=required,
            can_install=True, can_verify=True, can_use=True, model=model,
            health=health, download_items=items,
        )
    status = _tree_presence(
        roformer_onnx_component.DUALITY_COMPONENT,
        damaged_names=('current',),
        partial_names=('downloads', 'staging', 'previous'),
    )
    if state.get('weights_ready') and not state.get('runtime_ready'):
        status = 'partial'
        detail = '模型权重已就绪，但共享 WebGPU 运行库缺失；点击安装将补全运行库。'
        can_verify = True
    elif status == 'damaged':
        detail = 'Mel-Band RoFormer 三轨目录存在但校验未通过；可重新安装或校验。'
        can_verify = True
    elif status == 'partial':
        detail = '检测到未完成的 Mel-Band RoFormer 三轨下载或暂存；可继续断点续传。'
        can_verify = False
    else:
        detail = '230 MB FP16 一步输出主唱/和声/伴奏三轨，与 BS-RoFormer ONNX 共用一份 WebGPU 运行库。'
        can_verify = False
    return _row(
        'duality_kara2', status, detail=detail,
        download=download, installed=0, required=required,
        can_install=True, can_verify=can_verify, can_use=False, model=model,
        health=health, download_items=items,
    )


def _dereverb_foxjoy_row():
    try:
        state = dereverb_analysis.status()
        items = [dereverb_analysis.MODEL_SPEC, dereverb_analysis.META_SPEC]
        download = sum(_nonnegative_int(item.get('bytes')) for item in items)
        required = download + 128 * 1024**2
    except Exception as exc:
        return _error_row('dereverb_foxjoy', exc)

    ready = bool(state.get('ready'))
    cached = 0
    for item in items:
        try:
            cached += feature_components.resumable_cache_bytes(
                dereverb_analysis.COMPONENT / 'downloads', item,
            )
        except OSError:
            cached = None
            break
    health = {
        'cache_bytes': cached,
        'installed_estimate': ready,
        'scope': 'FoxJoy Reverb_HQ ONNX 权重与参数文件 SHA-256 校验（仅分析前去混响，不改动导出人声）',
        'source': 'ModelScope 固定提交镜像（UVR MDX-Net FoxJoy）',
    }
    if ready:
        return _row(
            'dereverb_foxjoy', 'ready',
            detail='已就绪：开启“扒谱前自动去混响”后，检测到高混响人声将自动生成分析专用干声。',
            download=download, installed=download, required=required,
            can_install=True, can_verify=True, can_use=True,
            health=health, download_items=items,
        )
    status = _tree_presence(
        dereverb_analysis.COMPONENT,
        damaged_names=('current',),
        partial_names=('downloads', 'staging', 'previous'),
    )
    if status == 'damaged':
        detail = '去混响分析模型目录存在但校验未通过；可重新安装或校验。'
        can_verify = True
    elif status == 'partial':
        detail = '检测到未完成的去混响模型下载；可继续断点续传。'
        can_verify = False
    else:
        detail = '64 MB DirectML/CPU 去混响模型；未安装时准备工作流会自动跳过，不影响正常出谱。'
        can_verify = False
    return _row(
        'dereverb_foxjoy', status, detail=detail,
        download=download, installed=0, required=required,
        can_install=True, can_verify=can_verify, can_use=False,
        health=health, download_items=items,
    )


def _jizura_pv_row():
    try:
        state = jizura_studio.jizura_status()
        items = [jizura_studio.JIZURA_SPEC]
        download = _nonnegative_int(jizura_studio.JIZURA_SPEC.get('bytes'))
        required = download * 4 + 32 * 1024**2
    except Exception as exc:
        return _error_row('jizura_pv', exc)

    ready = bool(state.get('ready'))
    cached = 0
    try:
        cached = feature_components.resumable_cache_bytes(
            jizura_studio.COMPONENT / 'downloads', jizura_studio.JIZURA_SPEC,
        )
    except OSError:
        cached = None
    health = {
        'cache_bytes': cached,
        'installed_estimate': ready,
        'scope': 'JIZURA v0.14.0 离线动态歌词 PV 工作台页面与清单 SHA-256 校验（MIT）',
        'source': 'ModelScope 固定提交镜像（JIZURA v0.14.0）',
    }
    if ready:
        installed_bytes = _nonnegative_int(state.get('installed_bytes')) or download
        return _row(
            'jizura_pv', 'ready',
            detail='已就绪：可在「交付与发布」页一键打开离线动态文字 PV 工作台，导出 MP4 将自动回流交付页。',
            download=download, installed=installed_bytes, required=required,
            can_install=True, can_verify=True, can_use=True,
            health=health, download_items=items,
        )
    status = _tree_presence(
        jizura_studio.COMPONENT,
        damaged_names=('current',),
        partial_names=('downloads', 'staging', 'previous'),
    )
    if status == 'damaged':
        detail = '动态文字 PV 工作台目录存在但缺少必需文件；可重新安装或校验。'
        can_verify = True
    elif status == 'partial':
        detail = '检测到未完成的动态文字 PV 工作台下载；可继续安装。'
        can_verify = False
    else:
        detail = '约 3.2 MB 纯本地离线动态文字 PV 工作台（MIT）；在交付页点击“安装并打开”或在此一键安装后即可离线使用。'
        can_verify = False
    return _row(
        'jizura_pv', status, detail=detail,
        download=download, installed=0, required=required,
        can_install=True, can_verify=can_verify, can_use=False,
        health=health, download_items=items,
    )


def _pv_optional_row(component_id: str):
    try:
        spec = pv_optional_components.spec_for(component_id)
        root = pv_optional_components.component_root(component_id)
        state = pv_optional_components.status(component_id)
        items = [spec]
        download = _nonnegative_int(spec.get('bytes'))
        required = download * 4 + 32 * 1024**2
    except Exception as exc:
        return _error_row(component_id, exc)

    ready = bool(state.get('ready'))
    cached = 0
    try:
        cached = feature_components.resumable_cache_bytes(root / 'downloads', spec)
    except OSError:
        cached = None
    is_jy = component_id == 'pv_jianying'
    health = {
        'cache_bytes': cached,
        'installed_estimate': ready,
        'scope': (
            'pyJianYingDraft 0.3.1 与依赖包 SHA-256 校验（Apache-2.0 / MIT）'
            if is_jy else 'MIDIVisualizer v7.3 可执行文件与清单 SHA-256 校验（MIT）'
        ),
        'source': (
            'ModelScope 固定提交镜像（pyJianYingDraft 0.3.1）'
            if is_jy else 'ModelScope 固定提交镜像 / GitHub Release（MIDIVisualizer v7.3）'
        ),
    }
    if ready:
        installed_bytes = _nonnegative_int(state.get('installed_bytes')) or download
        detail = (
            '已就绪：可在「PV 制作 → 专业交接」开启剪映草稿导出（实验性）。'
            if is_jy else '已就绪：可在「PV 制作 → 音高卷帘」直接调用 MIDIVisualizer 导出 3D 钢琴瀑布流。'
        )
        return _row(
            component_id, 'ready', detail=detail,
            download=download, installed=installed_bytes, required=required,
            can_install=True, can_verify=True, can_use=True,
            health=health, download_items=items,
        )
    status = _tree_presence(
        root,
        damaged_names=('current',),
        partial_names=('downloads', 'staging', 'previous'),
    )
    if status == 'damaged':
        detail = '可选 PV 组件目录存在但缺少必需文件；可重新安装或校验。'
        can_verify = True
    elif status == 'partial':
        detail = '检测到未完成的可选 PV 组件下载；可继续安装。'
        can_verify = False
    else:
        detail = (
            '约 12.6 MB（Apache-2.0 / MIT）；安装后即可在专业交接包中一键生成剪映草稿。'
            if is_jy else '约 7.2 MB（MIT）；安装后即可一键导出 3D 钢琴粒子瀑布流透明序列（不安装也可使用内置 F0 卷帘）。'
        )
        can_verify = False
    return _row(
        component_id, status, detail=detail,
        download=download, installed=0, required=required,
        can_install=True, can_verify=can_verify, can_use=False,
        health=health, download_items=items,
    )


def preparation_catalog(core_ids, *, alternate=None, check=None):
    """Read only readiness and the relevant optional component's install estimates."""
    rows = []
    for key in dict.fromkeys(core_ids):
        if check is not None and check():
            raise InterruptedError('已取消组件检查。')
        if key == 'builtin':
            rows.append(_builtin_row(check))
        elif key == 'chinese':
            rows.append(_chinese_row())
        elif key == 'expression':
            rows.append(_expression_row())
        elif key == 'dereverb_foxjoy':
            rows.append(_dereverb_foxjoy_row())
        else:
            rows.append(_core_row(key, check, include_download=False))
    if alternate is not None:
        key, device, precision, _ = alternate
        if key == 'duality_kara2':
            rows.append(_duality_kara2_row())
        elif key == 'roformer_onnx':
            rows.append(_roformer_onnx_row(precision))
        else:
            rows.append(_roformer_row(device))
    return rows


@download_sources.catalog_snapshot()
def catalog(runtime='auto', *, check=None, onnx_precision=None, include_disk_usage=False) -> list[dict]:
    """Return readiness rows, with optional on-disk totals for component management."""
    if runtime != 'auto':
        runtime = _runtime(runtime)
    rows = []
    readers = (
        lambda: _core_row('builtin', check),
        lambda: _roformer_row(runtime),
        _chinese_row,
        _expression_row,
        lambda: _roformer_onnx_row(onnx_precision),
        _duality_kara2_row,
        _dereverb_foxjoy_row,
        _jizura_pv_row,
        lambda: _pv_optional_row('pv_jianying'),
        lambda: _pv_optional_row('pv_midivisualizer'),
        *(lambda key=key: _core_row(key, check) for key in _CORE_FILES if key != 'builtin'),
    )
    for read in readers:
        if check is not None and check():
            raise InterruptedError('已取消组件检查。')
        row = read()
        root = {
            'roformer': optional_components.COMPONENT,
            'roformer_onnx': roformer_onnx_component.COMPONENT,
            'duality_kara2': roformer_onnx_component.DUALITY_COMPONENT,
            'dereverb_foxjoy': dereverb_analysis.COMPONENT,
            'jizura_pv': jizura_studio.COMPONENT,
            'pv_jianying': pv_optional_components.JIANYING_COMPONENT,
            'pv_midivisualizer': pv_optional_components.MIDIVISUALIZER_COMPONENT,
            'chinese': effective_components_root(feature_components.ROOT),
            'expression': expression_component.COMPONENT if row['health'].get('source') != 'bundled' else None,
        }.get(row['id'])
        if row['id'] == 'builtin':
            row['model'] = 'dual'
            if row['status'] == 'ready':
                row['can_use'] = _builtin_row(check)['can_use']
        if root is not None:
            try:
                row.update(_optional_storage(row, root, check, include_disk_usage=include_disk_usage))
            except InterruptedError:
                raise
            except (OSError, ValueError):
                pass
            row['health']['volume'] = _install_volume(root)
            reserve = row['required_bytes']
            if row['id'] == 'chinese' and reserve:
                reserve += 64 * 1024**2
            row['health']['reserve_bytes'] = reserve
        rows.append(row)
    return [{key: row[key] for key in ROW_KEYS} for row in rows]


def _build_strategy_registry():
    from vwa.app.component_engine import ComponentStrategyRegistry

    registry = ComponentStrategyRegistry()
    registry.register(
        'repair_archive',
        install=lambda cid, *, source, callback, check, **_: _repair_core(cid, source, callback, check),
        verify=lambda cid, *, callback, check, **_: (
            lambda report: {
                'component': cid,
                'verified': not report['errors'],
                'state': 'verified' if not report['errors'] else 'corrupt',
                'errors': report['errors'],
                'progress': report['progress'],
            }
        )(_core_report(cid, check, callback)),
    )
    registry.register(
        'roformer',
        install=lambda cid, *, runtime, callback, check, force, source, **_: optional_components.install(
            _runtime(runtime), callback, check, force=bool(force), source=source,
        ),
        verify=lambda cid, *, runtime, progress, check, **_: (
            optional_components.full_verify(progress=progress, check=check)
            if runtime is None
            else optional_components.full_verify(progress=progress, check=check, runtime=_runtime(runtime))
        ),
    )
    registry.register(
        'roformer_onnx',
        install=lambda cid, *, precision, callback, check, force, source, **_: roformer_onnx_component.install(
            roformer_onnx_component.normalize_precision(precision), callback, check, force=bool(force), source=source,
        ),
        verify=lambda cid, *, precision, progress, check, **_: (
            roformer_onnx_component.full_verify(progress=progress, check=check)
            if precision is None
            else roformer_onnx_component.full_verify(
                progress=progress, check=check, precision=roformer_onnx_component.normalize_precision(precision),
            )
        ),
    )
    registry.register(
        'duality_kara2',
        install=lambda cid, *, callback, check, force, source, **_: roformer_onnx_component.duality_install(
            callback, check, force=bool(force), source=source,
        ),
        verify=lambda cid, *, progress, check, **_: roformer_onnx_component.duality_full_verify(
            progress=progress, check=check,
        ),
    )
    registry.register(
        'dereverb_foxjoy',
        install=lambda cid, *, callback, check, force, source, **_: dereverb_analysis.install(
            callback, check, force=bool(force), source=source,
        ),
        verify=lambda cid, *, progress, check, **_: dereverb_analysis.full_verify(
            progress=progress, check=check,
        ),
    )
    registry.register(
        'jizura_pv',
        install=lambda cid, *, callback, check, force, source, **_: jizura_studio.install(
            callback, check, force=bool(force), source=source,
        ),
        verify=lambda cid, *, progress, check, **_: jizura_studio.full_verify(
            progress=progress, check=check,
        ),
    )
    for _pv_cid in ('pv_jianying', 'pv_midivisualizer'):
        registry.register(
            _pv_cid,
            install=lambda cid, *, callback, check, force, source, **_: pv_optional_components.install(
                cid, callback, check, force=bool(force), source=source,
            ),
            verify=lambda cid, *, progress, check, **_: pv_optional_components.full_verify(
                cid, progress=progress, check=check,
            ),
        )
    registry.register(
        'chinese',
        install=lambda cid, *, callback, check, source, **_: feature_components.install(
            'chinese', callback, check, source=source,
        ),
        verify=lambda cid, *, progress, check, **_: feature_components.verify(
            'chinese', progress=progress, check=check,
        ),
    )
    registry.register(
        'expression',
        install=lambda cid, *, callback, check, source, **_: expression_component.install(
            callback, check, source=source,
        ),
        verify=lambda cid, *, callback, **_: _verify_expression(callback),
    )
    return registry


def _verify_expression(callback):
    result = expression_component.verify()
    if isinstance(result, dict):
        callback(1, 1, 'WORLD 组件校验结束')
        return result
    verified = bool(result)
    bundled = verified and expression_component.status().get('source') == 'bundled'
    callback(1, 1, 'WORLD 组件校验结束')
    return {
        'component': 'expression',
        'level': 'runtime-import' if bundled else 'receipt-files',
        'scope': 'WORLD 已由 Python 运行库提供。' if bundled else 'WORLD 安装收据及其中列出的全部文件 SHA-256；不加载扩展。',
        'verified': verified,
        'state': 'verified' if verified else 'corrupt',
    }


def install(component_id, *, runtime=None, precision=None, source='auto', progress=None,
            check=None, force=False):
    """Dispatch installation via the unified ComponentStrategyRegistry."""
    from vwa.app.component_engine import strategy_for_component

    callback = _progress(progress)
    if component_id not in _COMPONENTS:
        raise ValueError('未知的组件标识。')
    strategy = 'repair_archive' if component_id in _CORE_FILES else strategy_for_component(component_id)
    return _build_strategy_registry().install(
        component_id,
        strategy=strategy,
        runtime=runtime,
        precision=precision,
        source=source,
        force=force,
        callback=callback,
        check=check,
    )


def uninstall(component_id, *, runtime='cpu', precision='fp16_10s'):
    """Remove a managed installation tier while holding its existing install lock."""
    if component_id in CORE_COMPONENT_IDS:
        raise ValueError('内置核心组件不能卸载。')
    if component_id == 'chinese':
        return feature_components.uninstall(component_id)

    from vwa.app.vwa_io import checked_tree, rmtree_checked
    if component_id == 'roformer':
        owner = optional_components.COMPONENT
        target = optional_components.current(owner, _runtime(runtime))
        lock = optional_components._component_lock(owner, install=True)
    elif component_id == 'roformer_onnx':
        owner = roformer_onnx_component.COMPONENT
        target = roformer_onnx_component.precision_directory(precision, owner)
        if (ort_webgpu_runtime.packages_dir() == target / 'packages'
                and roformer_onnx_component.duality_resolve_files() is not None):
            raise ValueError('Duality still uses this legacy WebGPU runtime. Install the shared runtime first.')
        lock = roformer_onnx_component._component_lock(owner, install=True)
    elif component_id == 'duality_kara2':
        owner = roformer_onnx_component.DUALITY_COMPONENT
        target = owner / 'current'
        lock = roformer_onnx_component._component_lock(owner, install=True)
    elif component_id == 'dereverb_foxjoy':
        owner = dereverb_analysis.COMPONENT
        target = owner / 'current'
        lock = dereverb_analysis._component_lock(owner)
    elif component_id == 'jizura_pv':
        owner = jizura_studio.COMPONENT
        target = owner / 'current'
        lock = jizura_studio._component_lock(owner)
    elif component_id in ('pv_jianying', 'pv_midivisualizer'):
        owner = pv_optional_components.component_root(component_id)
        target = owner / 'current'
        lock = pv_optional_components.component_lock(component_id, owner)
    else:
        raise ValueError('这个组件不能单独卸载。')
    checked_tree(owner, effective_components_root(ROOT))
    with lock:
        if target.exists() or target.is_symlink():
            checked_tree(target, owner)
            rmtree_checked(target)


def verify(component_id, *, runtime=None, precision=None, progress=None, check=None):
    """Dispatch verification via the unified ComponentStrategyRegistry."""
    from vwa.app.component_engine import strategy_for_component

    callback = _progress(progress)
    if component_id not in _COMPONENTS:
        raise ValueError('未知的组件标识。')
    strategy = 'repair_archive' if component_id in _CORE_FILES else strategy_for_component(component_id)
    return _build_strategy_registry().verify(
        component_id,
        strategy=strategy,
        runtime=runtime,
        precision=precision,
        progress=progress,
        callback=callback,
        check=check,
    )


def component_directory(component_id, rows):
    """Return only a currently catalogued, existing installation directory."""
    row = next((row for row in rows if row['id'] == component_id and row.get('can_open')), None)
    if row:
        path = _local_path(row['install_path'])
        if path.is_dir() and not path.is_junction() and not path.is_symlink():
            return path
    return None


def verification_summary(report):
    """Small user-facing snapshot from the most recent explicit check."""
    if not isinstance(report, dict):
        return {}
    rows = {}
    for key in ('corrupted', 'errors', 'unverified'):
        for row in report.get(key) or ():
            if isinstance(row, dict):
                path = row.get('path') or row.get('file') or ''
                reason = row.get('message') or row.get('reason') or row.get('code') or ''
                if path or reason:
                    label = ' · '.join(str(part) for part in (path, reason) if part)[:480]
                    rows.setdefault(label, {'path': str(path)[:480], 'reason': str(reason)[:480]})
    raw_progress = report.get('progress')
    progress = raw_progress if isinstance(raw_progress, dict) else {}
    count = progress.get('sha256_checked', report.get('checked_files'))
    expected = progress.get('files_expected')
    if report.get('feature') == 'chinese':
        expected = report.get('files')
        if count is None and report.get('verified'):
            count = report.get('complete_files')
    return {'state': str(report.get('state') or ''), 'verified': report.get('verified') is True,
            'checked': count if type(count) is int else None,
            'expected': expected if type(expected) is int and expected > 0 else None,
            'issues': list(rows)[:8], 'issue_rows': list(rows.values())[:8], 'issue_count': len(rows)}


__all__ = [
    'COMPONENT_IDS', 'CORE_COMPONENT_IDS', 'ROW_KEYS', 'STATUSES',
    'catalog', 'install', 'verify',
]
