"""Zero-cycle application path, manifest, and environment helpers."""
from __future__ import annotations

from functools import lru_cache
import json
import ntpath
import os
from pathlib import Path
import stat

from vwa import APP_ROOT as ROOT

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
    """Resolve saved internal paths, including pre-consolidation history."""
    text = str(value if value is not None else '').strip().strip('"').strip()
    if not text or is_device_or_drive_relative(text):
        raise ValueError("路径为空或不是有效的绝对路径。")
    text = strip_extended_prefix(text)
    if text.startswith("@/"):
        path = Path(os.path.abspath(ROOT / text[2:]))
        if resolve_links:
            path = path.resolve()
        if not path.is_relative_to(ROOT):
            raise ValueError("助手内部路径超出目录。")
        return path
    path = Path(text).expanduser()
    legacy = dependency_manifest().get("legacy_application_root")
    if legacy and path.is_absolute() and path.is_relative_to(Path(legacy)):
        path = ROOT / path.relative_to(Path(legacy))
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
    return "@/" + path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else str(path)


def environment_value(name: str, default=None):
    """Prefer VWA environment names and accept released BVWA callers."""
    if name in os.environ:
        return os.environ[name]
    legacy = "B" + name if name.startswith("VWA_") else name
    return os.environ.get(legacy, default)


def canonical_kind(value):
    """Compare saved legacy record types without rewriting their signed bytes."""
    return "vwa." + value[5:] if isinstance(value, str) and value.startswith("bvwa.") else value
