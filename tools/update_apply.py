"""Standalone update transaction, executed only after the desktop exits."""
import argparse
import ctypes
import hashlib
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from urllib.parse import quote, urlsplit
import zipfile

ROOT_FILES = {
    'LICENSE',
    'README.md',
    'README.zh-CN.md',
    'Start-Quick.bat',
    'THIRD_PARTY_NOTICES.md',
    'THIRD_PARTY_NOTICES.zh-CN.md',
    'VWA.exe',
    'components/catalog.json',
    'components/miniaudio-LICENSE.txt',
    'components/native-audio/chorus-pitch.json',
    'components/native-audio/mixdown-core.json',
    'components/native-audio/native-audio.json',
    'components/native-audio/vwa_chorus_pitch.dll',
    'components/native-audio/vwa_mixdown_core.dll',
    'components/native-audio/vwa_native_output.dll',
    'components/roformer-onnx.json',
    'components/roformer.json',
    'components/runtime-features.json',
    'components/signalsmith-stretch-LICENSE.txt',
    'components/swift-f0/LICENSE',
    'components/swift-f0/model.onnx',
    'components/swift-f0/swift-f0.json',
    'components/world-LICENSE.txt',
    'docs/AgentMCP.zh-CN.md',
    'docs/DownloadSources.en.md',
    'docs/DownloadSources.zh-CN.md',
    'docs/InterfaceLanguages.en.md',
    'docs/InterfaceLanguages.zh-CN.md',
    'docs/MixdownArchitecture.zh-CN.md',
    'docs/PresetLibrary.en.md',
    'docs/PresetLibrary.zh-CN.md',
    'docs/QuickStart.zh-CN.md',
    'docs/ROADMAP.md',
    'docs/RealtimeAudition.zh-CN.md',
    'docs/SimpleMixingComponent.en.md',
    'docs/SimpleMixingComponent.zh-CN.md',
    'docs/StartupExperience.zh-CN.md',
    'docs/TuningPresets.zh-CN.md',
    'docs/UserGuide.zh-CN.md',
    'docs/examples/presets/mixdown.vwa-preset.json',
    'docs/examples/presets/preparation.vwa-preset.json',
    'docs/examples/presets/style_recipe.vwa-preset.json',
    'docs/examples/presets/tuning.vwa-preset.json',
    'packaging/agent-mcp.example.json',
    'packaging/migration-rules.json',
    'packaging/pack-policy.json',
    'packaging/preset.schema.json',
    'packaging/release-signing-keys.json',
    'version.json',
}
TOOL_FILES = {
    'tools/Setup-AgentMCP.ps1',
    'tools/Start-Diagnostics.bat',
    'tools/set_device.py',
    'tools/update_apply.py',
}
RUNTIME_PATCH_NAME = 'VWA-Runtime-Patch.zip'
MAX_RUNTIME_PATCH_BYTES = 192 * 1024**2
MAX_PROGRAM_BYTES = 64 * 1024**2
MAX_QUICK_PROGRAM_FILES = 768
RUNTIME_PATCH_ALLOWED_PREFIXES = (
    'dependencies/export/',
    'dependencies/ffmpeg/',
    'components/native-audio/',
)
_QUICK_UI_RE = re.compile(r'^src/quick_ui/(?:core/)?[A-Za-z][A-Za-z0-9_]*(?:\.(?:frag|vert))?\.(?:qml|js|qsb)$')
_QUICK_STYLE_FILES = frozenset({
    'src/quick_ui/VwaTheme/qmldir', 'src/quick_ui/VwaTheme/VwaTheme.qml',
    'src/quick_ui/VwaControls/qmldir',
    *(f'src/quick_ui/VwaControls/{name}.qml' for name in (
        'ToolTip', 'Menu', 'MenuItem', 'MenuSeparator', 'Button', 'CheckBox',
        'ComboBox', 'Dialog', 'ScrollBar', 'ProgressBar', 'TextField', 'Slider',
    )),
})
_PACKAGED_PY_RE = re.compile(
    r'^src/(?:launch\.py|vwa/(?:__init__\.py|'
    r'(?:app|formats|state|analysis|preparation|tuning|chorus|mixdown|delivery|ui|mcp)/'
    r'(?:__init__|[a-z][a-z0-9_]*)\.py))$')
_ASSET_TOP_RE = re.compile(r'^assets/[A-Za-z0-9_.-]+\.(?:svg|ico|png)$')
_ASSET_I18N_RE = re.compile(r'^assets/i18n/(?:[a-z]{2}(?:-[A-Z]{2})?/)?[A-Za-z0-9_.-]+\.json$')
_REPLACE_RETRY_WINERRORS = frozenset({5, 32, 33})
_REPLACE_RETRY_DELAYS = (0.05, 0.1, 0.2, 0.4, 0.8, 1.6, 2.0, 2.0)
_PRESERVE_PENDING_PRE_SWAP_CODES = frozenset({
    'wait_exit_timeout',
    'installation_busy',
    'disk_space_insufficient',
    'helper_launch_failed',
})
_BUSY_WAIT_TIMEOUT_S = 5.0
_BUSY_WAIT_POLL_S = 0.2
QUICK_PROGRAM_REQUIRED = frozenset({
    'src/launch.py', 'src/vwa/__init__.py', 'src/vwa/app/launch.py',
    'src/vwa/ui/quick_app.py', 'src/vwa/ui/quick_runtime.py',
    'src/quick_ui/Main.qml', 'src/vwa/app/updater.py', 'tools/update_apply.py', 'version.json',
})
MIN_INPLACE_VERSION = (4, 0, 0)
FILE_ATTRIBUTE_HIDDEN = 0x2
FILE_ATTRIBUTE_NORMAL = 0x80


class SupersededUpdate(ValueError):
    """The staged target is already installed or older than the installed build."""

    error_code = 'target_not_newer'

    def __init__(self, message, *, installed_version=None):
        super().__init__(message)
        self.installed_version = installed_version


def launcher_parent_id():
    return os.environ.get('VWA_LAUNCHER_PID', '0')


class _ApplicationLock:
    def __init__(self, locks):
        self._locks = locks

    def unlock(self):
        for lock in reversed(self._locks): lock.unlock()

    def isLocked(self):
        return all(lock.isLocked() for lock in self._locks)

    def __getattr__(self, key):
        return getattr(self._locks[-1], key)

    def __del__(self):
        try:
            self.unlock()
        except RuntimeError:
            pass


def application_lock(root, *, lock_class):
    """Interlock canonical and released launchers without moving a live lock."""
    folder = _update_data(root) / 'cache'
    folder.mkdir(parents=True, exist_ok=True)
    held = []
    for name in ('VWA.lock',):
        lock = lock_class(str(folder / name))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            for previous in reversed(held): previous.unlock()
            return None
        held.append(lock)
    return _ApplicationLock(held)


def _file_attributes(path):
    if os.name != 'nt': return None
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetFileAttributesW.argtypes = (ctypes.c_wchar_p,)
    value = kernel.GetFileAttributesW(_native(path))
    if value == -1: raise ctypes.WinError(ctypes.get_last_error())
    return value


def _set_file_attributes(path, attributes):
    if os.name != 'nt' or attributes is None: return
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.SetFileAttributesW.argtypes = (ctypes.c_wchar_p, ctypes.c_ulong)
    if not kernel.SetFileAttributesW(_native(path), attributes):
        raise ctypes.WinError(ctypes.get_last_error())


def _native(path):
    value = os.path.abspath(os.fspath(path))
    if os.name != 'nt' or value.startswith('\\\\?\\'): return value
    return '\\\\?\\UNC\\' + value[2:] if value.startswith('\\\\') else '\\\\?\\' + value


def sha(path):
    h = hashlib.sha256()
    with open(_native(path), 'rb') as stream:
        for block in iter(lambda: stream.read(1024**2), b''):
            h.update(block)
    return h.hexdigest()


def _version_key(value):
    if not isinstance(value, str):
        raise ValueError('发布版本号无效。')
    match = re.fullmatch(r'v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?', value)
    if not match:
        raise ValueError('发布版本号无效。')
    core = tuple(int(number) for number in match.groups()[:3])
    suffix = match[4]
    return core + (1 if suffix is None else 0,
                   tuple((0, int(part)) if part.isdigit() else (1, part)
                         for part in (suffix or '').split('.')))


def require_inplace_versions(installed, target):
    if _version_key(installed)[:3] < MIN_INPLACE_VERSION or _version_key(target)[:3] < MIN_INPLACE_VERSION:
        raise ValueError('请通过 VWA 在线安装器或数据迁移器从旧版升级。')


def _is_managed_program_path(name: str) -> bool:
    return bool(name in ROOT_FILES | TOOL_FILES or _ASSET_TOP_RE.fullmatch(name)
                or _ASSET_I18N_RE.fullmatch(name) or name in _QUICK_STYLE_FILES or _QUICK_UI_RE.fullmatch(name)
                or _PACKAGED_PY_RE.fullmatch(name))


def validate_file(entry):
    name = entry['file']
    path = PurePosixPath(name)
    if path.is_absolute() or '..' in path.parts or '\\' in name or ':' in name:
        raise ValueError('更新文件路径无效。')
    if not _is_managed_program_path(name):
        raise ValueError('更新包试图修改程序文件以外的内容：' + name)
    if not isinstance(entry.get('bytes'), int) or not 0 <= entry['bytes'] <= 32 * 1024**2:
        raise ValueError('更新文件大小无效。')
    if not re.fullmatch(r'[a-f0-9]{64}', entry.get('sha256', '')):
        raise ValueError('更新文件校验信息无效。')


def _is_runtime_patch_dependency_path(name: str) -> bool:
    if name == 'dependencies/manifest.json':
        return True
    if not any(name.startswith(prefix) for prefix in RUNTIME_PATCH_ALLOWED_PREFIXES):
        return False
    parts = name.split('/')
    if any(not part or part in ('.', '..') or part.endswith((' ', '.')) or '\\' in part or ':' in part for part in parts):
        return False
    return True


def validate_runtime_patch_entry(entry):
    name = entry.get('file', '')
    if not isinstance(name, str) or not name:
        raise ValueError('运行库补丁文件路径无效。')
    path = PurePosixPath(name)
    if path.is_absolute() or '..' in path.parts or '\\' in name or ':' in name:
        raise ValueError('运行库补丁文件路径无效：' + name)
    if _is_runtime_patch_dependency_path(name):
        if type(entry.get('bytes')) is not int or not 0 <= entry['bytes'] <= 128 * 1024**2:
            raise ValueError('运行库补丁文件大小无效：' + name)
        if not re.fullmatch(r'[a-f0-9]{64}', entry.get('sha256', '')):
            raise ValueError('运行库补丁文件校验信息无效：' + name)
        return
    validate_file(entry)


def _replace_with_retry(source: Path, destination: Path, *, retries: int = 8) -> None:
    """Replace destination with bounded backoff for transient Windows AV/DLL handle locks."""
    total = max(1, int(retries))
    for attempt in range(total):
        try:
            source.replace(destination)
            return
        except OSError as exc:
            if attempt >= total - 1 or getattr(exc, 'winerror', None) not in _REPLACE_RETRY_WINERRORS:
                raise
            delay = _REPLACE_RETRY_DELAYS[min(attempt, len(_REPLACE_RETRY_DELAYS) - 1)]
            time.sleep(delay)


def _unlink_with_retry(path: Path, *, retries: int = 8, missing_ok: bool = False) -> None:
    """Remove a file with bounded backoff for transient Windows AV/sharing locks."""
    total = max(1, int(retries))
    for attempt in range(total):
        try:
            path.unlink(missing_ok=missing_ok)
            return
        except OSError as exc:
            if attempt >= total - 1 or getattr(exc, 'winerror', None) not in _REPLACE_RETRY_WINERRORS:
                raise
            delay = _REPLACE_RETRY_DELAYS[min(attempt, len(_REPLACE_RETRY_DELAYS) - 1)]
            time.sleep(delay)


def _is_link_reparse(path: Path, info) -> bool:
    """Reject symlinks and NTFS junctions while allowing OneDrive/CompactOS reparse points."""
    if path.is_symlink():
        return True
    tag = getattr(info, 'st_reparse_tag', None)
    if tag in (0xA000000C, 0xA0000003):
        return True
    if tag is not None:
        return False
    isjunction = getattr(os.path, 'isjunction', None)
    return bool((isjunction is not None and isjunction(path))
                or getattr(info, 'st_file_attributes', 0) & 1024)


def _wait_until_not_busy(root, *, timeout=_BUSY_WAIT_TIMEOUT_S, poll=_BUSY_WAIT_POLL_S):
    """Allow brief post-exit child/handle drain before failing with installation_busy."""
    reason = installation_busy(root)
    if not reason:
        return ''
    if timeout <= 0:
        return reason
    deadline = time.monotonic() + float(timeout)
    while reason and time.monotonic() < deadline:
        time.sleep(min(float(poll), max(0.02, deadline - time.monotonic())))
        reason = installation_busy(root)
    return reason


def desktop_identity(data):
    """Bind a Quick program update to its frontend and installed Qt version."""
    if isinstance(data, dict) and data.get('desktop_frontend') == 'quick':
        qt_version = data.get('qt_version')
        if not isinstance(qt_version, str) or not re.fullmatch(r'6\.\d+\.\d+', qt_version):
            raise ValueError('Quick 更新缺少有效的 Qt 版本。')
        return {'desktop_frontend': 'quick', 'qt_version': qt_version}
    return {}


def validate_quick_program(names):
    names = set(names)
    if not QUICK_PROGRAM_REQUIRED.issubset(names):
        raise ValueError('更新包缺少运行 VWA 所需的程序文件。')
    if any(name.startswith('runtime/') for name in names):
        raise ValueError('程序更新不能替换 Qt 运行库。')


def validate_destination(root, name):
    root = Path(root).resolve()
    path = root / name
    if not path.resolve().is_relative_to(root):
        raise ValueError('更新目标位于助手目录之外。')
    for candidate in (path, *path.parents):
        if candidate == root:
            break
        if candidate.exists() or candidate.is_symlink():
            info = candidate.lstat()
            if _is_link_reparse(candidate, info):
                raise ValueError('更新目标包含链接或重解析点。')
    return path


def _application_root():
    # restart_to_apply launches the staged helper with the trusted app as cwd.
    script = Path(__file__).resolve()
    return Path.cwd().resolve() if script.name == 'apply_helper.py' else script.parents[1]


def _update_layout(root):
    app = _application_root()
    if Path(root).resolve() != app or not (app / 'src/vwa/__init__.py').is_file():
        return None
    if str(app / 'src') not in sys.path:
        sys.path.insert(0, str(app / 'src'))
    from vwa import LAYOUT
    return LAYOUT if LAYOUT.app_root.resolve() == app else None


def _update_data(root):
    layout = _update_layout(root)
    return layout.data_root if layout else Path(root)


def _plan_root(plan_path):
    """Derive the installation from its staging location, never from JSON."""
    plan_path = Path(plan_path).absolute()
    stage, updates = plan_path.parent, plan_path.parent.parent
    if (plan_path.name != 'plan.json' or updates.name != 'updates' or updates.parent.name != 'cache'
            or not stage.name.startswith(('stage-', 'runtime-stage-', 'patch-stage-'))):
        raise ValueError('更新计划不属于助手的暂存目录。')
    root = updates.parent.parent.resolve()
    validate_destination(root, plan_path.relative_to(root).as_posix())
    app = _application_root()
    return app if _update_data(app).resolve() == root else root


def _read_plan(plan_path):
    root = _plan_root(plan_path)
    plan = json.loads(Path(plan_path).read_text(encoding='utf-8-sig'))
    if (not isinstance(plan, dict) or not isinstance(plan.get('root'), str)
            or not Path(plan['root']).is_absolute() or Path(plan['root']).resolve() != root):
        raise ValueError('更新计划中的助手目录不匹配。')
    if not isinstance(plan.get('version'), str) or not re.fullmatch(r'\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?', plan['version']):
        raise ValueError('更新计划中的版本号无效。')
    return root, plan


def _clear_pending(root, plan_path):
    path = validate_destination(_update_data(root), 'cache/updates/pending.json')
    try:
        receipt = json.loads(path.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return
    except ValueError:
        receipt = None
    # A later download may have prepared a different plan. Preserve it.
    if (not isinstance(receipt, dict) or not isinstance(receipt.get('plan'), str)
            or Path(receipt['plan']).resolve() == Path(plan_path).resolve()):
        path.unlink(missing_ok=True)


def _clear_bytecode_cache(root):
    try:
        path = validate_destination(_update_data(root), 'cache/pycache')
        shutil.rmtree(_native(path), ignore_errors=True)
    except (OSError, ValueError, RuntimeError):
        pass


class UpdateHealthError(RuntimeError):
    """Raised when post-apply installation health verification fails."""

    error_code = 'post_apply_health_failed'


def _classify_apply_error(exc):
    explicit = getattr(exc, 'error_code', None) or getattr(exc, 'code', None)
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip().lower()
    if isinstance(exc, TimeoutError):
        return 'wait_exit_timeout' if '退出' in str(exc) else 'download_timeout'
    winerr = getattr(exc, 'winerror', None)
    if getattr(exc, 'errno', None) == 28 or winerr in (112, 39):
        return 'disk_space_insufficient'
    if isinstance(exc, PermissionError) or winerr in (5, 32, 33):
        return 'permission_or_file_lock'
    text = str(exc)
    if '健康检查' in text or '基础校验' in text:
        return 'post_apply_health_failed'
    if '空间不足' in text:
        return 'disk_space_insufficient'
    if '未能退出' in text:
        return 'wait_exit_timeout'
    if any(tok in text for tok in ('正在运行', '请先关闭', '仍有音乐任务', '仍在安装或使用中', '仍有语言模型在下载')):
        return 'installation_busy'
    if any(tok in text for tok in ('界面或 Qt', 'Qt 版本', 'Qt 运行库')):
        return 'desktop_identity_mismatch'
    if any(tok in text for tok in ('基础运行库版本已改变', '当前运行库版本已变化', '与当前运行库不匹配', '源版本不匹配')):
        return 'runtime_changed'
    if '不高于当前安装版本' in text:
        return 'target_not_newer'
    if '在线安装器或数据迁移器' in text:
        return 'version_too_old'
    if any(tok in text for tok in ('校验失败', '已改变', '校验信息无效', '与文件清单不一致', '超过限制', '重复文件', '未完成的更新临时文件')):
        return 'package_integrity_failed'
    if any(tok in text for tok in ('更新计划', '暂存目录', '目标版本', '版本号无效')):
        return 'plan_invalid'
    return 'apply_failed'


def verify_installed_health(root, *, expected_version, expected_identity,
                            expected_runtime_sha=None, entries=(), runtime_patch=False):
    """Verify core installation integrity immediately after files are swapped."""
    root = Path(root).resolve()
    strict_syntax = os.environ.get('VWA_STRICT_UPDATE_HEALTH') == '1'
    required_files = ('version.json',) if runtime_patch else sorted(QUICK_PROGRAM_REQUIRED)
    for rel in required_files:
        dest = validate_destination(root, rel)
        if not dest.is_file() or dest.stat().st_size <= 0:
            raise UpdateHealthError(f'安装后健康检查失败：缺少必要程序文件 {rel}。')
    for entry in entries:
        rel = entry['file']
        dest = validate_destination(root, rel)
        if not dest.is_file():
            raise UpdateHealthError(f'安装后健康检查失败：已写入文件丢失 {rel}。')
        if dest.stat().st_size != entry['bytes'] or sha(dest) != entry['sha256']:
            raise UpdateHealthError(f'安装后健康检查失败：已写入文件校验不一致 {rel}。')
    try:
        installed = _installed_metadata(root)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise UpdateHealthError('安装后健康检查失败：version.json 无法读取或格式无效。') from exc
    if installed.get('version') != expected_version or desktop_identity(installed) != expected_identity:
        raise UpdateHealthError('安装后健康检查失败：安装后版本或界面标识不匹配。')
    if expected_runtime_sha is not None:
        manifest = validate_destination(root, 'dependencies/manifest.json')
        if not manifest.is_file() or sha(manifest) != expected_runtime_sha:
            raise UpdateHealthError('安装后健康检查失败：基础运行库清单校验不一致。')
    for rel in sorted(QUICK_PROGRAM_REQUIRED):
        dest = root / rel
        if runtime_patch and not dest.is_file():
            continue
        if rel.endswith('.py'):
            raw = dest.read_bytes()
            if strict_syntax or b'\n' in raw or len(raw) >= 64:
                try:
                    source = raw.decode('utf-8-sig')
                    compile(source, rel, 'exec')
                except (UnicodeDecodeError, SyntaxError, ValueError) as exc:
                    raise UpdateHealthError(f'安装后健康检查失败：核心脚本语法异常 {rel}。') from exc
        elif rel.endswith('.qml'):
            try:
                text = dest.read_text(encoding='utf-8-sig')
            except (OSError, UnicodeDecodeError) as exc:
                raise UpdateHealthError(f'安装后健康检查失败：核心界面文件无法解码 {rel}。') from exc
            if not text.strip():
                raise UpdateHealthError(f'安装后健康检查失败：核心界面文件为空 {rel}。')


def _rollback_files(touched):
    failed = []
    for destination, saved, existed in reversed(touched):
        try:
            if existed:
                destination.parent.mkdir(parents=True, exist_ok=True)
                restore_tmp = destination.with_name(destination.name + '.vwa-rollback')
                try:
                    shutil.copy2(saved, restore_tmp)
                    _replace_with_retry(restore_tmp, destination)
                finally:
                    restore_tmp.unlink(missing_ok=True)
            else:
                _unlink_with_retry(destination, missing_ok=True)
        except OSError:
            failed.append(str(destination))
            logging.getLogger(__name__).exception('Could not restore an update file')
    return failed


def _should_preserve_pending(code: str, *, rolled_back: bool = False, touched: bool = False) -> bool:
    """Keep pending.json only when apply was blocked before modifying installation files."""
    if touched or rolled_back:
        return False
    return code in _PRESERVE_PENDING_PRE_SWAP_CODES


def _write_result(root, result):
    path = validate_destination(_update_data(root), 'cache/updates/last-result.json')
    name = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix='last-result-', suffix='.tmp', delete=False) as stream:
            name = stream.name
            json.dump(result, stream, ensure_ascii=False, indent=2)
        os.replace(name, path)
    finally:
        if name:
            Path(name).unlink(missing_ok=True)


def _installed_metadata(root):
    data = json.loads((Path(root) / 'version.json').read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict):
        raise ValueError('当前程序版本信息无效。')
    _version_key(data.get('version'))
    return data


def _reject_target_version(root, plan_path, plan, installed, message):
    _clear_pending(root, plan_path)
    try:
        _write_result(root, {'state': 'failed', 'error_code': 'target_not_newer',
                             'reason': 'target_not_newer', 'rolled_back': False,
                             'version': plan.get('version'), 'installed_version': installed,
                             'error': message})
    except OSError:
        pass
    raise ValueError(message)


def _mark_superseded(root, plan_path, plan, installed, message):
    """Classify an already-installed/older target as superseded, not a failed install."""
    _clear_pending(root, plan_path)
    try:
        _write_result(root, {
            'state': 'superseded', 'error_code': 'target_not_newer', 'reason': 'target_not_newer',
            'rolled_back': False, 'version': plan.get('version'),
            'installed_version': installed, 'error': message,
        })
    except OSError:
        pass
    try:
        diagnostic_path = validate_destination(_update_data(root), 'cache/updates/pending-rejected.json')
        payload = {
            'state': 'superseded', 'error_code': 'target_not_newer', 'reason': 'target_not_newer',
            'plan': str(plan_path), 'version': plan.get('version'),
            'installed_version': installed, 'message': message,
        }
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=diagnostic_path.parent,
                                             prefix='pending-rejected-', suffix='.tmp', delete=False) as stream:
                temporary = stream.name
                json.dump(payload, stream, ensure_ascii=False)
            os.replace(temporary, diagnostic_path)
        finally:
            if temporary:
                Path(temporary).unlink(missing_ok=True)
    except OSError:
        pass
    raise SupersededUpdate(message, installed_version=installed)


def _require_forward_target(root, plan, plan_path):
    try:
        metadata = _installed_metadata(root)
        installed = metadata['version']
        target = plan['version']
        target_key, installed_key = _version_key(target), _version_key(installed)
    except (OSError, KeyError, TypeError, ValueError):
        _reject_target_version(root, plan_path, plan, None,
                               '无法确认当前安装版本，已拒绝更新；暂存文件已保留，请重新检查更新或使用完整便携包恢复。')
    require_inplace_versions(installed, target)
    if target_key > installed_key:
        return
    _mark_superseded(
        root, plan_path, plan, installed,
        f'更新目标 {target} 不高于当前安装版本 {installed}，该更新计划已失效并已忽略。')


def apply_update(plan_path):
    plan_path = Path(plan_path).resolve()
    root, plan = _read_plan(plan_path)
    installed = _installed_metadata(root)
    current = desktop_identity(installed)
    require_inplace_versions(installed['version'], plan['version'])
    if not current or desktop_identity(plan) != current:
        raise ValueError('更新计划与本机界面或 Qt 运行库不匹配。')
    if plan.get('kind') == 'runtime_patch':
        return apply_runtime_patch(plan_path)
    if plan.get('kind', 'program') != 'program':
        raise ValueError('未知的更新方式，请使用在线安装器。')
    _require_forward_target(root, plan, plan_path)
    if reason := _wait_until_not_busy(root):
        raise RuntimeError(reason)
    if sha(root / 'dependencies/manifest.json') != plan['runtime_sha256']:
        raise ValueError('基础运行库版本已改变，请重新下载更新。')
    stage, entries = plan_path.parent, plan['entries']
    if len(entries) != len({e['file'] for e in entries}):
        raise ValueError('更新计划包含重复文件。')
    validate_quick_program(e['file'] for e in entries)
    target = validate_destination(stage / 'files', 'version.json')
    target_version = json.loads(target.read_text(encoding='utf-8-sig'))
    if target_version.get('version') != plan['version'] or desktop_identity(target_version) != current:
        raise ValueError('待安装程序的版本或界面不匹配。')
    for entry in entries:
        validate_file(entry)
        validate_destination(root, entry['file'])
        source = validate_destination(stage / 'files', entry['file'])
        if source.stat().st_size != entry['bytes'] or sha(source) != entry['sha256']:
            raise ValueError('待安装的更新文件已改变：' + entry['file'])
    removed_raw = plan.get('removed') or []
    if not isinstance(removed_raw, list):
        raise ValueError('更新计划的待清理文件清单无效。')
    entry_names = {entry['file'] for entry in entries}
    removed_entries = {}
    for entry in removed_raw:
        validate_file(entry)
        name = entry['file']
        if name in entry_names or name in removed_entries or name in QUICK_PROGRAM_REQUIRED:
            raise ValueError('待清理文件与本次更新或必要入口冲突：' + name)
        validate_destination(root, name)
        removed_entries[name] = entry
    backup = Path(tempfile.mkdtemp(prefix='backup-', dir=_native(stage)))
    touched = []
    skipped_removals = []
    try:
        for entry in sorted(entries, key=lambda item: (item['file'] == 'version.json', item['file'])):
            destination = validate_destination(root, entry['file'])
            if (destination.is_file() and destination.stat().st_size == entry['bytes']
                    and sha(destination) == entry['sha256']):
                continue
            saved = backup / entry['file']
            existed = destination.exists()
            if existed:
                saved.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(destination, saved)
            touched.append((destination, saved, existed))
            destination.parent.mkdir(parents=True, exist_ok=True)
            temporary = destination.with_name(destination.name + '.vwa-update')
            validate_destination(root, temporary.relative_to(root).as_posix())
            if destination.with_name(destination.name + '.bvwa-update').exists():
                raise ValueError('发现未完成的更新临时文件，请先检查更新日志。')
            if temporary.exists():
                if destination.is_file():
                    # Safe self-heal: previous interrupted attempt left a stale temp sibling while original is intact.
                    temporary.unlink(missing_ok=True)
                else:
                    raise ValueError('发现未完成的更新临时文件，请先检查更新日志。')
            try:
                shutil.copy2(stage / 'files' / entry['file'], temporary)
                _replace_with_retry(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)
        for name in sorted(removed_entries):
            entry = removed_entries[name]
            destination = validate_destination(root, name)
            if not destination.is_file() or destination.stat().st_size != entry['bytes'] or sha(destination) != entry['sha256']:
                skipped_removals.append(name)
                continue
            saved = backup / name
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(destination, saved)
            touched.append((destination, saved, True))
            _unlink_with_retry(destination)
        verify_installed_health(
            root,
            expected_version=plan['version'],
            expected_identity=current,
            expected_runtime_sha=plan['runtime_sha256'],
            entries=entries,
        )
        _clear_pending(root, plan_path)
        _clear_bytecode_cache(root)
        result = {'state': 'passed', 'version': plan['version'], 'files': len(entries), 'health_verified': True}
        if removed_entries:
            result['removed'] = len(removed_entries) - len(skipped_removals)
            result['skipped_removals'] = skipped_removals
        return result
    except BaseException as exc:
        failed_rollback = _rollback_files(touched)
        if isinstance(exc, Exception):
            exc.rolled_back = bool(touched) and not failed_rollback
            if failed_rollback:
                exc.rollback_failed_files = failed_rollback
                exc.error_code = 'rollback_incomplete'
            code = _classify_apply_error(exc)
            if not _should_preserve_pending(code, rolled_back=bool(exc.rolled_back), touched=bool(touched)):
                _clear_pending(root, plan_path)
        else:
            _clear_pending(root, plan_path)
        raise


def _runtime_path(name):
    path = PurePosixPath(name)
    if (path.is_absolute() or '..' in path.parts or '\\' in name or ':' in name or
            not path.parts or path.parts[0] not in ('dependencies', 'models', 'vendor')):
        raise ValueError('运行库升级路径无效：' + name)
    if name.startswith('dependencies/optional/'):
        raise ValueError('基础运行库升级不能修改可选模型。')


def _manifest_entries(path):
    data = json.loads(path.read_text(encoding='utf-8'))['entries']
    entries = {entry['file']: entry for entry in data}
    if len(entries) != len(data):
        raise ValueError('运行库清单包含重复文件。')
    for name, entry in entries.items():
        _runtime_path(name)
        if not isinstance(entry['bytes'], int) or entry['bytes'] < 0 or not re.fullmatch(r'[a-f0-9]{64}', entry['sha256']):
            raise ValueError('运行库清单校验信息无效。')
    return entries




def runtime_patch_name(item):
    name = item.get('name', '')
    if not isinstance(name, str) or not re.fullmatch(r'VWA-Runtime-Patch(?:-v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)?\.zip', name):
        raise ValueError('运行库增量补丁名称无效。')
    return name


def program_name(item):
    name = item.get('name', '')
    if (not isinstance(name, str) or len(name) > 100 or not re.fullmatch(
            r'VWA-(?:App|Program)-Update(?:-v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)?\.zip', name)):
        raise ValueError('程序更新包名称无效。')
    return name


def _asset_record(item, *, runtime=False):
    if not isinstance(item, dict):
        raise ValueError('更新文件信息无效。')
    (runtime_patch_name if runtime else program_name)(item)
    limit = MAX_RUNTIME_PATCH_BYTES if runtime else MAX_PROGRAM_BYTES
    if (type(item.get('bytes')) is not int or not 0 < item['bytes'] <= limit
            or not isinstance(item.get('sha256'), str) or not re.fullmatch(r'[a-f0-9]{64}', item['sha256'])):
        raise ValueError('更新文件大小或哈希无效。')


DOWNLOAD_SOURCE_OPTIONS = (
    ('自动选择', 'auto'), ('官方源直连', 'direct'), ('优先加速源', 'mirror'),
    ('GitProxy', 'gitproxy'), ('GH-Proxy', 'gh-proxy'), ('ModelScope', 'modelscope'),
    ('HF-Mirror', 'hf-mirror'),
    ('TUNA PyPI', 'pypi-tuna'), ('Aliyun PyPI', 'pypi-aliyun'),
    ('SJTU PyTorch', 'pytorch-sjtu'),
)


def _runtime_routes(url, source):
    """Standalone first-hop routing, without importing installed client code."""
    source = str(source or 'auto').strip().casefold()
    if source.startswith('ghfast.'):
        source = 'mirror'
    source = {'official': 'direct', 'ghfast': 'mirror', 'gh_fast': 'mirror'}.get(source, source)
    if source not in {value for _, value in DOWNLOAD_SOURCE_OPTIONS}:
        raise ValueError('请选择自动、官方源或加速源。')
    parsed = urlsplit(url)
    public_release = (parsed.scheme == 'https' and parsed.netloc == 'github.com'
                      and not parsed.username and not parsed.password and not parsed.query
                      and not parsed.fragment and '\\' not in parsed.path
                      and all(part not in ('.', '..') for part in parsed.path.split('/'))
                      and ('/releases/download/' in parsed.path or '/releases/latest/download/' in parsed.path))
    if not public_release or source in ('direct', 'hf-mirror', 'pypi-tuna', 'pypi-aliyun', 'pytorch-sjtu'):
        return [url]
    routes = {
        'gitproxy': 'https://api.gitproxy.dev/' + url.removeprefix('https://'),
        'gh-proxy': 'https://gh-proxy.com/' + url,
    }
    if source in routes:
        return [routes[source], url]
    mirrors = list(routes.values())
    return [*mirrors, url] if source == 'mirror' else [url, *mirrors]


def read_release_catalog(source='auto', opener=None):
    url = 'https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest/download/release-assets.json'
    last_error = None
    for route in _runtime_routes(url, source):
        try:
            if opener is None:
                try:
                    from vwa.app.vwa_net import direct_urlopen
                except ImportError:
                    client = urllib.request.urlopen  # The legacy bootstrap has no vwa package.
                else:
                    from functools import partial
                    client = partial(direct_urlopen, public_download=True)
            else:
                client = opener
            request = urllib.request.Request(route, headers={'User-Agent':'VWA-Compatibility-Updater','Accept':'application/json'})
            with client(request, timeout=12) as response:
                data = response.read(2 * 1024**2 + 1)
            if len(data) > 2 * 1024**2:
                raise ValueError('发布清单超过大小限制。')
            inventory = json.loads(data)
            if (not isinstance(inventory, dict) or not isinstance(inventory.get('version'), str)
                    or not re.fullmatch(r'\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?', inventory['version'])):
                raise ValueError('没有可识别的正式版更新清单。')
            return inventory
        except OSError as error:
            last_error = error
    raise OSError('无法读取发布清单，请检查网络或切换下载源。') from last_error


def running_application_pids(root):
    """Find only this installation's Windows launcher, without closing it."""
    if os.name != 'nt': return []
    root = Path(root).resolve()
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    class Entry(ctypes.Structure):
        _fields_ = [('size',ctypes.c_ulong),('usage',ctypes.c_ulong),('pid',ctypes.c_ulong),
                   ('heap',ctypes.c_size_t),('module',ctypes.c_ulong),('threads',ctypes.c_ulong),
                   ('parent',ctypes.c_ulong),('priority',ctypes.c_long),('flags',ctypes.c_ulong),('name',ctypes.c_wchar*260)]
    kernel.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel.Process32FirstW.argtypes = kernel.Process32NextW.argtypes = (ctypes.c_void_p, ctypes.POINTER(Entry))
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.QueryFullProcessImageNameW.argtypes = (ctypes.c_void_p, ctypes.c_ulong, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong))
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    snapshot = kernel.CreateToolhelp32Snapshot(2,0)
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        raise OSError('无法检查助手运行状态，请关闭助手后重试。')
    try:
        excluded = {os.getpid()} | {int(os.environ.get(key, '0')) for key in ('VWA_LAUNCHER_PID',)}
    except ValueError:
        excluded = {os.getpid()}
    found = []
    python_dir = (root / 'dependencies/vocal2midi/python').resolve()
    ffmpeg_exe = (root / 'dependencies/ffmpeg/ffmpeg.exe').resolve()
    try:
        entry = Entry(); entry.size = ctypes.sizeof(entry)
        more = kernel.Process32FirstW(snapshot,ctypes.byref(entry))
        while more:
            low = entry.name.casefold()
            if low in ('vwa.exe', 'bvwa.exe', 'python.exe', 'pythonw.exe', 'ffmpeg.exe') and entry.pid not in excluded:
                handle = kernel.OpenProcess(0x1000,False,entry.pid)
                if handle:
                    try:
                        buffer = ctypes.create_unicode_buffer(32768); length = ctypes.c_ulong(len(buffer))
                        if kernel.QueryFullProcessImageNameW(handle,0,buffer,ctypes.byref(length)):
                            exe_path = Path(buffer.value).resolve()
                            if (exe_path in (root/'VWA.exe', ffmpeg_exe)
                                    or exe_path.is_relative_to(python_dir)):
                                found.append(entry.pid)
                    finally: kernel.CloseHandle(handle)
            more = kernel.Process32NextW(snapshot,ctypes.byref(entry))
    finally: kernel.CloseHandle(snapshot)
    return found


def _win_process_cmdline(pid):
    """Best-effort read of a Windows process command line to distinguish MCP from Desktop."""
    if os.name != 'nt' or not pid:
        return ''
    try:
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        ntdll = ctypes.WinDLL('ntdll', use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.ReadProcessMemory.argtypes = (
            wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
        )
        kernel32.ReadProcessMemory.restype = wintypes.BOOL

        class _PBI(ctypes.Structure):
            _fields_ = [
                ('ExitStatus', ctypes.c_void_p),
                ('PebBaseAddress', ctypes.c_void_p),
                ('AffinityMask', ctypes.c_void_p),
                ('BasePriority', ctypes.c_void_p),
                ('UniqueProcessId', ctypes.c_void_p),
                ('InheritedFromUniqueProcessId', ctypes.c_void_p),
            ]

        class _UnicodeString(ctypes.Structure):
            _fields_ = [
                ('Length', wintypes.USHORT),
                ('MaximumLength', wintypes.USHORT),
                ('Buffer', ctypes.c_void_p),
            ]

        handle = kernel32.OpenProcess(0x0410, False, int(pid))
        if not handle:
            return ''
        try:
            pbi = _PBI()
            ret_len = wintypes.ULONG(0)
            if ntdll.NtQueryInformationProcess(handle, 0, ctypes.byref(pbi), ctypes.sizeof(pbi), ctypes.byref(ret_len)) != 0 or not pbi.PebBaseAddress:
                return ''
            ptr_size = ctypes.sizeof(ctypes.c_void_p)
            peb_params_offset = 0x20 if ptr_size == 8 else 0x10
            cmdline_offset = 0x70 if ptr_size == 8 else 0x40
            params_ptr = ctypes.c_void_p(0)
            read = ctypes.c_size_t(0)
            if not kernel32.ReadProcessMemory(
                handle, ctypes.c_void_p(int(pbi.PebBaseAddress) + peb_params_offset),
                ctypes.byref(params_ptr), ptr_size, ctypes.byref(read),
            ) or not params_ptr.value:
                return ''
            ustr = _UnicodeString()
            if not kernel32.ReadProcessMemory(
                handle, ctypes.c_void_p(int(params_ptr.value) + cmdline_offset),
                ctypes.byref(ustr), ctypes.sizeof(ustr), ctypes.byref(read),
            ) or not ustr.Buffer or not ustr.Length:
                return ''
            byte_len = min(int(ustr.Length), 65534)
            buf = ctypes.create_string_buffer(byte_len)
            if not kernel32.ReadProcessMemory(
                handle, ctypes.c_void_p(int(ustr.Buffer)), buf, byte_len, ctypes.byref(read),
            ):
                return ''
            return buf.raw[:read.value].decode('utf-16-le', errors='ignore')
        finally:
            kernel32.CloseHandle(handle)
    except (OSError, ValueError, TypeError, AttributeError):
        return ''


def _is_mcp_server_pid(pid):
    cmdline = _win_process_cmdline(pid).casefold()
    return any(tok in cmdline for tok in ('vwa.mcp.server', 'mcp/server.py', 'mcp\\server.py'))


def installation_busy(root):
    """Read task/session locks; never stop a user's active process."""
    root = Path(root).resolve()
    pids = running_application_pids(root)
    if pids:
        mcp_pids = [pid for pid in pids if _is_mcp_server_pid(pid)]
        desktop_pids = [pid for pid in pids if pid not in mcp_pids]
        if desktop_pids:
            return '请先关闭此目录中已经打开的助手。'
        return '后台 VWA MCP 服务（vwa.mcp.server）正在占用程序目录，请先在 AI 客户端中断开或重启 MCP 服务后再安装更新。'
    def locked(directory):
        path = Path(directory)/'run.lock'
        if not path.exists(): return False
        try:
            import msvcrt
            with path.open('r+b') as stream:
                msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
                msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)
            return False
        except OSError: return True
    layout = _update_layout(root)
    components = layout.components_root if layout else root
    jobs = layout.default_jobs_root if layout else root / 'jobs'
    root = _update_data(root)
    if locked(root/'cache/updates'): return '另一个更新安装器正在运行。'
    if locked(components/'dependencies/optional/bs-roformer'): return '分离组件仍在安装或使用中。'
    for name in ('bilibili','xiaohongshu'):
        if locked(root/'cache/publish-browser'/name): return '请先关闭上传和登录窗口。'
    roots = {jobs}
    candidates = []
    for name in ('cache/workspace.json', 'cache/ui-state.json', 'config.json'):
        try:
            state = json.loads((root/name).read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            continue
        if not isinstance(state, dict):
            continue
        saved = state.get('job_roots')
        if isinstance(saved, list):
            candidates.extend(saved)
        storage = state.get('network_storage')
        candidates.append(storage.get('default_jobs_dir') if isinstance(storage, dict) else state.get('output_directory'))
    for value in candidates:
        if not isinstance(value, str) or not value:
            continue
        if value == '@jobs' or value.startswith('@jobs/'):
            path = (jobs / value[6:]).resolve()
            if path.is_relative_to(jobs):
                roots.add(path)
            continue
        path = (root/value[2:]).resolve() if value.startswith('@/') else Path(value)
        if value.startswith('@/') and not path.is_relative_to(root):
            continue
        if path.is_absolute():
            roots.add(path)
    for parent in roots:
        try:
            with os.scandir(parent) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False) and not getattr(entry.stat(follow_symlinks=False),'st_file_attributes',0)&1024:
                        if any((Path(entry.path)/name).is_file() for name in ('request.json', 'project.vwa.json')) and locked(entry.path):
                            return '仍有音乐任务在运行，请完成或停止后再安装更新。'
        except FileNotFoundError: pass
    downloads = root/'cache/feature-downloads'
    if downloads.exists() and any(locked(path) for path in downloads.iterdir() if path.is_dir()):
        return '仍有语言模型在下载。'
    return ''


def _artifact_download(item, folder, progress, check, source, *, runtime):
    _asset_record(item, runtime=runtime)
    name = runtime_patch_name(item) if runtime else program_name(item)
    folder.mkdir(parents=True, exist_ok=True)
    archive = folder / name
    pending = archive.with_suffix('.zip.partial')
    if archive.is_file() and archive.stat().st_size == item['bytes'] and sha(archive) == item['sha256']:
        return archive
    base_url = 'https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/download/v'
    url = base_url + quote(item['version'], safe='') + '/' + quote(name, safe='')
    if 'mirrors' in item or 'mirror_bases' in item:
        from vwa.app.vwa_net import mirrored_asset
        from vwa.preparation.download_sources import ranked_download_urls
        routes = ranked_download_urls(mirrored_asset({**item, 'url': url}, immutable=True), source)
    else:
        routes = _runtime_routes(url, source)
    last_error = None
    for route in routes:
        try:
            if check and check():
                raise InterruptedError('升级下载已取消，下次启动可继续。')
            offset = pending.stat().st_size if pending.is_file() else 0
            if offset >= item['bytes']:
                if offset == item['bytes'] and sha(pending) == item['sha256']:
                    pending.replace(archive)
                    return archive
                pending.unlink(); offset = 0
            headers = {'User-Agent': 'VWA-Runtime-Upgrade', 'Accept-Encoding': 'identity'}
            if offset:
                headers['Range'] = f'bytes={offset}-'
            from vwa.app.vwa_net import direct_urlopen
            with direct_urlopen(urllib.request.Request(route, headers=headers), timeout=20,
                                allow_system_proxy=True, public_download=True) as response:
                if response.status == 206:
                    expected = f'bytes {offset}-{item["bytes"]-1}/{item["bytes"]}'
                    if response.headers.get('Content-Range') != expected:
                        raise ValueError('下载服务器返回了错误的续传范围。')
                else:
                    offset = 0
                with pending.open('ab' if offset else 'wb') as stream:
                    while True:
                        if check and check():
                            raise InterruptedError('升级下载已取消，下次启动可继续。')
                        block = response.read(1024**2)
                        if not block:
                            break
                        offset += len(block)
                        if offset > item['bytes']:
                            raise ValueError('升级文件大小超过发布清单。')
                        stream.write(block)
                        host = urlsplit(route).hostname or ''
                        provider = ('ModelScope' if host == 'modelscope.cn' or host.endswith('.modelscope.cn')
                                    else 'GitProxy' if host == 'api.gitproxy.dev'
                                    else 'GH-Proxy' if host == 'gh-proxy.com' else 'GitHub')
                        progress(offset, item['bytes'], f'正在通过 {provider} 下载升级文件…')
            if offset != item['bytes'] or sha(pending) != item['sha256']:
                pending.unlink(missing_ok=True)
                raise ValueError('升级文件校验失败，请重试下载。')
            pending.replace(archive)
            return archive
        except InterruptedError:
            raise
        except (OSError, ValueError) as exc:
            last_error = exc
    raise OSError('升级下载未完成，请检查网络或切换下载源后重试。') from last_error


def prepare_program_update(version, item, root, progress=lambda *args: None, check=None,
                           source='auto', downloader=None, *, register_pending=True):
    """Stage a verified program update for the canonical VWA source layout."""
    if not isinstance(version, str) or not re.fullmatch(r'\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?', version):
        raise ValueError('更新版本号无效。')
    _asset_record(item)
    root = Path(root).resolve()
    installed = _installed_metadata(root)
    installed_version = installed['version']
    require_inplace_versions(installed_version, version)
    if _version_key(version) <= _version_key(installed_version):
        raise ValueError(f'更新目标 {version} 不高于当前安装版本 {installed_version}，无需下载；请重新检查更新。')
    identity = desktop_identity(installed)
    if not identity or desktop_identity(item) != identity:
        raise ValueError('此更新包与当前界面或 Qt 运行库不匹配，请下载适用的完整包。')
    runtime_sha = sha(root / 'dependencies/manifest.json')
    if item.get('runtime_sha256') != runtime_sha:
        raise ValueError('此更新包与当前运行库不匹配，请使用兼容更新工具。')
    cache = validate_destination(_update_data(root), 'cache/updates')
    cache.mkdir(parents=True, exist_ok=True)
    folder = validate_destination(_update_data(root), 'cache/updates/downloads')
    selected = dict(item, version=version)
    selected['url'] = ('https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/download/v'
                       + quote(version, safe='') + '/' + quote(program_name(item), safe=''))
    if downloader:
        archive = downloader(selected, folder, progress, check, source)
    else:
        archive = _artifact_download(selected, folder, progress, check, source, runtime=False)
    if archive.stat().st_size != item['bytes'] or sha(archive) != item['sha256']:
        raise ValueError('程序更新包校验失败。')
    stage = Path(tempfile.mkdtemp(prefix='stage-', dir=cache))
    try:
        with zipfile.ZipFile(archive) as zipped:
            infos = zipped.infolist()
            if (len(infos) > MAX_QUICK_PROGRAM_FILES
                    or sum(info.file_size for info in infos) > MAX_PROGRAM_BYTES
                    or len({info.filename for info in infos}) != len(infos)):
                raise ValueError('程序更新包内容过大或包含重复文件。')
            inventory = json.loads(zipped.read('update-inventory.json'))
            if (inventory['version'] != version or inventory['runtime_sha256'] != runtime_sha
                    or desktop_identity(inventory) != identity):
                raise ValueError('程序更新包版本或运行库不匹配。')
            entries = inventory['entries']
            names = {entry['file'] for entry in entries}
            removed = inventory.get('removed') or []
            if not isinstance(removed, list):
                raise ValueError('程序更新包的清理清单无效。')
            removed_names = set()
            for rem in removed:
                validate_file(rem)
                rname = rem['file']
                if rname in names or rname in removed_names or rname in QUICK_PROGRAM_REQUIRED:
                    raise ValueError('程序更新包的清理清单与更新文件冲突：' + rname)
                validate_destination(root, rname)
                removed_names.add(rname)
            validate_quick_program(names)
            if (len(entries) != len(names)
                    or {info.filename for info in infos} != names | {'update-inventory.json'}):
                raise ValueError('程序更新包与文件清单不一致。')
            needed = sum(info.file_size for info in infos) * 2 + 64 * 1024**2
            if shutil.disk_usage(root).free < needed:
                raise OSError('更新临时空间不足，请清理磁盘后重试。')
            for entry in entries:
                if check and check():
                    raise InterruptedError('已取消更新下载。')
                validate_file(entry)
                validate_destination(root, entry['file'])
                info = zipped.getinfo(entry['file'])
                if info.file_size != entry['bytes'] or ((info.external_attr >> 16) & 0o170000) == 0o120000:
                    raise ValueError('程序更新文件大小或类型无效。')
                target = validate_destination(stage / 'files', entry['file'])
                target.parent.mkdir(parents=True, exist_ok=True)
                with zipped.open(info) as src, target.open('xb') as dst:
                    shutil.copyfileobj(src, dst)
                if sha(target) != entry['sha256']:
                    raise ValueError('程序更新文件校验失败：' + entry['file'])
        target_version = json.loads((stage / 'files/version.json').read_text(encoding='utf-8-sig'))
        if target_version['version'] != version or desktop_identity(target_version) != identity:
            raise ValueError('更新程序版本信息不匹配。')
        plan = stage / 'plan.json'
        plan_payload = {'root': str(root), 'version': version, 'runtime_sha256': runtime_sha, **identity,
                        'entries': entries, 'state': 'ready'}
        if removed:
            plan_payload['removed'] = removed
        plan.write_text(json.dumps(plan_payload, ensure_ascii=False, indent=2), encoding='utf-8')
        shutil.copy2(Path(__file__), stage / 'apply_helper.py')
        if register_pending:
            _write_pending(root, plan, version)
        return plan
    except BaseException:
        _remove_stage(stage, cache)
        raise


def _remove_stage(stage, cache):
    stage, cache = Path(stage).absolute(), Path(cache).resolve()
    if (stage.resolve().parent != cache or not stage.name.startswith(('stage-', 'runtime-stage-', 'patch-stage-'))
            or stage.is_symlink() or stage.is_junction()):
        raise ValueError('更新暂存目录超出清理范围。')
    shutil.rmtree(_native(stage))


def _write_pending(root, plan, version):
    plan = Path(plan).resolve()
    plan_raw = plan.read_bytes()
    receipt = {'plan': str(plan), 'version': version, 'plan_sha256': hashlib.sha256(plan_raw).hexdigest()}
    path = validate_destination(_update_data(root), 'cache/updates/pending.json')
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix='pending-', suffix='.tmp', delete=False) as stream:
            temporary = stream.name
            json.dump(receipt, stream, ensure_ascii=False)
        os.replace(temporary, path)
    finally:
        if temporary:
            Path(temporary).unlink(missing_ok=True)


def prepare_runtime_patch(version, item, root, progress=lambda *args: None, check=None,
                          source='auto', downloader=None, *, register_pending=True):
    """Stage and verify a VWA runtime/dependency incremental patch."""
    if not isinstance(version, str) or not re.fullmatch(r'\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?', version):
        raise ValueError('补丁版本号无效。')
    runtime_patch_name(item)
    if (type(item.get('bytes')) is not int or not 0 < item['bytes'] <= MAX_RUNTIME_PATCH_BYTES
            or any(not isinstance(item.get(k), str) or not re.fullmatch(r'[a-f0-9]{64}', item[k])
                   for k in ('sha256', 'source_runtime_sha256', 'target_runtime_sha256'))):
        raise ValueError('运行库增量补丁元数据无效。')
    root = Path(root).resolve()
    installed = _installed_metadata(root)
    installed_version = installed['version']
    require_inplace_versions(installed_version, version)
    if _version_key(version) <= _version_key(installed_version):
        raise ValueError(f'更新目标 {version} 不高于当前安装版本 {installed_version}，无需下载；请重新检查更新。')
    identity = desktop_identity(installed)
    if not identity or desktop_identity(item) != identity:
        raise ValueError('此运行库增量补丁与当前 Quick 界面或 Qt 版本不匹配。')
    runtime_sha = sha(root / 'dependencies/manifest.json')
    if item['source_runtime_sha256'] != runtime_sha:
        raise ValueError('当前运行库与增量补丁的源版本不匹配，请使用完整便携包。')
    cache = validate_destination(_update_data(root), 'cache/updates')
    cache.mkdir(parents=True, exist_ok=True)
    folder = validate_destination(_update_data(root), 'cache/updates/downloads')
    selected = dict(item, version=version)
    selected['url'] = ('https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/download/v'
                       + quote(version, safe='') + '/' + quote(runtime_patch_name(item), safe=''))
    if downloader:
        archive = downloader(selected, folder, progress, check, source)
    else:
        archive = _artifact_download(selected, folder, progress, check, source, runtime=True)
    if archive.stat().st_size != item['bytes'] or sha(archive) != item['sha256']:
        raise ValueError('运行库增量补丁校验失败。')
    stage = Path(tempfile.mkdtemp(prefix='patch-stage-', dir=cache))
    try:
        with zipfile.ZipFile(archive) as zipped:
            infos = zipped.infolist()
            if (len(infos) > 12000 or sum(info.file_size for info in infos) > MAX_RUNTIME_PATCH_BYTES
                    or len({info.filename for info in infos}) != len(infos)):
                raise ValueError('运行库增量补丁内容超过限制或含重复文件。')
            patch = json.loads(zipped.read('runtime-patch.json'))
            if (patch.get('version') != version or desktop_identity(patch) != identity
                    or patch.get('source_runtime_sha256') != runtime_sha
                    or patch.get('target_runtime_sha256') != item['target_runtime_sha256']):
                raise ValueError('运行库增量补丁与发布清单不一致。')
            entries = patch.get('entries') or []
            removed = patch.get('removed') or []
            if not isinstance(entries, list) or not isinstance(removed, list):
                raise ValueError('运行库增量补丁清单格式无效。')
            names = {entry['file'] for entry in entries}
            if (len(entries) != len(names)
                    or {info.filename for info in infos} != names | {'runtime-patch.json'}):
                raise ValueError('运行库增量补丁成员与清单不一致。')
            if 'version.json' not in names or 'dependencies/manifest.json' not in names:
                raise ValueError('运行库增量补丁缺少版本信息或目标运行库清单。')
            needed = sum(info.file_size for info in infos) * 2 + 64 * 1024**2
            if shutil.disk_usage(root).free < needed:
                raise OSError('更新临时空间不足，请清理磁盘后重试。')
            for entry in entries:
                validate_runtime_patch_entry(entry)
                validate_destination(root, entry['file'])
            removed_names = set()
            for rem in removed:
                rname = rem.get('file', '')
                if _is_runtime_patch_dependency_path(rname):
                    validate_runtime_patch_entry(rem)
                else:
                    validate_file(rem)
                if rname in names or rname in removed_names or rname in QUICK_PROGRAM_REQUIRED or rname == 'dependencies/manifest.json':
                    raise ValueError('运行库增量补丁清理清单无效：' + rname)
                validate_destination(root, rname)
                removed_names.add(rname)
            for idx, entry in enumerate(entries):
                if check and check():
                    raise InterruptedError('已取消更新下载。')
                info = zipped.getinfo(entry['file'])
                if info.file_size != entry['bytes'] or ((info.external_attr >> 16) & 0o170000) == 0o120000:
                    raise ValueError('运行库补丁文件大小或类型无效：' + entry['file'])
                target = validate_destination(stage / 'files', entry['file'])
                target.parent.mkdir(parents=True, exist_ok=True)
                with zipped.open(info) as src, target.open('xb') as dst:
                    shutil.copyfileobj(src, dst)
                if sha(target) != entry['sha256']:
                    raise ValueError('运行库补丁文件校验失败：' + entry['file'])
                if idx % 128 == 0:
                    progress(item['bytes'], item['bytes'], f'正在校验补丁文件 {idx + 1}/{len(entries)}…')
        target_manifest_path = stage / 'files/dependencies/manifest.json'
        if sha(target_manifest_path) != item['target_runtime_sha256']:
            raise ValueError('补丁内目标运行库清单摘要不匹配。')
        base_entries = _manifest_entries(root / 'dependencies/manifest.json')
        target_entries = _manifest_entries(target_manifest_path)
        changed_deps = {k for k, v in target_entries.items() if base_entries.get(k) != v}
        removed_deps = set(base_entries) - set(target_entries)
        for dep in changed_deps | removed_deps:
            if not _is_runtime_patch_dependency_path(dep):
                raise ValueError('运行库增量补丁超出了允许的依赖更新范围：' + dep)
        entry_map = {e['file']: e for e in entries}
        for dep in changed_deps:
            if entry_map.get(dep) != target_entries[dep]:
                raise ValueError('补丁载荷与目标运行库清单不一致：' + dep)
        removed_map = {e['file']: e for e in removed}
        for dep in removed_deps:
            if removed_map.get(dep) != base_entries[dep]:
                raise ValueError('补丁清理项与原运行库清单不一致：' + dep)
        target_version = json.loads((stage / 'files/version.json').read_text(encoding='utf-8-sig'))
        if target_version.get('version') != version or desktop_identity(target_version) != identity:
            raise ValueError('补丁目标版本信息不匹配。')
        plan = stage / 'plan.json'
        plan_payload = {
            'root': str(root),
            'kind': 'runtime_patch',
            'version': version,
            'source_runtime_sha256': runtime_sha,
            'target_runtime_sha256': item['target_runtime_sha256'],
            **identity,
            'entries': entries,
            'removed': removed,
            'state': 'ready',
        }
        plan.write_text(json.dumps(plan_payload, ensure_ascii=False, indent=2), encoding='utf-8')
        shutil.copy2(Path(__file__), stage / 'apply_helper.py')
        if register_pending:
            _write_pending(root, plan, version)
        return plan
    except BaseException:
        _remove_stage(stage, cache)
        raise


def apply_runtime_patch(plan_path):
    """Apply a staged VWA runtime runtime patch atomically with rollback."""
    plan_path = Path(plan_path).resolve()
    root, plan = _read_plan(plan_path)
    installed = _installed_metadata(root)
    current = desktop_identity(installed)
    if not current or desktop_identity(plan) != current:
        raise ValueError('运行库增量补丁与当前界面或 Qt 版本不匹配。')
    _require_forward_target(root, plan, plan_path)
    if reason := _wait_until_not_busy(root):
        raise RuntimeError(reason)
    if sha(root / 'dependencies/manifest.json') != plan['source_runtime_sha256']:
        raise ValueError('当前运行库版本已变化，请重新检查更新。')
    stage = plan_path.parent
    entries = plan['entries']
    removed = plan.get('removed') or []
    entry_names = {e['file'] for e in entries}
    if len(entries) != len(entry_names):
        raise ValueError('运行库补丁包含重复文件。')
    for entry in entries:
        validate_runtime_patch_entry(entry)
        validate_destination(root, entry['file'])
        src = validate_destination(stage / 'files', entry['file'])
        if src.stat().st_size != entry['bytes'] or sha(src) != entry['sha256']:
            raise ValueError('待安装的补丁文件已改变：' + entry['file'])
    removed_map = {}
    for rem in removed:
        rname = rem['file']
        if _is_runtime_patch_dependency_path(rname):
            validate_runtime_patch_entry(rem)
        else:
            validate_file(rem)
        if rname in entry_names or rname in removed_map or rname in QUICK_PROGRAM_REQUIRED or rname == 'dependencies/manifest.json':
            raise ValueError('补丁清理项冲突：' + rname)
        validate_destination(root, rname)
        removed_map[rname] = rem
    backup = Path(tempfile.mkdtemp(prefix='backup-', dir=_native(stage)))
    touched = []
    skipped_removals = []
    try:
        ordered = sorted(entries, key=lambda item: (item['file'] in ('version.json', 'dependencies/manifest.json'), item['file']))
        for entry in ordered:
            destination = validate_destination(root, entry['file'])
            if (destination.is_file() and destination.stat().st_size == entry['bytes']
                    and sha(destination) == entry['sha256']):
                continue
            saved = backup / entry['file']
            existed = destination.exists()
            if existed:
                saved.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(destination, saved)
            touched.append((destination, saved, existed))
            destination.parent.mkdir(parents=True, exist_ok=True)
            temporary = destination.with_name(destination.name + '.vwa-update')
            validate_destination(root, temporary.relative_to(root).as_posix())
            if temporary.exists() and destination.is_file():
                temporary.unlink(missing_ok=True)
            elif temporary.exists():
                raise ValueError('发现未完成的更新临时文件，请检查更新日志。')
            try:
                shutil.copy2(stage / 'files' / entry['file'], temporary)
                _replace_with_retry(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)
        for rname in sorted(removed_map):
            rem = removed_map[rname]
            destination = validate_destination(root, rname)
            if not destination.is_file() or destination.stat().st_size != rem['bytes'] or sha(destination) != rem['sha256']:
                skipped_removals.append(rname)
                continue
            saved = backup / rname
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(destination, saved)
            touched.append((destination, saved, True))
            _unlink_with_retry(destination)
        verify_installed_health(
            root,
            expected_version=plan['version'],
            expected_identity=current,
            expected_runtime_sha=plan['target_runtime_sha256'],
            entries=entries,
            runtime_patch=True,
        )
        _clear_pending(root, plan_path)
        _clear_bytecode_cache(root)
        return {
            'state': 'passed',
            'version': plan['version'],
            'files': len(entries),
            'removed': len(removed_map) - len(skipped_removals),
            'skipped_removals': skipped_removals,
            'runtime_patched': True,
            'health_verified': True,
        }
    except BaseException as exc:
        failed_rollback = _rollback_files(touched)
        if isinstance(exc, Exception):
            exc.rolled_back = bool(touched) and not failed_rollback
            if failed_rollback:
                exc.rollback_failed_files = failed_rollback
                exc.error_code = 'rollback_incomplete'
            code = _classify_apply_error(exc)
            if not _should_preserve_pending(code, rolled_back=bool(exc.rolled_back), touched=bool(touched)):
                _clear_pending(root, plan_path)
        else:
            _clear_pending(root, plan_path)
        raise


def cleanup_stale_stages(root, *, keep_plan=None):
    """Prune old update staging directories and superseded downloads safely."""
    root = Path(root).resolve()
    cache = _update_data(root) / 'cache/updates'
    if not cache.is_dir() or cache.is_symlink() or cache.is_junction():
        return 0
    keep_stage = None
    if keep_plan is not None:
        try:
            keep_stage = Path(keep_plan).resolve().parent
        except OSError:
            keep_stage = None
    else:
        pending_path = cache / 'pending.json'
        if pending_path.is_file():
            try:
                data = json.loads(pending_path.read_text(encoding='utf-8-sig'))
                if isinstance(data, dict) and isinstance(data.get('plan'), str):
                    keep_stage = Path(data['plan']).resolve().parent
            except (OSError, ValueError, TypeError):
                pass
    removed = 0
    for child in list(cache.iterdir()):
        if not child.is_dir() or child.is_symlink() or child.is_junction():
            continue
        if child.name.startswith(('stage-', 'runtime-stage-', 'patch-stage-')):
            if keep_stage is not None and child.resolve() == keep_stage:
                continue
            try:
                _remove_stage(child, cache)
                removed += 1
            except (OSError, ValueError):
                pass
    downloads = cache / 'downloads'
    if downloads.is_dir() and not downloads.is_symlink() and not downloads.is_junction() and keep_stage is None:
        for archive in list(downloads.glob('*.zip')):
            try:
                archive.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def wait_for_exit(pid, timeout=90):
    if not pid:
        return
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_ulong)
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel.OpenProcess(0x100000, False, pid)
    if not handle:
        err = ctypes.get_last_error()
        # ERROR_INVALID_PARAMETER (87) means the PID no longer exists; ERROR_ACCESS_DENIED (5)
        # means a live process could not be opened — fail safely instead of pretending it exited.
        if err == 5:
            raise PermissionError('无法确认主程序退出状态（权限不足），更新尚未安装。')
        return
    try:
        if kernel.WaitForSingleObject(handle, timeout * 1000) != 0:
            raise TimeoutError('助手未能退出，更新尚未安装。')
    finally:
        kernel.CloseHandle(handle)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--parent', type=int, default=0)
    parser.add_argument('--launcher-parent', type=int, default=0)
    parser.add_argument('--compat-launcher-parent', type=int, default=0)
    args = parser.parse_args()
    try:
        root = _plan_root(args.plan)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    plan, parents_exited = {}, False
    preserve_pending = False
    try:
        wait_for_exit(args.parent)
        wait_for_exit(args.launcher_parent)
        wait_for_exit(args.compat_launcher_parent)
        parents_exited = True
        _, plan = _read_plan(args.plan)
        result = apply_update(args.plan)
    except SupersededUpdate as exc:
        version = plan.get('version')
        if version is None:
            try:
                pending = json.loads((_update_data(root) / 'cache/updates/pending.json').read_text(encoding='utf-8-sig'))
                if Path(pending['plan']).resolve() == args.plan.resolve():
                    version = pending.get('version')
            except (OSError, ValueError, KeyError, TypeError):
                pass
        result = {
            'state': 'superseded', 'error_code': 'target_not_newer', 'reason': 'target_not_newer',
            'rolled_back': False, 'error': str(exc), 'version': version,
            'installed_version': exc.installed_version,
        }
    except Exception as exc:
        version = plan.get('version')
        if version is None:
            try:
                pending = json.loads((_update_data(root) / 'cache/updates/pending.json').read_text(encoding='utf-8-sig'))
                if Path(pending['plan']).resolve() == args.plan.resolve():
                    version = pending.get('version')
            except (OSError, ValueError, KeyError, TypeError):
                pass
        installed_ver = None
        try:
            installed_ver = _installed_metadata(root).get('version')
        except (OSError, ValueError, KeyError, TypeError):
            pass
        code = _classify_apply_error(exc)
        rolled_back = bool(getattr(exc, 'rolled_back', False))
        preserve_pending = _should_preserve_pending(code, rolled_back=rolled_back, touched=rolled_back)
        result = {
            'state': 'failed',
            'error_code': code,
            'reason': code,
            'rolled_back': rolled_back,
            'error': str(exc),
            'version': version,
            'installed_version': installed_ver,
        }
        failed_rb = getattr(exc, 'rollback_failed_files', None)
        if failed_rb:
            result['rollback_failed_files'] = list(failed_rb)[:32]
    if not preserve_pending:
        _clear_pending(root, args.plan)
    _write_result(root, result)
    layout = _update_layout(root)
    launcher = (layout.install_root if layout and layout.mode.startswith('split_') else root) / 'VWA.exe'
    if parents_exited and launcher.is_file():
        subprocess.Popen([str(launcher)], cwd=root, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return 0 if result['state'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
