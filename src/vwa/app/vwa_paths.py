"""Zero-cycle application path, manifest, and environment helpers."""
from __future__ import annotations

from functools import lru_cache
import json
import ntpath
import os
from pathlib import Path
import stat
import sys
from typing import Mapping

from vwa import (
    APP_ROOT as ROOT,
    COMPONENTS_ROOT,
    DATA_ROOT,
    DEFAULT_JOBS_ROOT,
    MAINTENANCE_ROOT,
    LAYOUT as LAYOUT,
    resolve_layout_roots as resolve_layout_roots,
)

_DATA_TOP_PREFIXES = frozenset({
    'cache', 'jobs', 'user-presets', 'work', 'publish-packages', 'publish-ui.json',
    'config.json', 'last_job.txt', 'launcher.log', 'launcher.log.1', '依赖检查报告.json',
})
_COMPONENT_TOP_PREFIXES = frozenset({
    'dependencies', 'models', 'components',
})


def _under(base, relative, *, resolve_links=True):
    text = str(relative).replace('\\', '/')
    if text.startswith('/') or ':' in text or '..' in text.split('/'):
        raise ValueError('Invalid relative path')
    path = base / text
    resolved = path.resolve()
    if not resolved.is_relative_to(base.resolve()):
        raise ValueError('Path escapes its namespace')
    return resolved if resolve_links else path


def export_runtime_dir(
    root: str | Path | None = None,
    environment: Mapping[str, str] | None = None,
    *, required='pydantic/__init__.py',
) -> Path | None:
    """Locate the bundled ``dependencies/export`` directory without mutating disk."""
    env = os.environ if environment is None else environment
    candidates: list[Path] = []
    explicit = str(env.get("VWA_EXPORT_RUNTIME", "")).strip()
    if explicit:
        candidates.append(Path(explicit).expanduser())
    base = Path(root).expanduser().resolve() if root is not None else ROOT
    comp = effective_components_root(base)
    if base != ROOT:
        layout = resolve_layout_roots(base)
        base, comp = layout.app_root, layout.components_root
    candidates.extend(folder / 'dependencies/export' for folder in (comp, base))
    if not (base.parent / 'layout.json').is_file():
        candidates.append(base.parent / 'dependencies/export')
    if base != ROOT:
        candidates.append(ROOT / 'dependencies/export')
    # Dev checkout fallback: resolve portable Python's sibling dependencies/export
    # (read-only lookup; works in worktrees where dependencies/ lives in legacy_installation).
    try:
        py_exe = Path(sys.executable).resolve()
        for parent in py_exe.parents:
            if parent.name.lower() == "dependencies":
                candidates.append(parent / "export")
                break
    except OSError:
        pass

    seen: set[str] = set()
    fallback = None
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        key = str(resolved).casefold()
        if key in seen:
            continue
        seen.add(key)
        if (resolved / required).is_file():
            if (resolved / 'libresvip/__init__.py').is_file() and (resolved / 'pydantic/__init__.py').is_file():
                return resolved
            fallback = fallback or resolved
    return fallback


def app_resource(relative):
    return _under(ROOT, relative)


def jobs_path(*parts):
    return _under(DEFAULT_JOBS_ROOT, Path(*parts))


def maintenance_path(*parts):
    return _under(MAINTENANCE_ROOT, Path(*parts))


_COMPONENT_DIRS = {
    'tifa': ('dependencies/vocal2midi2/models/tifa-1.0-onnx', (
        'config.json', 'vocabulary.json', 'model.onnx', 'prepare.onnx', 'spectrogram.onnx',
        'score.onnx', 'select.onnx', 'dictionaries/japanese_dict_full.txt', 'dictionaries/ds-zh-pinyin-lite.txt')),
    'kashi_g2p': ('dependencies/vocal2midi2/models/kashi-g2p-onnx', ('model.onnx', 'lexicon.txz')),
    'game': ('dependencies/vocal2midi/experiments/GAME-1.0.3-medium-onnx',
             ('config.json', 'encoder.onnx', 'segmenter.onnx', 'estimator.onnx', 'bd2dur.onnx', 'dur2bd.onnx')),
    'rmvpe': ('dependencies/vocal2midi/experiments/RMVPE', ('rmvpe.onnx',)),
    'romaji_asr': ('dependencies/vocal2midi/experiments/romajiASR',
                   ('model.onnx', 'model.meta.json', 'phoneme_vocab.json')),
    'export_engine': ('dependencies/export', ('libresvip/__init__.py', 'pydantic/__init__.py')),
    'builtin': ('models', ('UVR_MDXNET_KARA_2.onnx', 'mdx-model-data.json')),
    'uvr_inst': ('dependencies/models', ('UVR-MDX-NET-Inst_HQ_3.onnx', 'mdx-model-data.json')),
    'dereverb_foxjoy': ('dependencies/optional/dereverb-foxjoy/current', ('Reverb_HQ_By_FoxJoy.onnx', 'model_data.json')),
    'jizura_pv': ('dependencies/optional/jizura/current', ('zh-hans.html', 'en.html', 'ja.html', 'LICENSE')),
    'pv_jianying': ('dependencies/optional/pv_jianying/current', ('site-packages/pyJianYingDraft/__init__.py', 'VERSION', 'THIRD_PARTY_LICENSES.txt')),
    'pv_midivisualizer': ('dependencies/optional/midivisualizer/current', ('MIDIVisualizer.exe',)),
    'expression': ('dependencies/vocal2midi/python/Lib/site-packages/pyworld', ('__init__.py',)),
    'ffmpeg': ('dependencies/ffmpeg', ('ffmpeg.exe',)),
    'ort_webgpu': ('dependencies/runtimes/ort-webgpu/current/packages',
                   ('onnxruntime/__init__.py', 'onnxruntime/capi/onnxruntime_pybind11_state.pyd')),
    'chinese': ('dependencies/vocal2midi/experiments/Qwen3-ASR-1.7B-dml', ()),
    'qwen_runtime': ('dependencies/vocal2midi/inference/qwen3asr_dml/bin', ()),
}
_BY_DIRECTORY = {name: key for key, (name, _) in _COMPONENT_DIRS.items()}


@lru_cache(maxsize=4)
def _qwen_files(manifest, key):
    feature = json.loads(manifest.read_text(encoding='utf-8'))['features']['chinese']
    return {Path(row['file']).name: row['bytes'] for row in feature[key]}


def component_directory(component_id, *, variant='', require_complete=True):
    """Select the first complete leaf, or the persistent repair target when optional."""
    if component_id == 'roformer':
        variant = variant or 'cpu'
        if variant not in ('cpu', 'cuda'):
            raise ValueError('Unknown runtime')
        rel = 'dependencies/optional/bs-roformer/current-' + variant
        spec = json.loads(app_resource('components/roformer.json').read_text(encoding='utf-8'))
        files = ('installed.json', *(item['name'] for item in spec['weights']))
    elif component_id == 'duality_kara2':
        rel = 'dependencies/optional/duality-kara2-onnx/current'
        spec = json.loads(app_resource('components/roformer-onnx.json').read_text(encoding='utf-8'))
        files = tuple(item['name'] for item in spec['duality_kara2']['files'])
    elif component_id == 'roformer_onnx':
        variant = variant or 'fp16_10s'
        if variant not in ('fp16', 'fp16_10s'):
            raise ValueError('Unknown precision')
        rel = 'dependencies/optional/bs-roformer-onnx/current-' + variant
        spec = json.loads(app_resource('components/roformer-onnx.json').read_text(encoding='utf-8'))
        files = ('installed.json', spec['weights'][variant]['name'], spec['config']['name'])
    else:
        rel, files = _COMPONENT_DIRS[component_id]
    sizes = {}
    if component_id in ('chinese', 'qwen_runtime'):
        manifest = app_resource('components/runtime-features.json')
        if not manifest.is_file() and not require_complete:
            return _under(COMPONENTS_ROOT, rel)
        files = sizes = _qwen_files(manifest, 'runtime_files' if component_id == 'qwen_runtime' else 'files')
    for base in dict.fromkeys((COMPONENTS_ROOT, ROOT)):
        directory = _under(base, rel)
        if files and all((path := _under(directory, name)).is_file()
                         and (not sizes or path.stat().st_size == sizes[name]) for name in files):
            return directory
    if require_complete:
        raise FileNotFoundError(f'Incomplete component: {component_id}')
    return _under(COMPONENTS_ROOT, rel)


def component_file(component_id, relative, *, required=True):
    target = _under(component_directory(component_id, require_complete=required), relative)
    if required and not target.is_file():
        raise FileNotFoundError(target)
    return target


def resolve_component_path(relative: str | Path) -> Path:
    """Resolve a component/model/dependency path: prefer persistent COMPONENTS_ROOT, fall back to bundled APP_ROOT."""
    rel = str(relative).replace('\\', '/').lstrip('/')
    if rel == 'dependencies/vocal2midi2' or rel.startswith('dependencies/vocal2midi2/inference/'):
        return app_resource(rel)
    if rel in _BY_DIRECTORY and rel not in ('models', 'dependencies/models'):
        return component_directory(_BY_DIRECTORY[rel], require_complete=False)
    candidate = COMPONENTS_ROOT / rel
    if COMPONENTS_ROOT == ROOT or candidate.is_file():
        return candidate
    bundled = ROOT / rel
    return bundled if bundled.is_file() or (bundled.is_dir() and not candidate.is_dir()) else candidate


def component_install_path(*parts: str | Path) -> Path:
    """Target write path for dynamically installed AI components (always in persistent COMPONENTS_ROOT)."""
    return COMPONENTS_ROOT.joinpath(*parts)


def data_path(*parts: str | Path) -> Path:
    """Target path for mutable user config, cache, presets, and logs (always in persistent DATA_ROOT)."""
    return DATA_ROOT.joinpath(*parts)


def ensure_install_root_on_path() -> str:
    """Make install-root modules (tools/) importable in packaged layouts.

    Packaged instances start with only <install>/src on sys.path (see src/launch.py), while
    several update helpers lazily import tools.update_apply from the install root. Development
    checkouts export the repository root via PYTHONPATH=src;. and therefore never exercise the
    packaged layout, which masked a packaged-only ``ModuleNotFoundError: No module named tools``.
    Appending (instead of prepending) keeps site-packages precedence intact.
    """
    root = str(Path(ROOT).resolve())
    if root not in sys.path:
        sys.path.append(root)
    return root


def effective_data_root(module_root: Path | str | None = None) -> Path:
    """Return DATA_ROOT normally, or module_root when a test monkeypatched module.ROOT."""
    if module_root is not None:
        cand = Path(module_root)
        if cand != ROOT:
            return cand
    return DATA_ROOT


def effective_components_root(module_root: Path | str | None = None) -> Path:
    """Return COMPONENTS_ROOT normally, or module_root when a test monkeypatched module.ROOT."""
    if module_root is not None:
        cand = Path(module_root)
        if cand != ROOT:
            return cand
    return COMPONENTS_ROOT


def effective_jobs_root(module_root: Path | str | None = None) -> Path:
    """Return DEFAULT_JOBS_ROOT normally, or module_root / 'jobs' when a test monkeypatched module.ROOT."""
    if module_root is not None:
        cand = Path(module_root)
        if cand != ROOT:
            return cand / 'jobs'
    return DEFAULT_JOBS_ROOT

TOOL_PATHS = (
    "python",
    "vocal2midi",
    "ffmpeg",
    "mdx_model",
    "mdx_metadata",
    "chorus_model",
    "chorus_metadata",
)


def native_path(path) -> str:
    """Use extended Windows paths only at filesystem/cache API boundaries."""
    value = os.path.abspath(os.fspath(path))
    if os.name != "nt" or value.startswith("\\\\?\\"):
        return value
    if value.startswith("\\\\"):
        return "\\\\?\\UNC\\" + value[2:]
    return "\\\\?\\" + value


def strip_extended_prefix(path) -> str:
    """Remove Windows \\\\?\\ extended-length prefix for clean UI display & QUrl.fromLocalFile."""
    text = str(path or "")
    if text.upper().startswith("\\\\?\\UNC\\"):
        return "\\\\" + text[8:]
    if text.startswith("\\\\?\\"):
        return text[4:]
    return text


def is_link_reparse(stat_or_entry, path=None) -> bool:
    """Distinguish directory links from cloud and compression reparse points."""
    if isinstance(stat_or_entry, os.DirEntry):
        path = stat_or_entry.path
        stat_or_entry = stat_or_entry.stat(follow_symlinks=False)
    info = stat_or_entry
    if stat.S_ISLNK(info.st_mode):
        return True
    tag = getattr(info, 'st_reparse_tag', None)
    if tag in (0xA000000C, 0xA0000003):
        return True
    if tag is not None:
        return False
    isjunction = getattr(os.path, 'isjunction', None)
    return bool((path is not None and isjunction is not None and isjunction(path))
                or getattr(info, 'st_file_attributes', 0) & 0x400)


def is_cloud_placeholder(info) -> bool:
    return bool(getattr(info, 'st_file_attributes', 0) & (0x1000 | 0x40000 | 0x400000))


def is_unc_path(path) -> bool:
    return strip_extended_prefix(path).replace('/', '\\').startswith('\\\\')


def is_device_or_drive_relative(raw) -> bool:
    text = str(raw).replace('/', '\\')
    if text.startswith(('\\\\.\\', '\\??\\')):
        return True
    if text.startswith('\\\\?\\'):
        text = strip_extended_prefix(text)
        drive, rest = ntpath.splitdrive(text)
        return not (is_unc_path(text) or (len(drive) == 2 and rest.startswith('\\')))
    drive, rest = ntpath.splitdrive(text)
    return len(drive) == 2 and not rest.startswith('\\')


def is_drive_root(path) -> bool:
    drive, rest = ntpath.splitdrive(ntpath.normpath(strip_extended_prefix(path)))
    return (len(drive) == 2 and drive[1] == ':' and rest == '\\') or str(path) == '/'


def is_windows_system_dir(path) -> bool:
    value = ntpath.normpath(strip_extended_prefix(path)).casefold()
    drive, suffix = ntpath.splitdrive(value)
    parts = suffix.strip('\\').split('\\')
    for key in ('SystemRoot', 'ProgramFiles', 'ProgramFiles(x86)', 'ProgramData'):
        folder = os.environ.get(key)
        if folder:
            folder = ntpath.normpath(folder).casefold().rstrip('\\')
            if value == folder or value.startswith(folder + '\\'):
                return True
    return bool(
        'appdata' in parts or (drive and parts == ['users']) or
        (drive and parts[0] in {
            'windows', 'program files', 'program files (x86)', 'programdata', '$recycle.bin',
            'system volume information', 'recovery', 'perflogs', 'msocache',
        })
    )


@lru_cache(maxsize=4)
def dependency_manifest(root=None) -> dict:
    manifest = (ROOT if root is None else Path(root)) / "dependencies/manifest.json"
    return json.loads(manifest.read_text(encoding="utf-8")) if manifest.is_file() else {}


def legacy_tool_paths() -> dict:
    return dependency_manifest().get("legacy_tool_paths", {})


def app_path(value, *, resolve_links=True) -> Path:
    """Resolve saved internal paths across APP_ROOT, DATA_ROOT, COMPONENTS_ROOT, and DEFAULT_JOBS_ROOT."""
    text = str(value if value is not None else '').strip().strip('"').strip()
    if not text or is_device_or_drive_relative(text):
        raise ValueError("路径为空或不是有效的绝对路径。")
    text = strip_extended_prefix(text)
    namespace, _, relative = text.partition('/')
    roots = {'@app': ROOT, '@data': DATA_ROOT, '@components': COMPONENTS_ROOT, '@jobs': DEFAULT_JOBS_ROOT}
    if namespace in roots:
        return _under(roots[namespace], relative, resolve_links=resolve_links)
    if text.startswith("@/"):
        rel = text[2:].replace('\\', '/').lstrip('/')
        if '..' in rel.split('/') or ':' in rel:
            raise ValueError('Path escapes its namespace')
        top = rel.split('/', 1)[0]
        if top == 'jobs':
            sub = rel.split('/', 1)[1] if '/' in rel else ''
            base = DEFAULT_JOBS_ROOT
            path = Path(os.path.abspath(base / sub if sub else base))
        else:
            if top in _DATA_TOP_PREFIXES:
                base = DATA_ROOT
            elif rel == 'dependencies/vocal2midi2':
                base = ROOT
            elif top in _COMPONENT_TOP_PREFIXES:
                selected = resolve_component_path(rel)
                base = COMPONENTS_ROOT if selected.is_relative_to(COMPONENTS_ROOT) else ROOT
            else:
                base = ROOT
            path = Path(os.path.abspath(base / rel))
        if resolve_links:
            path = path.resolve()
        if not path.is_relative_to(base.resolve() if resolve_links else base):
            raise ValueError("助手内部路径超出目录。")
        return path
    path = Path(text).expanduser()
    legacy = dependency_manifest().get("legacy_application_root")
    if legacy and path.is_absolute() and path.is_relative_to(Path(legacy)):
        rel = path.relative_to(Path(legacy)).as_posix()
        top = rel.split('/', 1)[0]
        if top == 'jobs':
            sub = rel.split('/', 1)[1] if '/' in rel else ''
            path = DEFAULT_JOBS_ROOT / sub if sub else DEFAULT_JOBS_ROOT
        elif top in _DATA_TOP_PREFIXES:
            path = DATA_ROOT / rel
        elif top in _COMPONENT_TOP_PREFIXES:
            path = resolve_component_path(rel)
        else:
            path = ROOT / rel
    return path.resolve() if resolve_links else Path(os.path.abspath(path))


@lru_cache(maxsize=16)
def resolved_root(root: Path) -> Path:
    return root.resolve()


def relative_file_stat(root, relative, verified_dirs):
    """Stat a relative path without following links below a trusted root."""
    parts = str(relative).replace('\\', '/').rstrip('/').split('/')
    if any(not part or part in ('.', '..') or ':' in part or part.endswith((' ', '.')) for part in parts):
        raise ValueError('组件路径超出安装目录。')
    path = root.joinpath(*parts)
    for directory in reversed(path.parents[:len(parts) - 1]):
        if directory in verified_dirs:
            continue
        native = native_path(directory)
        try:
            info = os.lstat(native)
        except (FileNotFoundError, NotADirectoryError):
            return path, None
        if is_link_reparse(info, native):
            raise ValueError('组件路径包含链接或目录联接。')
        if not stat.S_ISDIR(info.st_mode):
            return path, None
        verified_dirs.add(directory)
    native = native_path(path)
    try:
        info = os.lstat(native)
    except (FileNotFoundError, NotADirectoryError):
        return path, None
    if is_link_reparse(info, native):
        raise ValueError('组件路径包含链接或目录联接。')
    return path, info


def saved_path(value, *, resolve_links=True) -> str:
    path = app_path(value, resolve_links=resolve_links)
    if str(value).partition('/')[0] in ('@app', '@data', '@components'):
        return str(value).replace('\\', '/')
    jobs_base = DEFAULT_JOBS_ROOT.resolve() if resolve_links else DEFAULT_JOBS_ROOT
    if path.is_relative_to(jobs_base):
        rel = path.relative_to(jobs_base).as_posix()
        return "@jobs" if rel == "." else f"@jobs/{rel}"
    targets = [base.resolve() if resolve_links else base for base in (COMPONENTS_ROOT, DATA_ROOT, ROOT)]
    for target in sorted(set(targets), key=lambda item: len(item.parts), reverse=True):
        if path.is_relative_to(target):
            rel = path.relative_to(target).as_posix()
            legacy = '@/' + rel
            if not LAYOUT.mode.startswith('split_') and app_path(legacy, resolve_links=resolve_links) == path:
                return legacy
            prefix = ('@components', '@data', '@app')[targets.index(target)]
            return prefix if rel == '.' else f'{prefix}/{rel}'
    return str(path)


def environment_value(name: str, default=None):
    """Prefer VWA environment names and accept released BVWA callers."""
    if name in os.environ:
        return os.environ[name]
    legacy = "B" + name if name.startswith("VWA_") else name
    return os.environ.get(legacy, default)


def canonical_kind(value):
    """Compare saved legacy record types without rewriting their signed bytes."""
    return "vwa." + value[5:] if isinstance(value, str) and value.startswith("bvwa.") else value
