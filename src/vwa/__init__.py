"""Application source package and installation/data/component path layers."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Mapping

SOURCE_ROOT = Path(__file__).resolve().parent.parent
APP_ROOT = SOURCE_ROOT.parent


@dataclass(frozen=True)
class LayoutRoots:
    """Resolved root directories separating immutable code from mutable user data & AI components."""
    mode: str                 # flat, split, split_portable, split_installed or legacy Velopack
    app_root: Path            # Immutable code, assets, runtime/qt6, core python (Velopack: current\)
    data_root: Path           # Mutable user config, cache, presets, logs (survives updates & Setup reruns)
    components_root: Path     # Dynamically installed AI models & optional runtimes (survives updates)
    default_jobs_root: Path   # Default user song-jobs folder (outside AppData so validate_job_root accepts it)

    install_root: Path = APP_ROOT
    maintenance_root: Path = APP_ROOT / '.vwa'

    @property
    def is_split(self) -> bool:
        return self.data_root != self.app_root or self.components_root != self.app_root


def _env_get(env: Mapping[str, str], name: str) -> str:
    value = env.get(name)
    if not value and name.startswith('VWA_'):
        value = env.get('B' + name)
    return (value or '').strip()


def _is_unsafe_default_jobs_root(path: Path, env: Mapping[str, str]) -> bool:
    """Return True if a candidate default jobs root would be rejected by validate_job_root."""
    import ntpath

    text = str(path)
    if text.upper().startswith('\\\\?\\UNC\\'):
        text = '\\\\' + text[8:]
    elif text.startswith('\\\\?\\'):
        text = text[4:]
    normalized = ntpath.normpath(text).replace('/', '\\')
    if normalized.startswith('\\\\'):
        return True
    drive, suffix = ntpath.splitdrive(normalized)
    if (len(drive) == 2 and drive[1] == ':' and suffix == '\\') or text == '/':
        return True
    folded = normalized.casefold()
    for key in ('SystemRoot', 'ProgramFiles', 'ProgramFiles(x86)', 'ProgramData', 'APPDATA', 'LOCALAPPDATA'):
        folder = (env.get(key) or '').strip()
        if folder:
            folder = ntpath.normpath(folder).casefold().rstrip('\\')
            if folded == folder or folded.startswith(folder + '\\'):
                return True
    parts = [p for p in suffix.casefold().strip('\\').split('\\') if p]
    if drive and parts == ['users']:
        return True
    if drive and len(parts) >= 3 and parts[0] == 'users' and parts[2] == 'appdata':
        return True
    for key in ('TEMP', 'TMP'):
        folder = env.get(key)
        if folder and folded.startswith(ntpath.normpath(folder).casefold().rstrip('\\') + '\\'):
            return True
    return bool(drive and parts and parts[0] in {
        'windows', 'program files', 'program files (x86)', 'programdata', '$recycle.bin',
        'system volume information', 'recovery', 'perflogs', 'msocache',
    })


_SPLIT_NAMES = dict(app='app', data='data', components='components-data', jobs='jobs',
                    maintenance='.vwa', launcher='VWA.exe', setup='VWA-Setup.exe')


def _layout_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate layout key')
    return result


def _split_layout(base: Path):
    install = base.parent if base.name.lower() == 'app' and os.path.lexists(base.parent / 'layout.json') else base
    marker = install / 'layout.json'
    if not os.path.lexists(marker):
        return None
    try:
        if marker.is_symlink() or not marker.is_file():
            raise ValueError('invalid marker')
        layout = json.loads(marker.read_text(encoding='utf-8-sig'), object_pairs_hook=_layout_object)
        if (not isinstance(layout, dict) or type(layout.get('schema')) is not int or layout['schema'] != 2
                or layout.get('product') != 'Transilent.VWA' or layout.get('mode') not in ('user', 'portable')):
            raise ValueError('unsupported schema, product or mode')
        _LINKABLE_SPLIT_KEYS = frozenset({'data', 'components', 'jobs'})
        for key, name in _SPLIT_NAMES.items():
            path = install / name
            if layout.get(key) != name:
                raise ValueError(f'invalid {key} path')
            is_link = path.is_symlink() or path.is_junction()
            if key in _LINKABLE_SPLIT_KEYS:
                if path.exists() and path.is_file():
                    raise ValueError(f'invalid {key} path')
                continue
            if (is_link
                    or (path.exists() and path.is_file() != (key in ('launcher', 'setup')))
                    or path.resolve() != install.resolve() / name):
                raise ValueError(f'invalid {key} path')
    except (OSError, ValueError, RuntimeError) as error:
        raise ValueError(f'Invalid layout.json at {install}: {error}') from error
    return install, layout['mode'], layout.get('effective_jobs_root')


def resolve_layout_roots(app_root: Path | str | None = None,
                         env: Mapping[str, str] | None = None) -> LayoutRoots:
    """Resolve immutable APP_ROOT vs persistent DATA_ROOT / COMPONENTS_ROOT / DEFAULT_JOBS_ROOT.

    In Split Layout v2 (`layout.json` schema=2), immutable code lives in `app/`, user data in `data/`,
    AI models in `components-data/`, and maintenance state in `.vwa/`.
    In dev checkouts and legacy flat portable installs, all roots equal APP_ROOT.
    Legacy `<InstallRoot>/current/` + `Update.exe` directories are recognized passively as migration
    sources only (the Velopack update runtime is retired).
    Explicit environment variables (`VWA_DATA_DIR`, `VWA_COMPONENTS_DIR`, `VWA_JOBS_DIR`) always win.
    """
    env_map = os.environ if env is None else env
    base = Path(os.path.abspath(APP_ROOT if app_root is None else Path(app_root)))

    override = _env_get(env_map, 'VWA_INSTALL_ROOT') if app_root is None else ''
    if override:
        base = Path(os.path.abspath(Path(override).expanduser()))
    split = _split_layout(base)
    if override and (not split or split[0] != base):
        raise ValueError(f'Invalid VWA_INSTALL_ROOT: {base}')
    if split:
        base = split[0] / 'app'
    explicit_data = _env_get(env_map, 'VWA_DATA_DIR')
    explicit_comp = _env_get(env_map, 'VWA_COMPONENTS_DIR')
    explicit_jobs = _env_get(env_map, 'VWA_JOBS_DIR')
    explicit_desktop = _env_get(env_map, 'VWA_DESKTOP_ROOT')
    desktop = Path(os.path.abspath(Path(explicit_desktop).expanduser())) if explicit_desktop else None
    desktop_layout = _split_layout(desktop) if desktop and not split else None
    if desktop_layout:
        desktop = desktop_layout[0] / 'app'
    py_markers = ('dependencies/vocal2midi/python/python.exe', 'runtime/python/python.exe')
    cross_tree = bool(not split and desktop and desktop != base
                      and not any((base / m).is_file() for m in py_markers)
                      and any((desktop / m).is_file() for m in py_markers))

    is_velopack = base.name.lower() == 'current' and (base.parent / 'Update.exe').is_file()
    is_velopack_portable = is_velopack and (base.parent / '.portable').is_file()

    install = split[0] if split else base.parent if is_velopack else base
    if split:
        mode = 'split_portable' if split[1] == 'portable' else 'split_installed'
        data_root = Path(explicit_data).expanduser().absolute() if explicit_data else install / 'data'
    elif explicit_data:
        mode = ('velopack_portable' if is_velopack_portable
                else 'velopack_installed' if is_velopack
                else 'split')
        data_root = Path(os.path.abspath(Path(explicit_data).expanduser()))
    elif cross_tree:
        mode = 'split'
        data_root = desktop_layout[0] / 'data' if desktop_layout else desktop
    elif is_velopack_portable:
        mode = 'velopack_portable'
        data_root = base.parent / 'data'
    elif is_velopack:
        mode = 'velopack_installed'
        local_app = _env_get(env_map, 'LOCALAPPDATA')
        local_base = Path(os.path.abspath(local_app)) if local_app else (Path.home() / 'AppData' / 'Local')
        data_root = local_base / 'VWA-Data'
    else:
        mode = 'flat'
        data_root = base

    if explicit_comp:
        components_root = Path(os.path.abspath(Path(explicit_comp).expanduser()))
    elif split:
        components_root = install / 'components-data'
    elif cross_tree:
        components_root = desktop_layout[0] / 'components-data' if desktop_layout else desktop
    elif data_root != base:
        components_root = data_root / 'components-data'
    else:
        components_root = base

    if explicit_jobs:
        default_jobs_root = Path(os.path.abspath(Path(explicit_jobs).expanduser()))
    else:
        user_profile = _env_get(env_map, 'USERPROFILE')
        home = Path(os.path.abspath(user_profile)) if user_profile else Path.home()
        documents_jobs = home / 'Documents' / 'VWA' / 'jobs'
        active_split = split or (desktop_layout if cross_tree else None)
        if active_split:
            local_jobs = active_split[0] / 'jobs'
            candidate_jobs = local_jobs if active_split[1] == 'portable' else documents_jobs
            try:
                if local_jobs.is_dir() and any(local_jobs.iterdir()):
                    candidate_jobs = local_jobs
                layout_jobs = active_split[2]
                if active_split[1] == 'user' and isinstance(layout_jobs, str) and Path(layout_jobs).is_absolute():
                    candidate_jobs = Path(layout_jobs)
                receipt = active_split[0] / '.vwa/install.json'
                if active_split[1] == 'user' and receipt.is_file():
                    doc = json.loads(receipt.read_text(encoding='utf-8-sig'))
                    declared = doc.get('effective_jobs_root') if isinstance(doc, dict) else None
                    if isinstance(declared, str) and Path(declared).is_absolute():
                        candidate_jobs = Path(declared)
            except (OSError, ValueError):
                candidate_jobs = local_jobs if local_jobs.is_dir() else candidate_jobs
        elif mode in ('velopack_portable', 'split_portable'):
            candidate_jobs = base.parent / 'jobs'
        elif mode in ('velopack_installed', 'split_installed'):
            candidate_jobs = documents_jobs
        else:
            candidate_jobs = data_root / 'jobs'
        # Portable/flat installs extracted under Program Files, AppData, Temp
        # (e.g. launching directly from an archive tool), or UNC paths must not
        # pick a default jobs root that validate_job_root() immediately rejects.
        if (candidate_jobs != documents_jobs
                and _is_unsafe_default_jobs_root(candidate_jobs, env_map)
                and not _is_unsafe_default_jobs_root(documents_jobs, env_map)):
            default_jobs_root = documents_jobs
        else:
            default_jobs_root = candidate_jobs

    return LayoutRoots(
        mode=mode, install_root=install, maintenance_root=install / ".vwa",
        app_root=base,
        data_root=data_root,
        components_root=components_root,
        default_jobs_root=default_jobs_root,
    )


LAYOUT = resolve_layout_roots()
APP_ROOT = LAYOUT.app_root
INSTALL_ROOT = LAYOUT.install_root
MAINTENANCE_ROOT = LAYOUT.maintenance_root
DATA_ROOT = LAYOUT.data_root
COMPONENTS_ROOT = LAYOUT.components_root
DEFAULT_JOBS_ROOT = LAYOUT.default_jobs_root


def installation_file(root, name):
    """Find source-checkout metadata or the installed portable equivalent."""
    root = Path(root)
    installed = root / name
    return installed if installed.is_file() else root / 'packaging' / name
