"""Required WORLD development and runtime component with a verified repair path."""
import importlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys

from vwa.app.common import COMPONENTS_ROOT, ROOT, atomic_json, file_hash

LOADER_VERSION = 1  # Bump when expression_component loading/feature extraction behavior changes.

SPEC = {
    'name': 'pyworld-0.3.5-cp312-cp312-win_amd64.whl',
    'url': 'https://files.pythonhosted.org/packages/b6/29/9c9c0dad7575faea3dbc3cbc8b69e0365b35912332068afd79a2b93d822d/pyworld-0.3.5-cp312-cp312-win_amd64.whl',
    'sha256': '59b48961c2ac34fb01efeb1a77d3eda69c41b676858cbc3a82dfb7602c0c762b',
    'bytes': 222700,
}
COMPONENT = COMPONENTS_ROOT / 'dependencies/optional/vocal-expression'
REPAIR_GUIDANCE = 'WORLD 分析器尚未就绪，请在“模型与组件”下载安装或修复。'


def _inspect(directory, *, verify=False):
    directory = Path(directory)
    receipt = json.loads((directory / 'installed.json').read_text(encoding='utf-8'))
    files = receipt['files']
    if receipt['wheel_sha256'] != SPEC['sha256'] or not files:
        raise ValueError('Component version mismatch')
    resolved_directory = directory.resolve()
    for row in files:
        path = directory / row['file']
        if (not path.resolve().is_relative_to(resolved_directory)
                or not path.is_file()
                or path.stat().st_size != row['bytes']
                or (verify and file_hash(path) != row['sha256'])):
            raise ValueError('Component checksum mismatch')
    return {'ready': True, 'bytes': sum(row['bytes'] for row in files), 'version': '0.3.5'}


def _bundled(root):
    try:
        module = importlib.import_module('pyworld')
        path = Path(module.__file__).resolve()
        if not path.is_relative_to(Path(root).resolve()):
            return module
    except (ImportError, OSError, TypeError, AttributeError, ValueError):
        return None


def status(root=None, *, verify=False):
    explicit_root = root is not None
    root = Path(COMPONENT if root is None else root)
    # Tier 0 built-in priority: prefer pyworld bundled in base Python when using default root.
    if not explicit_root:
        if verify:
            module = _bundled(root)
            origin = getattr(module, '__file__', None)
        else:
            try:
                spec = importlib.util.find_spec('pyworld')
                origin = spec.origin if spec is not None else None
            except (ImportError, OSError, ValueError):
                origin = None
        if origin:
            path = Path(origin).resolve()
            if not path.is_relative_to(root.resolve()):
                return {'ready': True, 'bytes': 0, 'version': '0.3.5',
                        'source': 'bundled', 'path': str(path.parent)}
    try:
        result = _inspect(root / 'current', verify=verify)
        if verify:
            packages = root / 'current/packages'
            script = (
                'import sys; from pathlib import Path; '
                'sys.path.insert(0, sys.argv[1]); import pyworld; '
                'assert Path(pyworld.__file__).resolve().is_relative_to(Path(sys.argv[1]).resolve())'
            )
            probe = subprocess.run(
                [sys.executable, '-B', '-c', script, str(packages)],
                capture_output=True, timeout=30, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
            if probe.returncode:
                raise ValueError('WORLD runtime import failed')
        return {**result, 'source': 'installed'}
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        if verify:
            module = _bundled(root)
            origin = getattr(module, '__file__', None)
        else:
            try:
                spec = importlib.util.find_spec('pyworld')
                origin = spec.origin if spec is not None else None
            except (ImportError, OSError, ValueError):
                origin = None
        if origin:
            path = Path(origin).resolve()
            if not path.is_relative_to(root.resolve()):
                return {'ready': True, 'bytes': 0, 'version': '0.3.5',
                        'source': 'bundled', 'path': str(path.parent)}
        return {'ready': False, 'bytes': 0, 'version': '0.3.5', 'source': 'missing'}


def _tree_ready(directory):
    try:
        return _inspect(directory, verify=True)['ready']
    except (OSError, ValueError, KeyError, TypeError):
        return False


def verify(root=None):
    """Verify the installed receipt or the availability of the bundled runtime."""
    return status(root, verify=True)['ready']


def load():
    state = status(COMPONENT, verify=True)
    if state['source'] == 'installed':
        packages = str(COMPONENT / 'current/packages')
        if packages not in sys.path:
            sys.path.insert(0, packages)
        try:
            return importlib.import_module('pyworld')
        except (ImportError, OSError) as error:
            raise RuntimeError(REPAIR_GUIDANCE) from error
    if state['source'] == 'bundled':
        return importlib.import_module('pyworld')
    raise FileNotFoundError(REPAIR_GUIDANCE)


def install(progress=lambda *args: None, check=None, source='auto', root=COMPONENT):
    from vwa.app.optional_components import (download, extract_wheel, remove_owned_tree, cancelled,
                                     recover_verified_previous, replace_verified_tree)
    from vwa.app.process_control import job_lock
    if sys.version_info[:2] != (3, 12) or sys.platform != 'win32' or sys.maxsize < 2**32:
        raise RuntimeError('WORLD 组件需要助手自带的 Windows x64 Python 3.12。')
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    with job_lock(root):
        recover_verified_previous(root, _tree_ready)
        installed = status(root, verify=True)
        if installed['ready']:
            progress(1, 1, '参考音色组件已就绪')
            return installed
        if shutil.disk_usage(root).free < 16 * 1024**2:
            raise OSError('安装 WORLD 组件需要至少 16 MiB 磁盘空间。')
        stage, destination, backup = root / 'staging', root / 'current', root / 'previous'
        remove_owned_tree(stage, root)
        archive = download(SPEC, root / 'downloads', progress, check, source=source)
        try:
            extract_wheel(archive, stage / 'packages', check)
            shutil.copy2(ROOT / 'components/world-LICENSE.txt', stage / 'WORLD-LICENSE.txt')
            cancelled(check)
            # Test the native ABI in a child; no loaded DLL locks the install folder.
            code = "import sys;sys.path.insert(0,sys.argv[1]);import numpy as n,pyworld as p;x=n.sin(n.arange(4800)*2*n.pi*220/24000);f,t=p.dio(x,24000);assert n.isfinite(p.d4c(x,f,t,24000)).all()"
            probe = subprocess.run([sys.executable, '-B', '-c', code, str(stage / 'packages')],
                                   capture_output=True, timeout=30,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            if probe.returncode:
                raise RuntimeError('WORLD 组件运行验证失败：' + probe.stderr.decode('utf-8', errors='replace')[-1000:])
            files = [{'file': path.relative_to(stage).as_posix(), 'bytes': path.stat().st_size, 'sha256': file_hash(path)}
                     for path in sorted(stage.rglob('*')) if path.is_file() and '__pycache__' not in path.parts]
            atomic_json(stage / 'installed.json', {'wheel_sha256': SPEC['sha256'], 'files': files})
            cancelled(check)
            replace_verified_tree(stage, destination, backup, root, _tree_ready)
            # The verified installed payload is sufficient; do not retain a second copy.
            archive.unlink(missing_ok=True)
            progress(1, 1, '参考音色组件已就绪')
            return status(root)
        finally:
            remove_owned_tree(stage, root)


if __name__ == '__main__':
    print(json.dumps(install(lambda done, total, message: print(message, flush=True)), ensure_ascii=False))
