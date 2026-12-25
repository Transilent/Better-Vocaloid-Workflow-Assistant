"""Application source package and installation/data/component path layers."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Mapping

SOURCE_ROOT = Path(__file__).resolve().parent.parent
APP_ROOT = SOURCE_ROOT.parent


@dataclass(frozen=True)
class LayoutRoots:
    """Resolved root directories separating immutable code from mutable user data & AI components."""
    mode: str                 # 'flat' | 'velopack_portable' | 'velopack_installed' | 'split'
    app_root: Path            # Immutable code, assets, runtime/qt6, core python (Velopack: current\)
    data_root: Path           # Mutable user config, cache, presets, logs (survives updates & Setup reruns)
    components_root: Path     # Dynamically installed AI models & optional runtimes (survives updates)
    default_jobs_root: Path   # Default user song-jobs folder (outside AppData so validate_job_root accepts it)

    @property
    def is_split(self) -> bool:
        return self.data_root != self.app_root or self.components_root != self.app_root


def _env_get(env: Mapping[str, str], name: str) -> str:
    value = env.get(name)
    if not value and name.startswith('VWA_'):
        value = env.get('B' + name)
    return (value or '').strip()


def resolve_layout_roots(app_root: Path | str | None = None,
                         env: Mapping[str, str] | None = None) -> LayoutRoots:
    """Resolve immutable APP_ROOT vs persistent DATA_ROOT / COMPONENTS_ROOT / DEFAULT_JOBS_ROOT.

    In dev checkouts and legacy flat portable installs, all roots equal APP_ROOT (100% backward-compatible).
    Under Velopack (`<InstallRoot>/current/` with sibling `Update.exe`):
      - Portable mode (`.portable` marker beside `Update.exe`): data lives in `<InstallRoot>/data`.
      - Installed mode (no `.portable`): data lives in `%LocalAppData%/VWA-Data` (outside `<InstallRoot>`,
        proven in Stage 0 PoC to survive re-running `Setup.exe`), and default jobs live in `Documents/VWA/jobs`.
    Explicit environment variables (`VWA_DATA_DIR`, `VWA_COMPONENTS_DIR`, `VWA_JOBS_DIR`) always win.
    """
    env_map = os.environ if env is None else env
    base = Path(os.path.abspath(APP_ROOT if app_root is None else Path(app_root)))

    explicit_data = _env_get(env_map, 'VWA_DATA_DIR')
    explicit_comp = _env_get(env_map, 'VWA_COMPONENTS_DIR')
    explicit_jobs = _env_get(env_map, 'VWA_JOBS_DIR')
    explicit_desktop = _env_get(env_map, 'VWA_DESKTOP_ROOT')
    desktop = Path(os.path.abspath(Path(explicit_desktop).expanduser())) if explicit_desktop else None
    py_markers = ('dependencies/vocal2midi/python/python.exe', 'runtime/python/python.exe')
    cross_tree = bool(desktop and desktop != base
                      and not any((base / m).is_file() for m in py_markers)
                      and any((desktop / m).is_file() for m in py_markers))

    is_velopack = base.name.lower() == 'current' and (base.parent / 'Update.exe').is_file()
    is_velopack_portable = is_velopack and (base.parent / '.portable').is_file()

    if explicit_data:
        mode = ('velopack_portable' if is_velopack_portable
                else 'velopack_installed' if is_velopack
                else 'split')
        data_root = Path(os.path.abspath(Path(explicit_data).expanduser()))
    elif is_velopack_portable:
        mode = 'velopack_portable'
        data_root = base.parent / 'data'
    elif is_velopack:
        mode = 'velopack_installed'
        local_app = _env_get(env_map, 'LOCALAPPDATA')
        local_base = Path(os.path.abspath(local_app)) if local_app else (Path.home() / 'AppData' / 'Local')
        data_root = local_base / 'VWA-Data'
    elif cross_tree:
        mode = 'split'
        data_root = desktop
    else:
        mode = 'flat'
        data_root = base

    if explicit_comp:
        components_root = Path(os.path.abspath(Path(explicit_comp).expanduser()))
    elif cross_tree:
        components_root = desktop
    elif data_root != base:
        components_root = data_root / 'components-data'
    else:
        components_root = base

    if explicit_jobs:
        default_jobs_root = Path(os.path.abspath(Path(explicit_jobs).expanduser()))
    elif mode == 'velopack_portable':
        default_jobs_root = base.parent / 'jobs'
    elif mode == 'velopack_installed' or (mode == 'split' and any(part.casefold() == 'appdata' for part in data_root.parts)):
        user_profile = _env_get(env_map, 'USERPROFILE')
        home = Path(os.path.abspath(user_profile)) if user_profile else Path.home()
        default_jobs_root = home / 'Documents' / 'VWA' / 'jobs'
    else:
        default_jobs_root = data_root / 'jobs'

    return LayoutRoots(
        mode=mode,
        app_root=base,
        data_root=data_root,
        components_root=components_root,
        default_jobs_root=default_jobs_root,
    )


LAYOUT = resolve_layout_roots(APP_ROOT)
DATA_ROOT = LAYOUT.data_root
COMPONENTS_ROOT = LAYOUT.components_root
DEFAULT_JOBS_ROOT = LAYOUT.default_jobs_root


def installation_file(root, name):
    """Find source-checkout metadata or the installed portable equivalent."""
    root = Path(root)
    installed = root / name
    return installed if installed.is_file() else root / 'packaging' / name
