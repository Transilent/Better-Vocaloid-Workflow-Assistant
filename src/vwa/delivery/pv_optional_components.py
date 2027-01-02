"""Managed optional PV components: pv_jianying (pyJianYingDraft) and pv_midivisualizer (MIDIVisualizer)."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import shutil
from typing import Any
import zipfile

from vwa.app import component_health
from vwa.app.common import (
    COMPONENTS_ROOT, ROOT, SidecarBusy, atomic_json, exclusive_sidecar, file_hash, load_config,
)
from vwa.app.optional_components import (
    cancelled as check_cancelled,
    download as download_optional_file,
    remove_owned_tree,
    replace_verified_tree,
)
from vwa.preparation.download_sources import normalize_component_source, pinned_component_item

_MS_BASE = (
    'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/'
    'c9e6a2a4325e0c940a7a7f7721df3da52bec4273/components'
)

JIANYING_COMPONENT = COMPONENTS_ROOT / 'dependencies' / 'optional' / 'pv_jianying'
MIDIVISUALIZER_COMPONENT = COMPONENTS_ROOT / 'dependencies' / 'optional' / 'midivisualizer'

JIANYING_SPEC: dict[str, Any] = {
    'id': 'pv_jianying',
    'version': '0.3.1',
    'name': 'pv-jianying-0.3.1-cp312-win_amd64.zip',
    'bytes': 13266237,
    'sha256': 'f77fec03642db95508230ad4c64f8cd83342300aa66b483e7981789f2b604367',
    'url': (
        f'{_MS_BASE}/pv-jianying/'
        'f77fec03642db95508230ad4c64f8cd83342300aa66b483e7981789f2b604367/'
        'pv-jianying-0.3.1-cp312-win_amd64.zip'
    ),
    'mirrors': [
        {
            'id': 'modelscope',
            'url': (
                f'{_MS_BASE}/pv-jianying/'
                'f77fec03642db95508230ad4c64f8cd83342300aa66b483e7981789f2b604367/'
                'pv-jianying-0.3.1-cp312-win_amd64.zip'
            ),
            'priority': 1,
            'region': 'cn',
        },
    ],
}

MIDIVISUALIZER_SPEC: dict[str, Any] = {
    'id': 'pv_midivisualizer',
    'version': '7.3',
    'name': 'MIDIVisualizer-windows-64bits.zip',
    'bytes': 7577151,
    'sha256': '4c339263bf004a7ef766a0957c94835daea05cba5fb83d6907a380bf7c59c078',
    'url': (
        f'{_MS_BASE}/pv-midivisualizer/'
        '4c339263bf004a7ef766a0957c94835daea05cba5fb83d6907a380bf7c59c078/'
        'MIDIVisualizer-windows-64bits.zip'
    ),
    'mirrors': [
        {
            'id': 'modelscope',
            'url': (
                f'{_MS_BASE}/pv-midivisualizer/'
                '4c339263bf004a7ef766a0957c94835daea05cba5fb83d6907a380bf7c59c078/'
                'MIDIVisualizer-windows-64bits.zip'
            ),
            'priority': 1,
            'region': 'cn',
        },
        {
            'id': 'github-release',
            'url': 'https://github.com/kosua20/MIDIVisualizer/releases/download/v7.3/MIDIVisualizer-windows-64bits.zip',
            'priority': 5,
            'region': 'global',
        },
    ],
}

_DEFS: dict[str, dict[str, Any]] = {
    'pv_jianying': {
        'spec': JIANYING_SPEC,
        'rel': Path('dependencies/optional/pv_jianying'),
        'title': '剪映草稿导出（pyJianYingDraft）',
        'required': ('site-packages/pyJianYingDraft/__init__.py', 'VERSION', 'THIRD_PARTY_LICENSES.txt'),
    },
    'pv_midivisualizer': {
        'spec': MIDIVISUALIZER_SPEC,
        'rel': Path('dependencies/optional/midivisualizer'),
        'title': '3D 钢琴瀑布流（MIDIVisualizer）',
        'required': ('MIDIVisualizer.exe',),
    },
}


def _meta(component_id: str) -> dict[str, Any]:
    if component_id not in _DEFS:
        raise ValueError(f'Unknown optional PV component: {component_id}')
    return _DEFS[component_id]


def spec_for(component_id: str) -> dict[str, Any]:
    return _meta(component_id)['spec']


def component_root(component_id: str, root: Path | str | None = None) -> Path:
    rel = _meta(component_id)['rel']
    if root is not None:
        return Path(root).resolve() / rel
    return (COMPONENTS_ROOT / rel).resolve()


def _candidate_dirs(component_id: str, root: Path | str | None = None) -> tuple[Path, ...]:
    rel = _meta(component_id)['rel']
    if root is not None:
        base = Path(root).resolve()
        return tuple(dict.fromkeys((base / rel / 'current', base / 'current', base)))
    primary = (COMPONENTS_ROOT / rel / 'current').resolve()
    legacy = (Path(ROOT) / rel / 'current').resolve()
    return (primary,) if primary == legacy else (primary, legacy)


def _dir_ready(component_id: str, target: Path) -> bool:
    return target.is_dir() and all((target / name).is_file() for name in _meta(component_id)['required'])


def resolve_ready_dir(component_id: str, root: Path | str | None = None) -> Path | None:
    for cand in _candidate_dirs(component_id, root):
        if _dir_ready(component_id, cand):
            return cand
    return None


def midivisualizer_exe(root: Path | str | None = None) -> Path | None:
    ready = resolve_ready_dir('pv_midivisualizer', root)
    if ready is None:
        return None
    exe = ready / 'MIDIVisualizer.exe'
    return exe if exe.is_file() else None


def _tree_bytes(target: Path) -> int:
    if not target.is_dir():
        return 0
    return sum(p.stat().st_size for p in target.rglob('*') if p.is_file())


def status(component_id: str, root: Path | str | None = None) -> dict[str, Any]:
    meta = _meta(component_id)
    spec = meta['spec']
    resolved = resolve_ready_dir(component_id, root)
    target = resolved if resolved is not None else component_root(component_id, root) / 'current'
    missing = [name for name in meta['required'] if not (target / name).is_file()]
    ready = not missing
    version = ''
    if (target / 'VERSION').is_file():
        try:
            version = (target / 'VERSION').read_text(encoding='utf-8').strip()
        except OSError:
            pass
    return {
        'id': spec['id'],
        'ready': ready,
        'version': version or (spec['version'] if ready else ''),
        'expected_version': spec['version'],
        'install_dir': str(target),
        'download_bytes': spec['bytes'],
        'installed_bytes': _tree_bytes(target) if ready else 0,
        'missing': missing,
    }


def catalog_matches(component_id: str, root: Path | str | None = None) -> bool:
    spec = spec_for(component_id)
    catalog = json.loads(((Path(root) if root else ROOT) / 'components/catalog.json').read_bytes())
    return (
        catalog['components'][spec['id']]['mirror_policy'] == 'dual_source_required'
        and spec['url'].endswith('/' + spec['name'])
        and spec['url'] == spec['mirrors'][0]['url']
        and any(
            all(row[key] == spec[key] for key in ('bytes', 'sha256', 'mirrors'))
            for row in catalog['component_mirrors']
        )
    )


def _safe_extract_zip(archive: Path, dest: Path) -> dict[str, str]:
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()
    hashes: dict[str, str] = {}
    with zipfile.ZipFile(archive, 'r') as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            rel = Path(info.filename)
            if rel.is_absolute() or '..' in rel.parts:
                raise ValueError(f'压缩包路径不安全：{info.filename}')
            out = (dest_resolved / rel).resolve()
            if not out.is_relative_to(dest_resolved):
                raise ValueError(f'压缩包路径越界：{info.filename}')
            out.parent.mkdir(parents=True, exist_ok=True)
            data = zf.read(info)
            out.write_bytes(data)
            hashes[rel.as_posix()] = hashlib.sha256(data).hexdigest()
    return hashes


@contextmanager
def component_lock(component_id: str, root: Path | str | None = None):
    meta = _meta(component_id)
    owned = Path(component_root(component_id) if root is None else root)
    lock_path = component_health.component_lock_path(owned)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with exclusive_sidecar(lock_path):
            yield owned
    except SidecarBusy:
        raise RuntimeError(f'{meta["title"]}正在安装、校验或卸载，请稍后重试。') from None


def full_verify(component_id: str, root: Path | str | None = None, progress=None, check=None) -> dict[str, Any]:
    meta = _meta(component_id)
    spec = meta['spec']
    callback = progress if callable(progress) else (lambda _d, _t, _m: None)
    target = resolve_ready_dir(component_id, root)
    if target is None:
        return {
            'component': spec['id'],
            'level': 'full',
            'verified': False,
            'state': 'corrupt',
            'errors': [{'path': spec['name'], 'message': f'缺少 {meta["title"]} 必需文件。'}],
            'corrupted': [],
        }
    manifest_files: dict[str, str] = {}
    meta_path = target / 'component.json'
    if meta_path.is_file():
        try:
            doc = json.loads(meta_path.read_text(encoding='utf-8-sig'))
            if isinstance(doc, dict) and isinstance(doc.get('files'), dict):
                manifest_files = {str(k): str(v) for k, v in doc['files'].items() if k and v}
        except (OSError, ValueError):
            manifest_files = {}
    check_list = list(manifest_files.items()) if manifest_files else [(name, '') for name in meta['required']]
    total = max(1, len(check_list))
    corrupted: list[dict[str, str]] = []
    checked = 0
    for rel, expected_sha in check_list:
        if check and check():
            return {'component': spec['id'], 'level': 'full', 'verified': False, 'state': 'cancelled'}
        path = target / rel
        if checked % 40 == 0 or checked + 1 == total:
            callback(checked, total, f'正在校验 {rel}')
        if not path.is_file():
            corrupted.append({'path': rel, 'message': '文件缺失。'})
        elif expected_sha and file_hash(path, check=check) != expected_sha.lower():
            corrupted.append({'path': rel, 'message': 'SHA-256 校验不匹配。'})
        checked += 1
    callback(total, total, f'{meta["title"]}校验完成')
    ok = not corrupted
    return {
        'component': spec['id'],
        'level': 'full',
        'verified': ok,
        'state': 'verified' if ok else 'corrupt',
        'checked_files': checked,
        'errors': [],
        'corrupted': corrupted,
    }


def install(
    component_id: str,
    progress=print,
    check=None,
    root: Path | str | None = None,
    *,
    force: bool = False,
    source: str = 'auto',
) -> dict[str, Any]:
    meta = _meta(component_id)
    spec = meta['spec']
    owned = Path(component_root(component_id) if root is None else root).resolve()
    route_source = normalize_component_source(source)
    callback = progress if callable(progress) else (lambda _d, _t, _m: None)
    with component_lock(component_id, owned):
        dest = owned / 'current'
        if not force and _dir_ready(component_id, dest):
            callback(spec['bytes'], spec['bytes'], f'{meta["title"]}已就绪')
            return status(component_id, root=owned)
        total = spec['bytes']
        owned.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(owned).free < total * 4 + 32 * 1024**2:
            raise OSError(f'磁盘空间不足，安装{meta["title"]}需要至少 {max(64, (total * 4) // 1048576 + 32)} MB 可用空间。')
        stage = owned / 'staging'
        backup = owned / 'previous'
        downloads_dir = owned / 'downloads'
        remove_owned_tree(stage, owned)
        stage.mkdir(parents=True, exist_ok=True)
        try:
            check_cancelled(check)
            dl_path = download_optional_file(
                pinned_component_item(spec),
                downloads_dir,
                callback,
                check,
                source=route_source,
            )
            check_cancelled(check)
            callback(total, total, f'正在校验{meta["title"]}压缩包…')
            if file_hash(dl_path, check=check) != spec['sha256'].lower():
                dl_path.unlink(missing_ok=True)
                raise ValueError(f'{meta["title"]}文件校验失败，请切换下载源重试。')
            callback(total, total, f'正在安装{meta["title"]}…')
            extracted_hashes = _safe_extract_zip(dl_path, stage)
            if not _dir_ready(component_id, stage):
                raise ValueError(f'{meta["title"]}压缩包缺少必需文件。')
            atomic_json(stage / 'component.json', {
                'id': spec['id'],
                'version': spec['version'],
                'bytes': spec['bytes'],
                'sha256': spec['sha256'],
                'files': extracted_hashes,
            })
            replace_verified_tree(stage, dest, backup, owned, lambda d: _dir_ready(component_id, d))
            dl_path.unlink(missing_ok=True)
            remove_owned_tree(downloads_dir, owned)
            callback(total, total, f'{meta["title"]}安装完成')
        finally:
            remove_owned_tree(stage, owned)
    return status(component_id, root=owned)


def install_with_progress(
    component_id: str,
    *,
    root: Path | str | None = None,
    source: str | None = None,
    progress=None,
    cancel=None,
    force: bool = False,
) -> dict[str, Any]:
    meta = _meta(component_id)
    spec = meta['spec']
    cfg = load_config(resolve_paths=False)
    route_source = normalize_component_source(source or cfg.get('download_source', 'auto'))
    owned = component_root(component_id, root)

    def _cb(done: int, total: int, message: str = '') -> None:
        if cancel and cancel():
            raise InterruptedError(f'已取消下载{meta["title"]}。')
        if progress:
            phase = 'install' if message.startswith('正在安装') else ('verify' if message.startswith('正在校验') else 'download')
            progress({
                'phase': phase,
                'message': message or f'正在下载{meta["title"]}…',
                'done': done,
                'total': total or spec['bytes'],
                'unit': 'bytes',
            })

    install(component_id, progress=_cb, check=cancel, root=owned, force=force, source=route_source)
    return status(component_id, root=root)
