"""Single shared isolated ``onnxruntime-webgpu 1.27.0`` runtime for all RoFormer ONNX models.

Installs once into ``dependencies/runtimes/ort-webgpu/current/packages`` (~26 MB wheel)
so Mel-Band RoFormer Duality+KARA2 and BS-RoFormer Karaoke FP16 share one WebGPU runtime
instead of extracting duplicate copies per model or per precision.
Runs only in isolated worker subprocesses so the main process's ``onnxruntime-directml``
stays completely unaffected.
"""
from __future__ import annotations

if __package__ in (None, ''):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from vwa.app import component_health
from vwa.app.common import COMPONENTS_ROOT, ROOT, SidecarBusy, atomic_json, exclusive_sidecar, file_hash, load_config
from vwa.app.optional_components import (
    cancelled,
    download,
    extract_wheel,
    remove_owned_tree,
    replace_verified_tree,
)
from vwa.preparation.download_sources import normalize_component_source, pinned_component_item

RUNTIME_ROOT = COMPONENTS_ROOT / 'dependencies/runtimes/ort-webgpu'
MANIFEST = ROOT / 'components/roformer-onnx.json'
if not MANIFEST.is_file() and (ROOT.parent / 'components/roformer-onnx.json').is_file():
    MANIFEST = ROOT.parent / 'components/roformer-onnx.json'

REQUIRED_FILES = (
    'packages/onnxruntime/__init__.py',
    'packages/onnxruntime/capi/onnxruntime_pybind11_state.pyd',
)
EXPECTED_VERSION = '1.27.0'
_NOT_READY = '共享 WebGPU 运行库（onnxruntime-webgpu）尚未安装，请在“模型与组件”中安装高质分离组件。'


def wheel_spec() -> dict:
    spec = json.loads(MANIFEST.read_text(encoding='utf-8'))
    item = spec.get('runtime_wheel')
    if not isinstance(item, dict) or not item.get('sha256') or type(item.get('bytes')) is not int:
        raise ValueError('roformer-onnx.json 缺少有效的 runtime_wheel 条目。')
    return item


def current(root=None) -> Path:
    return Path(RUNTIME_ROOT if root is None else root) / 'current'


def _metadata_check(directory: Path) -> dict:
    directory = Path(directory)
    if not directory.is_dir():
        raise FileNotFoundError('共享 WebGPU 运行库目录不存在。')
    receipt_path = directory / 'installed.json'
    if not receipt_path.is_file():
        raise ValueError('缺少 installed.json 收据。')
    receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
    if not isinstance(receipt, dict):
        raise ValueError('installed.json 格式无效。')
    spec = wheel_spec()
    if receipt.get('wheel_sha256') != spec['sha256']:
        raise ValueError('共享 WebGPU 运行库版本已更新，需要重新安装。')
    critical = receipt.get('critical_files')
    if not isinstance(critical, list) or not critical:
        raise ValueError('缺少关键运行库文件列表。')
    seen = set()
    for row in critical:
        rel = row.get('file') if isinstance(row, dict) else None
        size = row.get('bytes') if isinstance(row, dict) else None
        if not isinstance(rel, str) or type(size) is not int or size < 0 or '..' in rel or '\\' in rel:
            raise ValueError('关键文件收据格式无效。')
        target = directory / rel
        if not target.is_file() or target.stat().st_size != size:
            raise ValueError(f'运行库文件异常：{rel}')
        seen.add(rel)
    if not all(req in seen for req in REQUIRED_FILES):
        raise ValueError('共享 WebGPU 运行库不完整。')
    return {
        'ready': True,
        'source': 'shared',
        'packages_dir': str(directory / 'packages'),
        'probe': receipt.get('probe') if isinstance(receipt.get('probe'), dict) else {},
        'version': EXPECTED_VERSION,
    }


def legacy_packages(directory: Path) -> Path | None:
    if all((directory / name).is_file() for name in REQUIRED_FILES):
        return directory / 'packages'
    return None


def _legacy_fallback_packages() -> Path | None:
    """Reuse an already-installed legacy bs-roformer-onnx packages tree if shared runtime is absent."""
    legacy_root = COMPONENTS_ROOT / 'dependencies/optional/bs-roformer-onnx'
    for prec in ('fp16_10s', 'fp16'):
        pkg = legacy_packages(legacy_root / f'current-{prec}')
        if pkg is not None:
            return pkg
    return None


def status(root=None) -> dict:
    base = Path(RUNTIME_ROOT if root is None else root)
    try:
        return _metadata_check(base / 'current')
    except (OSError, ValueError, KeyError, TypeError):
        if root is None:
            legacy = _legacy_fallback_packages()
            if legacy is not None:
                return {
                    'ready': True,
                    'source': 'legacy_shared',
                    'packages_dir': str(legacy),
                    'probe': {},
                    'version': EXPECTED_VERSION,
                }
        return {'ready': False, 'source': 'missing', 'packages_dir': '', 'probe': {}, 'version': EXPECTED_VERSION}


def packages_dir(root=None) -> Path | None:
    st = status(root)
    if st['ready'] and st['packages_dir']:
        return Path(st['packages_dir'])
    return None


def require_ready(root=None) -> Path:
    pkg = packages_dir(root)
    if pkg is None:
        raise FileNotFoundError(_NOT_READY)
    return pkg


@contextmanager
def _runtime_lock(root: Path, *, install: bool = False):
    lock_path = component_health.component_lock_path(root)
    if install:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with exclusive_sidecar(lock_path):
            yield lock_path.parent
    except SidecarBusy:
        raise RuntimeError('共享 WebGPU 运行库正在安装或校验，请稍后重试。') from None


def probe(directory: str) -> None:
    """Subprocess probe verifying onnxruntime-webgpu==1.27.0 and WebGpuExecutionProvider."""
    target = Path(directory)
    sys.path.insert(0, str(target / 'packages'))
    import onnxruntime as ort

    providers = list(ort.get_available_providers())
    if 'WebGpuExecutionProvider' not in providers:
        raise RuntimeError(f'共享运行库缺少 WebGpuExecutionProvider：{providers}')
    result = {
        'onnxruntime': str(getattr(ort, '__version__', '')),
        'providers': providers,
        'webgpu_available': True,
    }
    print('ORT_WEBGPU_PROBE=' + json.dumps(result, ensure_ascii=False), flush=True)


def install(progress=print, check=None, root=None, *, force: bool = False, source: str = 'auto') -> dict:
    root = Path(RUNTIME_ROOT if root is None else root)
    source = normalize_component_source(source)
    if sys.version_info[:2] != (3, 12) or sys.maxsize < 2**32 or sys.platform != 'win32':
        raise RuntimeError('WebGPU 运行库需要助手自带的 Windows x64 Python 3.12。')
    with _runtime_lock(root, install=True) as owned:
        if not force:
            try:
                st = _metadata_check(owned / 'current')
                if st['ready']:
                    progress(1, 1, '共享 WebGPU 运行库已就绪')
                    return st
            except (OSError, ValueError, KeyError, TypeError):
                pass
        item = wheel_spec()
        from vwa.app.optional_components import cached_download_bytes
        reusable = cached_download_bytes(owned / 'downloads', (item,))
        needed = max(item['bytes'] * 4 + 256 * 1024**2 - reusable, 64 * 1024**2)
        if shutil.disk_usage(owned).free < needed:
            raise OSError(f'安装共享 WebGPU 运行库需要至少 {needed / 10**6:.0f} MB 磁盘空间。')
        stage = owned / 'staging'
        backup = owned / 'previous'
        destination = owned / 'current'
        remove_owned_tree(stage, owned)
        stage.mkdir(parents=True, exist_ok=True)
        download_path = download(pinned_component_item(item), owned / 'downloads', progress, check, source=source)
        try:
            cancelled(check)
            progress(item['bytes'], item['bytes'], '正在解压共享 WebGPU 运行库')
            extract_wheel(download_path, stage / 'packages', check)
            cancelled(check)
            progress(item['bytes'], item['bytes'], '正在验证 WebGPU 运行库')
            from vwa.app.process_control import assign_process_job, terminate_tree

            env = dict(os.environ, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
            process = subprocess.Popen(
                [load_config()['python'], '-B', '-u', str(Path(__file__).resolve()), '--probe', str(stage)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
            assign_process_job(process)
            output = b''
            started = time.monotonic()
            try:
                while True:
                    try:
                        output, _ = process.communicate(timeout=0.5)
                        break
                    except subprocess.TimeoutExpired:
                        cancelled(check)
                        if time.monotonic() - started > 120:
                            raise TimeoutError('共享 WebGPU 运行库验证超时，请重试。')
            finally:
                if process.poll() is None:
                    terminate_tree(process)
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
            text = output.decode('utf-8', errors='replace')
            if process.returncode or 'ORT_WEBGPU_PROBE=' not in text:
                raise RuntimeError('共享 WebGPU 运行库验证失败：\n' + text[-2000:])
            probed = json.loads(
                next(line.split('=', 1)[1] for line in text.splitlines() if line.startswith('ORT_WEBGPU_PROBE='))
            )
            if probed.get('onnxruntime') != EXPECTED_VERSION:
                raise ValueError('共享 onnxruntime-webgpu 版本与清单不匹配。')
            critical = []
            for rel in REQUIRED_FILES:
                p = stage / rel
                critical.append({'file': rel, 'bytes': p.stat().st_size, 'sha256': file_hash(p)})
            for dll in sorted((stage / 'packages/onnxruntime/capi').glob('*.dll')):
                rel = dll.relative_to(stage).as_posix()
                critical.append({'file': rel, 'bytes': dll.stat().st_size, 'sha256': file_hash(dll)})
            atomic_json(stage / 'installed.json', {
                'wheel_sha256': item['sha256'],
                'version': EXPECTED_VERSION,
                'probe': probed,
                'critical_files': critical,
            })
            replace_verified_tree(
                stage,
                destination,
                backup,
                owned,
                lambda d: _metadata_check(d)['ready'],
            )
            download_path.unlink(missing_ok=True)
            remove_owned_tree(owned / 'downloads', owned)
            progress(item['bytes'], item['bytes'], '共享 WebGPU 运行库安装完成')
            return status(owned)
        finally:
            remove_owned_tree(stage, owned)


def full_verify(root=None, progress=None, check=None) -> dict:
    base = Path(RUNTIME_ROOT if root is None else root)
    directory = base / 'current'
    callback = progress if callable(progress) else (lambda _d, _t, _m: None)
    try:
        _metadata_check(directory)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {
            'component': 'ort-webgpu',
            'level': 'full',
            'verified': False,
            'state': 'corrupt',
            'errors': [{'path': str(directory), 'message': str(exc)}],
            'corrupted': [],
        }
    receipt = json.loads((directory / 'installed.json').read_text(encoding='utf-8'))
    targets = receipt.get('critical_files', ())
    total = sum(max(0, int(r.get('bytes', 0))) for r in targets)
    done = 0
    corrupted = []
    for row in targets:
        if check and check():
            return {'component': 'ort-webgpu', 'level': 'full', 'verified': False, 'state': 'cancelled'}
        path = directory / row['file']
        callback(done, total, f"正在校验 {Path(row['file']).name}")
        if not path.is_file() or file_hash(path, check=check) != row.get('sha256'):
            corrupted.append({'path': row['file'], 'message': 'SHA-256 校验不匹配。'})
        done += max(0, int(row.get('bytes', 0)))
    callback(total, total, '共享 WebGPU 运行库校验完成')
    ok = not corrupted
    return {
        'component': 'ort-webgpu',
        'level': 'full',
        'verified': ok,
        'state': 'verified' if ok else 'corrupt',
        'errors': [],
        'corrupted': corrupted,
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--probe')
    parser.add_argument('--install', action='store_true')
    parser.add_argument('--verify', action='store_true')
    args = parser.parse_args()
    if args.probe:
        probe(args.probe)
    elif args.verify:
        print(json.dumps(full_verify(), ensure_ascii=False, indent=2))
    elif args.install:
        install()
