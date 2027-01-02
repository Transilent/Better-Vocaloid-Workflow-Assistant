"""Explicit disposable locations. User state, sessions, models and results are protected."""
import errno
import json
import shutil
from pathlib import Path
from vwa.app.common import ROOT, job_directories, app_path, file_hash
from vwa.app.vwa_paths import effective_components_root, effective_data_root
from vwa.state.task_store import size, checked_tree, locked, read_json, format_size
from vwa.app.vwa_io import rmtree_checked

_COMPONENT_CACHES = (
    'dependencies/optional/bs-roformer', 'dependencies/optional/bs-roformer-onnx',
    'dependencies/optional/duality-kara2-onnx', 'dependencies/optional/dereverb-foxjoy',
    'dependencies/optional/jizura', 'dependencies/optional/vocal-expression',
    'dependencies/runtimes/ort-webgpu',
)

CACHE_NAMES = (
    'numba', 'browser-temp', 'v2m-temp', 'component-probe', 'qwen-runtime',
    'export-app', 'video-mixdown', 'video-preview',
    'chorus-cas', 'v3', 'pymss-plugins', 'features', 'style-region-drafts',
)
_CACHE_LABELS = {
    'numba': '算法加速临时缓存',
    'browser-temp': '内置浏览器临时文件',
    'v2m-temp': '扒谱临时中间文件',
    'component-probe': '组件检查临时文件',
    'qwen-runtime': '歌词识别运行缓存',
    'export-app': '工程导出临时文件',
    'video-mixdown': '视频合成临时文件',
    'video-preview': '视频 5 秒试看缓存',
    'chorus-cas': '真人人声修音音高与音频缓存',
    'v3': '混音解码临时缓存',
    'pymss-plugins': '人声分离插件缓存',
    'features': '虚拟歌手调教特征缓存',
    'style-region-drafts': '虚拟歌手调教分段草稿缓存',
}


def require_free_space(target_path, required_bytes: int, label: str = '当前操作') -> int:
    """Verify sufficient free space on the target volume before heavy writes."""
    if required_bytes <= 0:
        return 0
    candidate = Path(target_path).expanduser()
    for probe in (candidate, *candidate.parents):
        try:
            if probe.exists():
                free = shutil.disk_usage(probe).free
                if free < required_bytes:
                    raise OSError(
                        errno.ENOSPC,
                        f'{label}所需可用空间不足（需要约 {format_size(required_bytes)}，当前仅剩 {format_size(free)}）。'
                        '请前往「设置 → 下载与存储」清理临时缓存，或更换剩余空间充足的输出目录。',
                    )
                return free
        except FileNotFoundError:
            continue
    return 0


def publication_candidates(references=None, *, check=None):
    """Offer only unreferenced, unedited generated bundles, never finished media."""
    data_root = effective_data_root(ROOT)
    parent=data_root/'publish-packages'
    if not parent.is_dir() or parent.is_symlink() or parent.is_junction(): return []
    protected=[]
    def protect(value):
        if isinstance(value,str) and value.strip():
            try: protected.append(app_path(value))
            except (OSError,ValueError): pass
    settings=read_json(data_root/'publish-ui.json')
    for key in ('bundle','video','job'): protect(settings.get(key))
    inputs=settings.get('inputs',{})
    if isinstance(inputs,dict):
        for key in ('video','cover_file','job'): protect(inputs.get(key))
    for platform in ('bilibili','xiaohongshu'):
        active=read_json(data_root/'cache/publish-browser'/platform/'active.json')
        for key in ('bundle','control_bundle'): protect(active.get(key))
    bundles=[]
    for bundle in parent.iterdir():
        if not bundle.is_dir() or bundle.is_symlink() or bundle.is_junction(): continue
        data=read_json(bundle/'manifest.json')
        protect(data.get('source_job'))
        for field,key in (('video','path'),('cover','source')):
            value=data.get(field,{})
            if isinstance(value,dict): protect(value.get(key))
        bundles.append(bundle)
    rows=[]
    if references is None:
        from vwa.state.task_contract import protected_references
        references = protected_references(job_directories(check=check), check=check)
    protected.extend(path for path, _, _ in references)
    for bundle in bundles:
        if check is not None and check():
            raise InterruptedError('Storage scan cancelled')
        if any(path.is_relative_to(bundle.resolve()) for path in protected): continue
        inventory=read_json(bundle/'cleanup-inventory.json')
        entries=inventory.get('entries')
        if (inventory.get('version')!=1 or inventory.get('kind')!='publication-generated'
                or not isinstance(entries,list) or not 1<=len(entries)<=32): continue
        try:
            checked_tree(bundle,parent)
            names=[]
            for entry in entries:
                name=entry['file']
                if (not isinstance(name,str) or Path(name).name!=name or name in ('.','..','cleanup-inventory.json')
                        or Path(name).suffix.lower() not in ('.jpg','.jpeg','.png','.webp','.json','.txt')):
                    raise ValueError('Invalid generated publication file')
                names.append(name)
                path=bundle/name
                if path.stat().st_size!=entry['bytes'] or file_hash(path, check=check)!=entry['sha256']:
                    raise ValueError('Publication files were edited')
            if (len(names)!=len(set(names)) or 'manifest.json' not in names
                    or {path.name for path in bundle.iterdir()}!=set(names)|{'cleanup-inventory.json'}): continue
        except InterruptedError:
            raise
        except (OSError,ValueError,KeyError,TypeError): continue
        rows.append({'kind':'publication','title':'未使用的发布资料 · '+bundle.name,'path':bundle,'bytes':size(bundle, check=check)})
    return rows


def candidates(include_protected=False, *, jobs=None, check=None):
    data_root = effective_data_root(ROOT)
    comp_root = effective_components_root(ROOT)
    rows = []
    jobs = job_directories(check=check) if jobs is None else jobs
    if check is not None and check():
        raise InterruptedError('Storage scan cancelled')
    from vwa.state.task_contract import protected_references
    references = protected_references(jobs, check=check)
    for name in CACHE_NAMES:
        path = data_root/'cache'/name
        if path.exists():
            label = _CACHE_LABELS.get(name, '运行缓存 · ' + name)
            rows.append({'kind': 'cache', 'title': label, 'path': path, 'bytes': size(path, check=check)})
    task_idx = data_root / 'cache/tasks-index.sqlite3'
    if task_idx.is_file() and not task_idx.is_symlink():
        rows.append({'kind': 'cache', 'title': '任务列表索引缓存（删除后自动重建）', 'path': task_idx, 'bytes': size(task_idx, check=check)})
    update = data_root/'cache/updates'
    if update.exists():
        pending_file = update / 'pending.json'
        if not pending_file.exists():
            rows.append({'kind': 'cache', 'title': '未使用的更新下载', 'path': update, 'bytes': size(update, check=check)})
        else:
            keep_stage = None
            try:
                rec = json.loads(pending_file.read_text(encoding='utf-8-sig'))
                if isinstance(rec, dict) and isinstance(rec.get('plan'), str):
                    keep_stage = Path(rec['plan']).resolve().parent
            except (OSError, ValueError, TypeError):
                keep_stage = None
            for child in sorted(update.iterdir()):
                if (child.is_dir() and not child.is_symlink() and not child.is_junction()
                        and child.name.startswith(('stage-', 'runtime-stage-', 'patch-stage-'))
                        and (keep_stage is None or child.resolve() != keep_stage)):
                    rows.append({'kind': 'cache', 'title': '过期更新暂存 · ' + child.name, 'path': child, 'bytes': size(child, check=check)})
    for rel in _COMPONENT_CACHES:
        downloads = comp_root / rel / 'downloads'
        title = '实验性 ONNX 组件下载缓存' if rel.endswith('bs-roformer-onnx') else '组件安装下载缓存'
        if downloads.exists() and not locked(downloads.parent):
            rows.append({'kind': 'component', 'title': title, 'path': downloads, 'bytes': size(downloads, check=check)})
    downloads = data_root / 'cache/feature-downloads'
    if downloads.exists() and not any(locked(p) for p in downloads.iterdir() if p.is_dir()):
        rows.append({'kind':'component','title':'语言模型下载缓存','path':downloads,'bytes':size(downloads, check=check)})
    for job in jobs:
        temp = job/'temp'
        if temp.exists() and not locked(job):
            rows.append({'kind': 'temp', 'title': '任务临时文件 · '+job.name, 'path': temp, 'bytes': size(temp, check=check)})
    rows.extend(publication_candidates(references, check=check))
    preview=data_root/'cache/publish-preview.jpg'
    if preview.is_file():
        settings=read_json(data_root/'publish-ui.json');inputs=settings.get('inputs',{})
        chosen=inputs.get('cover_file') if isinstance(inputs,dict) else None
        if not chosen or app_path(chosen)!=preview.resolve():
            rows.append({'kind':'cache','title':'发布封面预览','path':preview,'bytes':size(preview, check=check)})
    for name in ('test-results', 'test-numba-cache'):
        path = data_root/'work'/name
        if path.is_dir() and not path.is_symlink() and not path.is_junction():
            rows.append({'kind':'cache','title':'临时运行缓存 · '+name,'path':path,'bytes':size(path, check=check)})
    # A custom output directory can be placed anywhere. Never offer a cache
    # ancestor of a registered task for recursive cleanup.
    result = []
    for row in rows:
        target = row['path'].resolve()
        reason = next(('任务目录仍在使用此位置' for job in jobs if job.is_relative_to(target)), None)
        for path, owner, role in references:
            if path == target or path.is_relative_to(target) or target.is_relative_to(path):
                reason = f'任务 {owner.name} 仍引用此位置（{role}）'
                break
        if reason:
            if include_protected: result.append({**row, 'protected': reason})
        else:
            result.append(row)
    return result


def require_idle(*, jobs=None):
    data_root = effective_data_root(ROOT)
    comp_root = effective_components_root(ROOT)
    previews=data_root/'cache/video-preview'
    if previews.is_dir() and any(locked(path) for path in previews.iterdir() if path.is_dir()):
        raise ValueError('视频预览仍在读取素材，请停止预览后再清理缓存。')
    renders=data_root/'cache/video-mixdown'
    if renders.is_dir() and any(locked(path) for path in renders.iterdir() if path.is_dir()):
        raise ValueError('视频正在合成，请停止合成后再清理缓存。')
    if (any(locked(job) for job in (job_directories() if jobs is None else jobs))
            or any(locked(comp_root / rel) for rel in _COMPONENT_CACHES)):
        raise ValueError('仍有任务或模型组件在其他窗口中运行，请完成后再清理缓存。')
    downloads = data_root / 'cache/feature-downloads'
    if downloads.exists() and any(locked(p) for p in downloads.iterdir() if p.is_dir()):
        raise ValueError('仍有语言模型在下载，请完成后再清理缓存。')
    profiles = data_root / 'cache/publish-browser'
    if any(locked(profiles / platform) for platform in ('bilibili','xiaohongshu')):
        raise ValueError('上传或登录窗口仍在使用缓存，请关闭这些窗口后再清理。')


def _target_locked(row, *, data_root: Path, comp_root: Path) -> bool:
    """Scope lock checks strictly to the target cache entry instead of blocking globally."""
    target = row['path'].resolve()
    kind = row.get('kind')
    if kind == 'temp':
        return locked(target.parent)
    if kind == 'component':
        feat_dir = (data_root / 'cache/feature-downloads').resolve()
        if target == feat_dir:
            return target.is_dir() and any(locked(p) for p in target.iterdir() if p.is_dir())
        return locked(target.parent)
    if kind == 'cache':
        previews = (data_root / 'cache/video-preview').resolve()
        if target == previews or target.is_relative_to(previews):
            return previews.is_dir() and any(locked(p) for p in previews.iterdir() if p.is_dir())
        renders = (data_root / 'cache/video-mixdown').resolve()
        if target == renders or target.is_relative_to(renders):
            return renders.is_dir() and any(locked(p) for p in renders.iterdir() if p.is_dir())
        updates = (data_root / 'cache/updates').resolve()
        if target == updates or target.is_relative_to(updates):
            return locked(updates)
        if target == (data_root / 'cache/publish-preview.jpg').resolve():
            profiles = data_root / 'cache/publish-browser'
            return any(locked(profiles / platform) for platform in ('bilibili', 'xiaohongshu'))
    if kind == 'publication':
        profiles = data_root / 'cache/publish-browser'
        return any(locked(profiles / platform) for platform in ('bilibili', 'xiaohongshu'))
    return False


def clean(paths, *, report: dict | None = None):
    data_root = effective_data_root(ROOT)
    comp_root = effective_components_root(ROOT)
    jobs = job_directories()
    allowed = {str(row['path'].resolve()): row for row in candidates(jobs=jobs)}
    checked = []
    skipped_locked = 0
    for value in paths:
        key = str(Path(value).resolve())
        if key not in allowed:
            raise ValueError('清理目标已变化或不属于可清理缓存，请重新扫描。')
        row = allowed[key]
        if _target_locked(row, data_root=data_root, comp_root=comp_root):
            skipped_locked += 1
            continue
        boundary = row['path'].parent
        checked_tree(row['path'], boundary)
        checked.append(row)
    count = 0
    for row in checked:
        if row['path'].is_dir(): rmtree_checked(row['path'])
        else: row['path'].unlink()
        count += row['bytes']
    if isinstance(report, dict):
        report['freed'] = count
        report['cleaned'] = len(checked)
        report['skipped_locked'] = skipped_locked
    return count
