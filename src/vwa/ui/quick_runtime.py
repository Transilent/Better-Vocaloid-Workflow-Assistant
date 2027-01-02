"""Process-local Qt 6 runtime selection and the shared desktop instance lock."""

from __future__ import annotations

import os
from pathlib import Path

from vwa.app.vwa_io import installation_version_data
import sys
from types import ModuleType
from typing import Any


# Respect explicit launch settings before any GUI panel loads NumPy or QtQml.
for _variable in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS'):
    os.environ.setdefault(_variable, str(min(4, os.cpu_count() or 4)))
# Qt 6.8–6.10 incremental QV4 GC (default non-zero time slice) can segfault
# (0xC0000005 in QV4::MarkStack::drain / Heap::Object) across PySide6
# QVariantMap re-evaluations and rapid page switches. Setting 0 keeps full
# synchronous GC without incremental mark-phase tearing.
os.environ.setdefault("QV4_GC_TIMELIMIT", "0")


QT6_VERSION = "6.10.3"
DEFAULT_RUNTIME = Path("runtime/qt6")
_QT5_PREFIX = 'dependencies/vocal2midi/python/lib/site-packages/'
_QT5_PACKAGES = ('pyqt5', 'pyqt_fluent_widgets-', 'qfluentwidgets', 'qframelesswindow', 'darkdetect')


def legacy_widget_runtime_file(name: str) -> bool:
    """The frozen inference manifest may still describe a published Qt 5 payload."""
    name = name.casefold()
    return name.startswith(_QT5_PREFIX) and name[len(_QT5_PREFIX):].split('/', 1)[0].startswith(_QT5_PACKAGES)


def installed_for_program_update(root) -> bool:
    """Only a canonical, installed Quick launcher can restart into an update."""
    root = Path(root)
    try:
        from vwa import resolve_layout_roots
        layout = resolve_layout_roots(root)
        root = layout.app_root
        version = installation_version_data(root)
        return (version.get('desktop_frontend') == 'quick' and version.get('qt_version') == QT6_VERSION
                and ((layout.install_root / 'VWA.exe').is_file() or (root / 'VWA.exe').is_file())
                and (root / DEFAULT_RUNTIME / 'PySide6/plugins/platforms/qwindows.dll').is_file())
    except (OSError, ValueError, AttributeError):
        return False

# These modules form the Quick host baseline. Keep the list limited to imports
# used by the application host so a trimmed runtime still fails for a concrete
# missing page dependency rather than an unrelated Qt feature.
_QML_MODULES = (
    "QtQml",
    "QtQuick",
    "QtQuick.Window",
    "QtQuick.Layouts",
    "QtQuick.Templates",
    "QtQuick.Controls",
    "QtQuick.Controls.Basic",
    "QtQuick.Dialogs",
    "QtQuick.Effects",
    "QtQuick.Shapes",
)
_MIXED_QT_MODULE_PREFIXES = ("PyQt5", "PyQt6", "PySide2")
_DLL_DIRECTORY_HANDLES: dict[Path, Any] = {}


def _module_file(module: ModuleType) -> Path | None:
    filename = getattr(module, "__file__", None)
    return Path(filename).resolve() if filename else None


def _check_loaded_module(name: str, expected: Path) -> None:
    module = sys.modules.get(name)
    if module is None:
        return
    actual = _module_file(module)
    if actual is None or not actual.is_relative_to(expected):
        raise RuntimeError(
            f"{name} was already imported from {actual or 'an unknown location'}; "
            f"refusing to mix Qt runtimes with {expected}"
        )


def _check_no_mixed_qt() -> None:
    mixed = sorted(
        name for name in sys.modules
        if any(name == prefix or name.startswith(prefix + ".") for prefix in _MIXED_QT_MODULE_PREFIXES)
    )
    if mixed:
        raise RuntimeError(
            "Quick startup found another Qt binding already loaded in this process: "
            + ", ".join(mixed[:6])
        )


def _require_file(path: Path, label: str) -> None:
    if not path.is_file():
        raise RuntimeError(f"Quick runtime is missing {label}: {path}")


def _check_version(module: ModuleType, name: str) -> None:
    version = getattr(module, "__version__", None)
    if version != QT6_VERSION:
        raise RuntimeError(
            f"Quick runtime requires {name} {QT6_VERSION}, found {version or 'an unknown version'}"
        )


def _prepend_path(value: str) -> None:
    entries = [entry for entry in os.environ.get("PATH", "").split(os.pathsep) if entry]
    normalized = os.path.normcase(os.path.abspath(value))
    entries = [entry for entry in entries if os.path.normcase(os.path.abspath(entry)) != normalized]
    os.environ["PATH"] = os.pathsep.join([value, *entries])


def configure_quick_runtime(root, override=None, *, software: bool = False) -> Path:
    """Select one process-local PySide6 runtime and return its resolved root.

    ``root`` is the application root. The default location is
    ``<root>/runtime/qt6``; an override must be an explicit absolute path. All
    path variables are replaced instead of appended so an inherited PyQt5 or
    different Qt 6 installation cannot supply plugins or QML modules.
    """

    if override is None:
        runtime = (Path(root).resolve() / DEFAULT_RUNTIME).resolve()
    else:
        requested = Path(override).expanduser()
        if not requested.is_absolute():
            raise ValueError(f"Quick runtime override must be an absolute path: {override}")
        runtime = requested.resolve()

    pyside = runtime / "PySide6"
    shiboken = runtime / "shiboken6"
    plugins = pyside / "plugins"
    qml = pyside / "qml"
    if not runtime.is_dir():
        raise RuntimeError(f"Quick runtime does not exist: {runtime}")
    if not pyside.is_dir() or not shiboken.is_dir():
        raise RuntimeError(f"Quick runtime must contain PySide6 and shiboken6: {runtime}")
    _require_file(plugins / "platforms/qwindows.dll", "the Windows platform plugin")
    _require_file(qml / "QtQml/qmldir", "the QtQml QML module")
    for uri in _QML_MODULES:
        _require_file(qml / Path(*uri.split(".")) / "qmldir", f"the {uri} QML module")

    _check_no_mixed_qt()
    _check_loaded_module("PySide6", pyside)
    _check_loaded_module("shiboken6", shiboken)

    runtime_entry = str(runtime)
    while runtime_entry in sys.path:
        sys.path.remove(runtime_entry)
    sys.path.insert(0, runtime_entry)

    if os.name == "nt" and hasattr(os, "add_dll_directory"):
        for folder in (pyside, shiboken):
            if folder not in _DLL_DIRECTORY_HANDLES:
                _DLL_DIRECTORY_HANDLES[folder] = os.add_dll_directory(str(folder))
    dll_folders = (runtime, pyside, shiboken)
    if (pyside / "bin").is_dir():
        dll_folders += (pyside / "bin",)
    for folder in reversed(dll_folders):
        _prepend_path(str(folder))

    from vwa.app.vwa_paths import strip_extended_prefix
    os.environ["QT_PLUGIN_PATH"] = strip_extended_prefix(plugins)
    os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = strip_extended_prefix(plugins / "platforms")
    os.environ["QML2_IMPORT_PATH"] = strip_extended_prefix(qml)
    os.environ["QML_IMPORT_PATH"] = strip_extended_prefix(qml)
    # Qt 6.8–6.10 incremental QV4 GC (default non-zero time slice) can segfault
    # (0xC0000005 in QV4::MarkStack::drain / Heap::Object) across PySide6
    # QVariantMap re-evaluations and rapid page switches. Setting 0 keeps full
    # synchronous GC without incremental mark-phase tearing.
    os.environ.setdefault("QV4_GC_TIMELIMIT", "0")
    if software:
        os.environ["QT_QUICK_BACKEND"] = "software"
    else:
        os.environ.pop("QT_QUICK_BACKEND", None)

    import PySide6
    import shiboken6
    from PySide6 import QtQml, QtQuick, QtQuickControls2  # noqa: F401
    from PySide6.QtCore import qVersion
    from PySide6.QtGui import QGuiApplication  # noqa: F401
    from PySide6.QtQml import QQmlApplicationEngine  # noqa: F401
    from PySide6.QtQuickControls2 import QQuickStyle  # noqa: F401

    _check_version(PySide6, "PySide6")
    _check_version(shiboken6, "shiboken6")
    if qVersion() != QT6_VERSION:
        raise RuntimeError(
            f"Quick runtime requires Qt {QT6_VERSION}, its native library reports {qVersion()}"
        )
    return runtime


class _ApplicationLock:
    """Guard holding the per-installation single-instance QLockFile."""

    def __init__(self, locks):
        self._locks = list(locks)

    def unlock(self):
        for lock in reversed(self._locks):
            try:
                lock.unlock()
            except RuntimeError:
                pass
        self._locks.clear()

    def release(self):
        self.unlock()


def clear_graphics_probe(root=None) -> None:
    """Delete startup-probe.json so the next launch retries hardware rendering."""
    from vwa import APP_ROOT
    from vwa.app.vwa_paths import effective_data_root

    target = effective_data_root(APP_ROOT) if root is None else Path(root)
    try:
        (target.resolve() / "cache/startup-probe.json").unlink(missing_ok=True)
    except OSError:
        pass


def local_file_url(path):
    """Build a Qt local-file QUrl safely after stripping any Windows \\\\?\\ prefix."""
    from PySide6.QtCore import QUrl
    from vwa.app.vwa_paths import strip_extended_prefix

    return QUrl.fromLocalFile(strip_extended_prefix(path))


def _win_process_cmdline(pid: int) -> str:
    """Best-effort read of another Windows process's command line via PEB (returns '' on failure)."""
    if os.name != "nt" or pid <= 0:
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.ReadProcessMemory.argtypes = (
            wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
        )
        kernel32.ReadProcessMemory.restype = wintypes.BOOL

        class _PBI(ctypes.Structure):
            _fields_ = [
                ("ExitStatus", ctypes.c_void_p),
                ("PebBaseAddress", ctypes.c_void_p),
                ("AffinityMask", ctypes.c_void_p),
                ("BasePriority", ctypes.c_void_p),
                ("UniqueProcessId", ctypes.c_void_p),
                ("InheritedFromUniqueProcessId", ctypes.c_void_p),
            ]

        class _UnicodeString(ctypes.Structure):
            _fields_ = [
                ("Length", wintypes.USHORT),
                ("MaximumLength", wintypes.USHORT),
                ("Buffer", ctypes.c_void_p),
            ]

        # PROCESS_QUERY_INFORMATION (0x0400) | PROCESS_VM_READ (0x0010)
        handle = kernel32.OpenProcess(0x0410, False, int(pid))
        if not handle:
            return ""
        try:
            pbi = _PBI()
            ret_len = wintypes.ULONG(0)
            status = ntdll.NtQueryInformationProcess(handle, 0, ctypes.byref(pbi), ctypes.sizeof(pbi), ctypes.byref(ret_len))
            if status != 0 or not pbi.PebBaseAddress:
                return ""
            ptr_size = ctypes.sizeof(ctypes.c_void_p)
            peb_params_offset = 0x20 if ptr_size == 8 else 0x10
            cmdline_offset = 0x70 if ptr_size == 8 else 0x40
            params_ptr = ctypes.c_void_p(0)
            read = ctypes.c_size_t(0)
            if not kernel32.ReadProcessMemory(
                handle, ctypes.c_void_p(int(pbi.PebBaseAddress) + peb_params_offset),
                ctypes.byref(params_ptr), ptr_size, ctypes.byref(read),
            ) or not params_ptr.value:
                return ""
            ustr = _UnicodeString()
            if not kernel32.ReadProcessMemory(
                handle, ctypes.c_void_p(int(params_ptr.value) + cmdline_offset),
                ctypes.byref(ustr), ctypes.sizeof(ustr), ctypes.byref(read),
            ) or not ustr.Buffer or not ustr.Length:
                return ""
            byte_len = min(int(ustr.Length), 65534)
            buf = ctypes.create_string_buffer(byte_len)
            if not kernel32.ReadProcessMemory(
                handle, ctypes.c_void_p(int(ustr.Buffer)), buf, byte_len, ctypes.byref(read),
            ):
                return ""
            return buf.raw[: read.value].decode("utf-16-le", errors="ignore")
        finally:
            kernel32.CloseHandle(handle)
    except (OSError, ValueError, TypeError, AttributeError):
        return ""


def _is_live_vwa_desktop_pid(pid: int, hostname: str = "") -> bool:
    """Return True only if *pid* on this host is a live VWA desktop process (not recycled/MCP/foreign)."""
    import socket

    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0 or pid == os.getpid():
        return False
    if hostname:
        local_host = socket.gethostname()
        if hostname.strip().casefold() != local_host.strip().casefold():
            return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel32.QueryFullProcessImageNameW.argtypes = (
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
        )
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            exit_code = wintypes.DWORD(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) or exit_code.value != 259:
                return False
            buf = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buf))
            if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return False
            exe_name = Path(buf.value).name.casefold()
        finally:
            kernel32.CloseHandle(handle)
        if exe_name in ("vwa.exe", "bvwa.exe"):
            return True
        if exe_name in ("python.exe", "pythonw.exe"):
            cmdline = _win_process_cmdline(pid).casefold()
            if "vwa.mcp.server" in cmdline or "mcp/server.py" in cmdline or "mcp\\server.py" in cmdline:
                return False
            if cmdline and not any(tok in cmdline for tok in ("vwa", "launch.py", "quick_app")):
                return False
            return True
        return False
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def acquire_application_lock(root, *, is_live_peer=None):
    """Acquire the single-instance lock under <data_root>/cache/VWA.lock via Qt 6 QLockFile."""
    from PySide6.QtCore import QLockFile
    from vwa.app.vwa_paths import strip_extended_prefix

    folder = Path(root).resolve() / "cache"
    folder.mkdir(parents=True, exist_ok=True)
    held = []
    for name in ("VWA.lock",):
        lock_file = folder / name
        lock = QLockFile(strip_extended_prefix(lock_file))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            # Power loss, recycled PIDs, foreign hostnames, or background MCP servers
            # can leave a VWA.lock that Qt's staleLockTime(0) never auto-reclaims.
            recovered = False
            info_valid = False
            lock_pid = 0
            lock_host = ""
            try:
                info = lock.getLockInfo()
                if isinstance(info, tuple) and len(info) >= 3:
                    info_valid = bool(info[0])
                    lock_pid = int(info[1] or 0)
                    lock_host = str(info[2] or "")
                else:
                    info_valid = bool(info)
            except Exception:
                info_valid = False
            owner_alive = info_valid and _is_live_vwa_desktop_pid(lock_pid, lock_host)
            if not owner_alive:
                live = False
                if callable(is_live_peer):
                    try:
                        live = bool(is_live_peer())
                    except Exception:
                        live = False
                if not live:
                    try:
                        lock.removeStaleLockFile()
                    except (OSError, RuntimeError, AttributeError):
                        pass
                    try:
                        if lock_file.is_file():
                            lock_file.unlink(missing_ok=True)
                    except OSError:
                        pass
                    recovered = bool(lock.tryLock(0))
            if not recovered:
                for previous in reversed(held):
                    previous.unlock()
                return None
        held.append(lock)
    return _ApplicationLock(held)
