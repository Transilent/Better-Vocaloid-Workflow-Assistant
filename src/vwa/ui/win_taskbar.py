"""Windows taskbar progress (ITaskbarList3) and attention flash via stdlib ctypes.

Zero external dependencies, zero Qt imports, and guaranteed safe no-op on
non-Windows platforms, headless/offscreen runs, or when COM is unavailable.

Attention policy (Issue C)
--------------------------
Taskbar progress only follows user-facing operations.  ``bind(controller)``
prefers ``controller.taskbarOperations`` (already filtered by the backend to
exclude quiet lanes such as task scans, detail reads and component catalogs)
and falls back to ``controller.activeOperations`` for older controllers, where
known quiet operation kinds are filtered out locally as well.

Attention flashes are deliberately conservative:

* ``flash_attention()`` asks for a finite ``FLASHW_TRAY`` flash only.  It never
  sets ``FLASHW_TIMERNOFG`` or ``FLASHW_TIMER``, which would keep flashing until
  the window returns to the foreground.
* ``sync_operations()`` may flash at most once per busy -> idle/error
  transition, and only when the window is not foreground and the cooldown has
  elapsed.  A transition flashes when:
  - a user-facing operation failed (``has_recent_error`` while previously busy),
    regardless of how short the operation was; or
  - a user-facing task stayed busy for at least ``ATTENTION_MIN_BUSY_SECONDS``
    (default 3.0s, from monotonic busy time and/or the activity row's
    ``elapsed`` seconds).
  Short successful tasks and quiet/background work never flash.  An error
  state caused by a stale issue that was already present without a preceding
  busy period does not flash either.
* ``ATTENTION_COOLDOWN_SECONDS`` (default 4.0s) suppresses repeated flashes.
* ``VWA_TASKBAR_FLASH=0|false|off|no`` (case-insensitive) disables attention
  entirely while taskbar progress keeps working.  Attention is on by default.

Tests avoid real taskbar flashes by patching ``flash_attention`` or
``ctypes.windll.user32.FlashWindowEx``.  Policy helpers are intentionally
patchable: ``_is_foreground``, ``_is_attention_enabled``, ``_now``,
``_flash_not_allowed`` and ``_build_flash_info``.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import math
import os
import time
from typing import Any, Mapping, Sequence

_LOG = logging.getLogger(__name__)

# Module-level alias so tests can patch either ``win_taskbar.monotonic`` or
# ``time.monotonic``; ``_now`` honours both.
monotonic = time.monotonic
_REAL_MONOTONIC = monotonic

TBPF_NOPROGRESS = 0x0
TBPF_INDETERMINATE = 0x1
TBPF_NORMAL = 0x2
TBPF_ERROR = 0x4
TBPF_PAUSED = 0x8

FLASHW_TRAY = 0x00000002
# Retained for compatibility with older callers/static checks.  It is never
# passed to FlashWindowEx any more: combined with FLASHW_TRAY it keeps flashing
# until the window becomes foreground, ignoring uCount as a finite limit.
FLASHW_TIMERNOFG = 0x0000000C
CLSCTX_INPROC_SERVER = 0x1

# --- Attention policy defaults -------------------------------------------------
ATTENTION_MIN_BUSY_SECONDS = 3.0
ATTENTION_COOLDOWN_SECONDS = 4.0
ATTENTION_FLASH_COUNT = 2

_ATTENTION_DISABLED_ENV_VALUES = frozenset({'0', 'false', 'off', 'no', 'disable', 'disabled'})

# Operation kinds that belong to quiet background lanes.  Used as a defensive
# filter in sync_operations() and by the activeOperations compatibility fallback
# in bind(); real controllers expose taskbarOperations and the backend owns the
# authoritative lane filtering.
_QUIET_OPERATION_KINDS = frozenset({
    'scan', 'detail', 'details', 'catalog', 'component-scan', 'read',
    'log-read', 'preparation-log', 'preset-inspect', 'inspect', 'discovery',
    'update-check', 'connection-test', 'mixdown-audio-release', 'measure',
    'song-files', 'recent-songs', 'startup-check', 'startup-cleanup',
})


def _is_quiet_operation(operation: Any) -> bool:
    """Return True when an operation row clearly belongs to a quiet lane."""
    if not isinstance(operation, Mapping):
        return False
    if operation.get('userFacing') is False or operation.get('quietLane') is True:
        return True
    if operation.get('background') is True or operation.get('quiet_lane') is True:
        return True
    kind = str(operation.get('kind') or '').strip().lower()
    return bool(kind) and kind in _QUIET_OPERATION_KINDS


def _filter_user_operations(operations: Any) -> list:
    """Drop quiet-lane rows from an operation snapshot."""
    if not operations:
        return []
    try:
        return [row for row in operations if not _is_quiet_operation(row)]
    except TypeError:
        return []


def _max_activity_elapsed(operations: Sequence[Mapping[str, Any]]) -> float:
    """Largest ``elapsed`` (seconds) reported by the active user operations."""
    best = 0.0
    for operation in operations or ():
        if not isinstance(operation, Mapping):
            continue
        value = operation.get('elapsed')
        if value is None:
            continue
        try:
            seconds = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(seconds) and seconds > best:
            best = seconds
    return best


class _GUID(ctypes.Structure):
    _fields_ = [
        ('Data1', ctypes.c_ulong),
        ('Data2', ctypes.c_ushort),
        ('Data3', ctypes.c_ushort),
        ('Data4', ctypes.c_ubyte * 8),
    ]


class _FLASHWINFO(ctypes.Structure):
    _fields_ = [
        ('cbSize', wintypes.UINT),
        ('hwnd', wintypes.HWND),
        ('dwFlags', wintypes.DWORD),
        ('uCount', wintypes.UINT),
        ('dwTimeout', wintypes.DWORD),
    ]


_CLSID_TASKBAR_LIST = _GUID(
    0x56FDF344, 0xFD6D, 0x11D0,
    (ctypes.c_ubyte * 8)(0x95, 0x8A, 0x00, 0x60, 0x97, 0xC9, 0xA0, 0x90),
)
_IID_ITASKBAR_LIST3 = _GUID(
    0xEA1AFB91, 0x9E28, 0x4B86,
    (ctypes.c_ubyte * 8)(0x90, 0xE9, 0x9E, 0x9F, 0x8A, 0x5E, 0xEF, 0xAF),
)

_TASKBAR_CREATED_MSG_ID: int | None = None


def taskbar_created_message_id() -> int:
    """Return the registered Win32 'TaskbarButtonCreated' message ID (0 on non-Windows)."""
    global _TASKBAR_CREATED_MSG_ID
    if _TASKBAR_CREATED_MSG_ID is not None:
        return _TASKBAR_CREATED_MSG_ID
    if os.name != 'nt':
        _TASKBAR_CREATED_MSG_ID = 0
        return 0
    try:
        user32 = ctypes.WinDLL('user32', use_last_error=True)
        register_msg = user32.RegisterWindowMessageW
        register_msg.argtypes = (wintypes.LPCWSTR,)
        register_msg.restype = wintypes.UINT
        _TASKBAR_CREATED_MSG_ID = int(register_msg('TaskbarButtonCreated') or 0)
    except (OSError, AttributeError, ValueError):
        _TASKBAR_CREATED_MSG_ID = 0
    return _TASKBAR_CREATED_MSG_ID


def compute_taskbar_state(
    active_operations: Sequence[Mapping[str, Any]],
    *,
    has_recent_error: bool = False,
) -> tuple[str, int, int]:
    """Pure state reducer mapping active operations to (mode, completed, total)."""
    if active_operations:
        primary = active_operations[0]
        total = primary.get('total')
        done = primary.get('done')
        fraction = primary.get('fraction')
        if fraction is not None:
            try:
                pct = max(0, min(1000, int(round(float(fraction) * 1000.0))))
                return ('progress', pct, 1000)
            except (TypeError, ValueError):
                pass
        if total and done is not None:
            try:
                t_val = max(1, int(round(float(total))))
                d_val = max(0, min(t_val, int(round(float(done)))))
                return ('progress', d_val, t_val)
            except (TypeError, ValueError):
                pass
        return ('indeterminate', 0, 0)
    if has_recent_error:
        return ('error', 0, 0)
    return ('none', 0, 0)


class TaskbarProgress:
    """Thin ctypes wrapper around ITaskbarList3 for a single Win32 HWND."""

    def __init__(
        self,
        hwnd: int = 0,
        *,
        enabled: bool | None = None,
        attention_enabled: bool | None = None,
        min_busy_seconds: float = ATTENTION_MIN_BUSY_SECONDS,
        cooldown_seconds: float = ATTENTION_COOLDOWN_SECONDS,
        flash_count: int = ATTENTION_FLASH_COUNT,
    ):
        self._hwnd = int(hwnd or 0)
        if enabled is None:
            enabled = (
                os.name == 'nt'
                and self._hwnd != 0
                and os.environ.get('VWA_TESTING') != '1'
                and os.environ.get('QT_QPA_PLATFORM', '').lower() != 'offscreen'
            )
        self._enabled = bool(enabled and os.name == 'nt' and self._hwnd != 0)
        self._ptr = ctypes.c_void_p()
        self._vtable = None
        self._last_state: tuple[str, int, int] = ('none', 0, 0)
        self._was_busy = False
        # Attention bookkeeping: busy duration is monotonic time plus the
        # largest activity ``elapsed`` hint seen during the busy period.
        self._busy_started: float | None = None
        self._busy_elapsed_hint = 0.0
        self._last_flash_at: float | None = None
        # None follows VWA_TASKBAR_FLASH; True/False force the policy (tests or
        # a future user preference).
        self.attention_enabled: bool | None = (
            None if attention_enabled is None else bool(attention_enabled)
        )
        self.attention_min_busy_seconds = max(0.0, float(min_busy_seconds))
        self.attention_cooldown_seconds = max(0.0, float(cooldown_seconds))
        self.attention_flash_count = max(1, int(flash_count))
        self._connection = None
        self._closed = False
        if self._enabled:
            self._init_com()

    def _release_com(self) -> None:
        if self._ptr.value and self._vtable is not None:
            try:
                release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(self._vtable[2])
                release(self._ptr)
            except (OSError, ValueError) as exc:
                _LOG.debug('ITaskbarList3 Release ignored: %s', exc)
        self._ptr = ctypes.c_void_p()
        self._vtable = None

    def rebind(self, hwnd: int | None = None) -> bool:
        """Recreate ITaskbarList3 binding after Explorer restarts (TaskbarButtonCreated)."""
        if self._closed:
            return False
        if hwnd is not None:
            self._hwnd = int(hwnd or 0)
        if os.name != 'nt' or not self._hwnd:
            return False
        if os.environ.get('VWA_TESTING') == '1' or os.environ.get('QT_QPA_PLATFORM', '').lower() == 'offscreen':
            return False
        self._release_com()
        self._enabled = True
        self._init_com()
        if not self.active:
            return False
        mode, done, total = self._last_state
        if mode == 'progress':
            self._set_state(TBPF_NORMAL)
            self._set_value(done, total)
        elif mode == 'indeterminate':
            self._set_state(TBPF_INDETERMINATE)
        elif mode == 'error':
            self._set_state(TBPF_ERROR)
        else:
            self._set_state(TBPF_NOPROGRESS)
        return True

    @property
    def active(self) -> bool:
        return self._enabled and bool(self._ptr.value) and self._vtable is not None

    def _init_com(self) -> None:
        try:
            ole32 = ctypes.windll.ole32
            ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
            ole32.CoInitializeEx.restype = ctypes.HRESULT
            ole32.CoCreateInstance.argtypes = [
                ctypes.POINTER(_GUID), ctypes.c_void_p, wintypes.DWORD,
                ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p),
            ]
            ole32.CoCreateInstance.restype = ctypes.HRESULT
            ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
            hr = ole32.CoCreateInstance(
                ctypes.byref(_CLSID_TASKBAR_LIST),
                None,
                CLSCTX_INPROC_SERVER,
                ctypes.byref(_IID_ITASKBAR_LIST3),
                ctypes.byref(self._ptr),
            )
            if hr != 0 or not self._ptr.value:
                self._enabled = False
                return
            vtable_ptr = ctypes.cast(self._ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
            self._vtable = vtable_ptr
            hr_init = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p)(vtable_ptr[3])
            if hr_init(self._ptr) != 0:
                self.close()
        except (OSError, AttributeError, ValueError) as exc:
            _LOG.debug('ITaskbarList3 unavailable: %s', exc)
            self._enabled = False

    def _set_state(self, flags: int) -> None:
        if not self.active:
            return
        try:
            fn = ctypes.WINFUNCTYPE(
                ctypes.HRESULT, ctypes.c_void_p, wintypes.HWND, ctypes.c_int,
            )(self._vtable[10])
            fn(self._ptr, self._hwnd, int(flags))
        except (OSError, ValueError) as exc:
            _LOG.debug('SetProgressState ignored: %s', exc)

    def _set_value(self, completed: int, total: int) -> None:
        if not self.active:
            return
        try:
            fn = ctypes.WINFUNCTYPE(
                ctypes.HRESULT, ctypes.c_void_p, wintypes.HWND, ctypes.c_ulonglong, ctypes.c_ulonglong,
            )(self._vtable[9])
            fn(self._ptr, self._hwnd, max(0, int(completed)), max(1, int(total)))
        except (OSError, ValueError) as exc:
            _LOG.debug('SetProgressValue ignored: %s', exc)

    def set_progress(self, completed: int, total: int) -> None:
        self._last_state = ('progress', int(completed), int(total))
        self._set_state(TBPF_NORMAL)
        self._set_value(completed, total)

    def set_indeterminate(self) -> None:
        self._last_state = ('indeterminate', 0, 0)
        self._set_state(TBPF_INDETERMINATE)

    def set_error(self) -> None:
        self._last_state = ('error', 0, 0)
        self._set_state(TBPF_ERROR)

    def clear(self) -> None:
        self._last_state = ('none', 0, 0)
        self._set_state(TBPF_NOPROGRESS)

    # --- Attention policy helpers ---------------------------------------------

    def _now(self) -> float:
        """Monotonic clock for busy duration and cooldown (patchable)."""
        # Honour both ``win_taskbar.monotonic`` and ``time.monotonic`` patches.
        if monotonic is not _REAL_MONOTONIC:
            return float(monotonic())
        return float(time.monotonic())

    def _is_attention_enabled(self) -> bool:
        """Whether attention is on: explicit override or VWA_TASKBAR_FLASH."""
        if self.attention_enabled is not None:
            return bool(self.attention_enabled)
        raw = os.environ.get('VWA_TASKBAR_FLASH')
        if raw is None:
            return True
        return raw.strip().lower() not in _ATTENTION_DISABLED_ENV_VALUES

    def _is_foreground(self) -> bool:
        """True when this taskbar window is currently foreground (patchable)."""
        hwnd = int(self._hwnd or 0)
        if not hwnd or os.name != 'nt':
            return False
        try:
            user32 = ctypes.windll.user32
            try:
                user32.GetForegroundWindow.restype = wintypes.HWND
            except (AttributeError, TypeError):
                pass
            return int(user32.GetForegroundWindow() or 0) == hwnd
        except (OSError, AttributeError, ValueError, TypeError) as exc:
            _LOG.debug('GetForegroundWindow ignored: %s', exc)
            return False

    def _build_flash_info(self, count: int = ATTENTION_FLASH_COUNT) -> _FLASHWINFO:
        """Build the finite tray-only flash payload."""
        return _FLASHWINFO(
            cbSize=ctypes.sizeof(_FLASHWINFO),
            hwnd=self._hwnd,
            dwFlags=FLASHW_TRAY,
            uCount=max(1, int(count)),
            dwTimeout=0,
        )

    def _flash_not_allowed(self, now: float | None = None) -> bool:
        """True when policy must suppress a flash right now."""
        if self._closed or not self._is_attention_enabled():
            return True
        if self._is_foreground():
            return True
        if self._last_flash_at is not None:
            current = self._now() if now is None else now
            if (current - self._last_flash_at) < self.attention_cooldown_seconds:
                return True
        return False

    def _busy_seconds(self, now: float) -> float:
        """Elapsed busy time: monotonic time and/or activity elapsed hint."""
        elapsed = 0.0
        if self._busy_started is not None:
            elapsed = max(0.0, now - self._busy_started)
        return max(elapsed, self._busy_elapsed_hint)

    def _consider_attention(self, mode: str, was_busy: bool, duration: float, now: float) -> None:
        """Decide whether a busy -> idle/error transition deserves attention."""
        if not was_busy:
            # Error mode from a stale issue without a preceding busy period is
            # not a completion transition, so it must not flash.
            return
        if mode == 'error':
            reason = 'error'
        elif duration >= self.attention_min_busy_seconds:
            reason = 'long-task'
        else:
            return
        self._request_attention(reason, now)

    def _request_attention(self, reason: str = 'long-task', now: float | None = None) -> bool:
        """Apply foreground/cooldown/disable policy and flash once if allowed."""
        current = self._now() if now is None else float(now)
        if self._flash_not_allowed(current):
            _LOG.debug('taskbar attention skipped (%s)', reason)
            return False
        count = max(1, int(self.attention_flash_count))
        _LOG.debug('taskbar attention flash (%s, count=%d)', reason, count)
        self.flash_attention(count)
        self._last_flash_at = current
        return True

    def flash_attention(self, count: int = 2) -> bool:
        """Request a finite tray-only flash.

        This is the low-level primitive: policy (foreground, cooldown, user
        setting) is applied by ``_request_attention``/``sync_operations``.  It
        uses ``FLASHW_TRAY`` alone with a finite ``uCount`` and ``dwTimeout=0``;
        persistent timer flags are never set.  Returns True when FlashWindowEx
        was invoked.
        """
        if not self._enabled or not self._hwnd:
            return False
        try:
            info = self._build_flash_info(count)
            ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))
            return True
        except (OSError, AttributeError, TypeError, ValueError) as exc:
            _LOG.debug('FlashWindowEx ignored: %s', exc)
            return False

    def sync_operations(
        self,
        active_operations: Sequence[Mapping[str, Any]],
        *,
        has_recent_error: bool = False,
    ) -> None:
        """Apply a user-facing operation snapshot to progress and attention.

        Quiet-lane rows (task scans, detail reads, component catalogs, ...) are
        ignored defensively even if a caller passes them; ``bind`` already
        prefers the backend-filtered ``taskbarOperations``.  Progress state is
        deduplicated: identical snapshots do not touch COM.  Attention is
        evaluated only on actual busy -> idle/error transitions.
        """
        operations = _filter_user_operations(active_operations)
        mode, done, total = compute_taskbar_state(operations, has_recent_error=has_recent_error)
        busy = mode in ('progress', 'indeterminate')
        now = self._now()
        if busy:
            if not self._was_busy:
                self._busy_started = now
                self._busy_elapsed_hint = 0.0
            # Keep collecting the elapsed hint even while the visible state is
            # unchanged (e.g. indeterminate work reporting the same row).
            elapsed = _max_activity_elapsed(operations)
            if elapsed > self._busy_elapsed_hint:
                self._busy_elapsed_hint = elapsed
        if (mode, done, total) == self._last_state:
            return
        was_busy = self._was_busy
        duration = self._busy_seconds(now) if was_busy else 0.0
        if mode == 'progress':
            self.set_progress(done, total)
        elif mode == 'indeterminate':
            self.set_indeterminate()
        elif mode == 'error':
            self.set_error()
            self._consider_attention(mode, was_busy, duration, now)
        else:
            self.clear()
            self._consider_attention(mode, was_busy, duration, now)
        self._was_busy = busy
        if not busy:
            self._busy_started = None
            self._busy_elapsed_hint = 0.0

    def _controller_operations(self, controller) -> list:
        """User-facing operations from controller; taskbarOperations preferred."""
        try:
            operations = getattr(controller, 'taskbarOperations', None)
        except Exception:
            operations = None
        if callable(operations) and not isinstance(operations, (list, tuple)):
            try:
                operations = operations()
            except TypeError:
                operations = None
        if operations is not None:
            try:
                return list(operations)
            except TypeError:
                operations = None  # malformed property: fall back to activeOperations
        try:
            legacy = getattr(controller, 'activeOperations', ())
        except Exception as exc:
            _LOG.debug('Failed reading controller.activeOperations: %s', exc)
            return []
        if callable(legacy) and not isinstance(legacy, (list, tuple)):
            try:
                legacy = legacy()
            except TypeError:
                return []
        return _filter_user_operations(legacy)

    def _disconnect(self) -> None:
        connection = self._connection
        self._connection = None
        if connection is None:
            return
        signal, sync = connection
        try:
            signal.disconnect(sync)
        except (RuntimeError, TypeError, AttributeError, ValueError):
            pass

    def bind(self, controller) -> None:
        """Follow controller activity; only user-facing operations drive attention."""
        self._disconnect()

        def sync():
            try:
                issue = getattr(controller, 'latestOperationIssue', None)
            except Exception:
                issue = None
            self.sync_operations(
                self._controller_operations(controller),
                has_recent_error=bool(issue),
            )

        signal = getattr(controller, 'operationActivityChanged', None)
        if signal is None:
            _LOG.debug('TaskbarProgress.bind: controller has no operationActivityChanged signal')
            return
        try:
            signal.connect(sync)
        except (AttributeError, TypeError, RuntimeError, ValueError) as exc:
            _LOG.debug('TaskbarProgress.bind: cannot connect activity signal: %s', exc)
            return
        self._connection = signal, sync

    def close(self) -> None:
        self._closed = True
        self._disconnect()
        if self._ptr.value and self._vtable is not None:
            self.clear()
        self._release_com()
        self._enabled = False
