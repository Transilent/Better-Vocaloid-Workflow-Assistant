"""Qt 6 frameless-aware window policy with native Windows 10/11 maximize, snap, shadow & DWM chrome."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, QPoint, QSize, Qt, QTimer
from PySide6.QtGui import QWindow


WM_ERASEBKGND = 0x0014
WM_GETMINMAXINFO = 0x0024
WM_NCCALCSIZE = 0x0083
WM_NCHITTEST = 0x0084
WM_NCACTIVATE = 0x0086
WM_SYSCOMMAND = 0x0112
WM_ENTERSIZEMOVE = 0x0231
WM_EXITSIZEMOVE = 0x0232
WM_THEMECHANGED = 0x031A
WM_DWMCOMPOSITIONCHANGED = 0x031E

SC_SIZE = 0xF000

HTCLIENT = 1
HTLEFT = 10
HTRIGHT = 11
HTTOP = 12
HTTOPLEFT = 13
HTTOPRIGHT = 14
HTBOTTOM = 15
HTBOTTOMLEFT = 16
HTBOTTOMRIGHT = 17
HTBORDER = 18
SIZING_HITS = range(10, 18)

GWL_STYLE = -16
WS_POPUP = 0x80000000
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
WS_SYSMENU = 0x00080000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
FRAMELESS_NATIVE_STYLE = (
    WS_CAPTION | WS_THICKFRAME | WS_SYSMENU | WS_MINIMIZEBOX | WS_MAXIMIZEBOX
)

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

SM_CXSIZEFRAME = 32
SM_CYSIZEFRAME = 33
SM_CXPADDEDBORDER = 92

ABM_GETSTATE = 0x00000004
ABM_GETTASKBARPOS = 0x00000005
ABS_AUTOHIDE = 0x0000001
ABE_LEFT = 0
ABE_TOP = 1
ABE_RIGHT = 2
ABE_BOTTOM = 3

MONITOR_DEFAULTTONEAREST = 2
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_USE_IMMERSIVE_DARK_MODE_PRE20H1 = 19
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36
DWMWCP_ROUND = 2


class _POINT(ctypes.Structure):
    _fields_ = [('x', wintypes.LONG), ('y', wintypes.LONG)]


class _MINMAXINFO(ctypes.Structure):
    _fields_ = [
        ('ptReserved', _POINT),
        ('ptMaxSize', _POINT),
        ('ptMaxPosition', _POINT),
        ('ptMinTrackSize', _POINT),
        ('ptMaxTrackSize', _POINT),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ('cbSize', wintypes.DWORD),
        ('rcMonitor', wintypes.RECT),
        ('rcWork', wintypes.RECT),
        ('dwFlags', wintypes.DWORD),
    ]


class _MARGINS(ctypes.Structure):
    _fields_ = [
        ('cxLeftWidth', ctypes.c_int),
        ('cxRightWidth', ctypes.c_int),
        ('cyTopHeight', ctypes.c_int),
        ('cyBottomHeight', ctypes.c_int),
    ]


class _NCCALCSIZE_PARAMS(ctypes.Structure):
    _fields_ = [
        ('rgrc', wintypes.RECT * 3),
        ('lppos', ctypes.c_void_p),
    ]


class _WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ('length', wintypes.UINT),
        ('flags', wintypes.UINT),
        ('showCmd', wintypes.UINT),
        ('ptMinPosition', _POINT),
        ('ptMaxPosition', _POINT),
        ('rcNormalPosition', wintypes.RECT),
    ]


class _APPBARDATA(ctypes.Structure):
    _fields_ = [
        ('cbSize', wintypes.DWORD),
        ('hWnd', wintypes.HWND),
        ('uCallbackMessage', wintypes.UINT),
        ('uEdge', wintypes.UINT),
        ('rc', wintypes.RECT),
        ('lParam', ctypes.c_ssize_t),
    ]


def compute_maximized_inset(
    frame_x: int,
    frame_y: int,
    padded_border: int = 0,
    *,
    autohide_edge: int | None = None,
    autohide_pad: int = 2,
) -> tuple[int, int, int, int]:
    """Compute (left, top, right, bottom) WM_NCCALCSIZE inset pixels for a maximized window."""
    ix = max(0, int(frame_x) + max(0, int(padded_border)))
    iy = max(0, int(frame_y) + max(0, int(padded_border)))
    left, top, right, bottom = ix, iy, ix, iy
    pad = max(0, int(autohide_pad))
    if autohide_edge == ABE_LEFT:
        left += pad
    elif autohide_edge == ABE_TOP:
        top += pad
    elif autohide_edge == ABE_RIGHT:
        right += pad
    elif autohide_edge == ABE_BOTTOM:
        bottom += pad
    return left, top, right, bottom


def classify_resize_hit(
    x: int,
    y: int,
    left: int,
    top: int,
    right: int,
    bottom: int,
    *,
    dpi: int = 96,
    border_dip: int = 6,
    corner_dip: int = 10,
) -> int:
    """Classify a screen coordinate into a Win32 HT* resize hit code, or 0 for Qt client dispatch."""
    if x < left or x >= right or y < top or y >= bottom:
        return 0
    scale = max(0.5, float(dpi or 96) / 96.0)
    border = max(4, int(round(border_dip * scale)))
    corner = max(border, int(round(corner_dip * scale)))

    on_left = (x - left) < border
    on_right = (right - x) <= border
    on_top = (y - top) < border
    on_bottom = (bottom - y) <= border

    near_left = (x - left) < corner
    near_right = (right - x) <= corner
    near_top = (y - top) < corner
    near_bottom = (bottom - y) <= corner

    if (on_top and near_left) or (on_left and near_top):
        return HTTOPLEFT
    if (on_top and near_right) or (on_right and near_top):
        return HTTOPRIGHT
    if (on_bottom and near_left) or (on_left and near_bottom):
        return HTBOTTOMLEFT
    if (on_bottom and near_right) or (on_right and near_bottom):
        return HTBOTTOMRIGHT
    if on_left:
        return HTLEFT
    if on_right:
        return HTRIGHT
    if on_top:
        return HTTOP
    if on_bottom:
        return HTBOTTOM
    return 0


def normal_window_geometry(window) -> dict[str, int]:
    """Return logical (x, y, width, height) of the window's restored/normal state.

    On Windows, reads GetWindowPlacement().rcNormalPosition so closing while
    maximized preserves the pre-maximize normal geometry instead of (-8, -8).
    """
    fallback = {
        'x': int(window.x()),
        'y': int(window.y()),
        'width': int(window.width()),
        'height': int(window.height()),
    }
    if os.name != 'nt':
        return fallback
    try:
        hwnd = int(window.winId())
        if not hwnd:
            return fallback
        user32 = ctypes.WinDLL('user32', use_last_error=True)
        get_placement = user32.GetWindowPlacement
        get_placement.argtypes = (wintypes.HWND, ctypes.POINTER(_WINDOWPLACEMENT))
        get_placement.restype = wintypes.BOOL
        wp = _WINDOWPLACEMENT()
        wp.length = ctypes.sizeof(_WINDOWPLACEMENT)
        if not get_placement(hwnd, ctypes.byref(wp)):
            return fallback
        rect = wp.rcNormalPosition
        phys_w = rect.right - rect.left
        phys_h = rect.bottom - rect.top
        if phys_w <= 0 or phys_h <= 0:
            return fallback
        dpr = float(window.devicePixelRatio() or 1.0)
        if dpr <= 0:
            dpr = 1.0
        # Account for monitor work-area offset when rcNormalPosition is in workspace coords.
        monitor_from_window = user32.MonitorFromWindow
        monitor_from_window.argtypes = (wintypes.HWND, wintypes.DWORD)
        monitor_from_window.restype = wintypes.HMONITOR
        get_monitor_info = user32.GetMonitorInfoW
        get_monitor_info.argtypes = (wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO))
        get_monitor_info.restype = wintypes.BOOL
        offset_x, offset_y = 0, 0
        mon = monitor_from_window(hwnd, MONITOR_DEFAULTTONEAREST)
        if mon:
            mi = _MONITORINFO()
            mi.cbSize = ctypes.sizeof(_MONITORINFO)
            if get_monitor_info(mon, ctypes.byref(mi)):
                offset_x = mi.rcWork.left - mi.rcMonitor.left
                offset_y = mi.rcWork.top - mi.rcMonitor.top
        return {
            'x': int(round((rect.left + offset_x) / dpr)),
            'y': int(round((rect.top + offset_y) / dpr)),
            'width': max(1, int(round(phys_w / dpr))),
            'height': max(1, int(round(phys_h / dpr))),
        }
    except (OSError, AttributeError, ValueError, RuntimeError, TypeError):
        return fallback


def _hex_to_colorref(hex_color: str) -> int:
    text = str(hex_color or '').strip().lstrip('#')
    if len(text) != 6:
        return 0x0016100E
    r = int(text[0:2], 16)
    g = int(text[2:4], 16)
    b = int(text[4:6], 16)
    return (b << 16) | (g << 8) | r


def apply_windows_titlebar_theme(window, dark: bool, caption_hex: str = '', text_hex: str = '', border_hex: str = ''):
    """Sync Windows 10/11 DWM rounded corners, drop shadow, dark mode and border tint."""
    try:
        hwnd = int(window.winId())
        if not hwnd:
            return False
        dwmapi = ctypes.WinDLL('dwmapi', use_last_error=True)
        set_attr = dwmapi.DwmSetWindowAttribute
        set_attr.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
        set_attr.restype = ctypes.c_long
        flag = ctypes.c_int(1 if dark else 0)
        hr = set_attr(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(flag), ctypes.sizeof(flag))
        if hr != 0:
            set_attr(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE_PRE20H1, ctypes.byref(flag), ctypes.sizeof(flag))
        # Request native Windows 11 rounded corners + hairline border on both framed & frameless windows.
        corner = ctypes.c_int(DWMWCP_ROUND)
        set_attr(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(corner), ctypes.sizeof(corner))
        cap_val = ctypes.c_uint32(_hex_to_colorref(caption_hex or ('#0e1015' if dark else '#f5f6fa')))
        set_attr(hwnd, DWMWA_CAPTION_COLOR, ctypes.byref(cap_val), ctypes.sizeof(cap_val))
        txt_val = ctypes.c_uint32(_hex_to_colorref(text_hex or ('#f3f4f9' if dark else '#16181f')))
        set_attr(hwnd, DWMWA_TEXT_COLOR, ctypes.byref(txt_val), ctypes.sizeof(txt_val))
        if border_hex:
            brd_val = ctypes.c_uint32(_hex_to_colorref(border_hex))
            set_attr(hwnd, DWMWA_BORDER_COLOR, ctypes.byref(brd_val), ctypes.sizeof(brd_val))
        # Restore subtle OS drop shadow on frameless windows without altering client painting.
        if bool(window.flags() & Qt.WindowType.FramelessWindowHint):
            extend = dwmapi.DwmExtendFrameIntoClientArea
            extend.argtypes = (wintypes.HWND, ctypes.POINTER(_MARGINS))
            extend.restype = ctypes.c_long
            margins = _MARGINS(0, 0, 0, 1)
            extend(hwnd, ctypes.byref(margins))
        return True
    except (OSError, AttributeError, ValueError, RuntimeError):
        return False


def _disconnect(signal, slot):
    """Drop one signal connection without depending on sender lifetime."""
    try:
        signal.disconnect(slot)
    except (RuntimeError, TypeError):
        pass


class Win32FramelessHost(QAbstractNativeEventFilter):
    """Native Win32 frameless window host: DWM animations, Aero Snap, DPI inset & taskbar rebind."""

    def __init__(
        self,
        window,
        *,
        on_exit_size_move=None,
        on_theme_refresh=None,
        on_taskbar_created=None,
        taskbar_message_id: int = 0,
        min_width: int = 960,
        min_height: int = 640,
    ):
        super().__init__()
        self.window = window
        self.hwnd = int(window.winId())
        self.frameless = bool(window.flags() & Qt.WindowType.FramelessWindowHint)
        self._on_exit_size_move = on_exit_size_move
        self._on_theme_refresh = on_theme_refresh
        self._on_taskbar_created = on_taskbar_created
        self._taskbar_message_id = int(taskbar_message_id or 0)
        self._min_width = max(1, int(min_width))
        self._min_height = max(1, int(min_height))
        self.in_size_move = False
        self.blocked_size_commands = 0

        self.user32 = ctypes.WinDLL('user32', use_last_error=True)
        self.default_proc = self.user32.DefWindowProcW
        self.default_proc.argtypes = (wintypes.HWND, wintypes.UINT,
                                      wintypes.WPARAM, wintypes.LPARAM)
        self.default_proc.restype = ctypes.c_ssize_t

        self.monitor_from_window = self.user32.MonitorFromWindow
        self.monitor_from_window.argtypes = (wintypes.HWND, wintypes.DWORD)
        self.monitor_from_window.restype = wintypes.HMONITOR

        self.get_monitor_info = self.user32.GetMonitorInfoW
        self.get_monitor_info.argtypes = (wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO))
        self.get_monitor_info.restype = wintypes.BOOL

        self._is_window = self.user32.IsWindow
        self._is_window.argtypes = (wintypes.HWND,)
        self._is_window.restype = wintypes.BOOL

        self._is_zoomed = self.user32.IsZoomed
        self._is_zoomed.argtypes = (wintypes.HWND,)
        self._is_zoomed.restype = wintypes.BOOL

        self._get_window_rect = self.user32.GetWindowRect
        self._get_window_rect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        self._get_window_rect.restype = wintypes.BOOL

        self._set_window_pos = self.user32.SetWindowPos
        self._set_window_pos.argtypes = (
            wintypes.HWND, wintypes.HWND,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.UINT,
        )
        self._set_window_pos.restype = wintypes.BOOL

        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self._get_window_long = self.user32.GetWindowLongPtrW
            self._set_window_long = self.user32.SetWindowLongPtrW
        else:
            self._get_window_long = self.user32.GetWindowLongW
            self._set_window_long = self.user32.SetWindowLongW
        self._get_window_long.argtypes = (wintypes.HWND, ctypes.c_int)
        self._get_window_long.restype = ctypes.c_ssize_t
        self._set_window_long.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t)
        self._set_window_long.restype = ctypes.c_ssize_t

        self._get_dpi_for_window = getattr(self.user32, 'GetDpiForWindow', None)
        if self._get_dpi_for_window is not None:
            self._get_dpi_for_window.argtypes = (wintypes.HWND,)
            self._get_dpi_for_window.restype = wintypes.UINT

        self._get_system_metrics_for_dpi = getattr(self.user32, 'GetSystemMetricsForDpi', None)
        if self._get_system_metrics_for_dpi is not None:
            self._get_system_metrics_for_dpi.argtypes = (ctypes.c_int, wintypes.UINT)
            self._get_system_metrics_for_dpi.restype = ctypes.c_int

        self._get_system_metrics = self.user32.GetSystemMetrics
        self._get_system_metrics.argtypes = (ctypes.c_int,)
        self._get_system_metrics.restype = ctypes.c_int

        try:
            self._dwmapi = ctypes.WinDLL('dwmapi', use_last_error=True)
            self._dwm_comp_enabled = self._dwmapi.DwmIsCompositionEnabled
            self._dwm_comp_enabled.argtypes = (ctypes.POINTER(wintypes.BOOL),)
            self._dwm_comp_enabled.restype = ctypes.c_long
        except (OSError, AttributeError):
            self._dwmapi = None
            self._dwm_comp_enabled = None

        try:
            self._shell32 = ctypes.WinDLL('shell32', use_last_error=True)
            self._sh_appbar_message = self._shell32.SHAppBarMessage
            self._sh_appbar_message.argtypes = (wintypes.DWORD, ctypes.POINTER(_APPBARDATA))
            self._sh_appbar_message.restype = ctypes.c_size_t
        except (OSError, AttributeError):
            self._shell32 = None
            self._sh_appbar_message = None

        if self.frameless:
            self.apply_native_frame_styles()

    def set_taskbar_callback(self, message_id: int, callback) -> None:
        self._taskbar_message_id = int(message_id or 0)
        self._on_taskbar_created = callback

    def apply_native_frame_styles(self) -> bool:
        """Restore WS_CAPTION/WS_THICKFRAME/WS_MINIMIZEBOX/WS_MAXIMIZEBOX for DWM animations & Snap."""
        if not self.hwnd or not self.frameless:
            return False
        try:
            if not self._is_window(self.hwnd):
                return False
            style = int(self._get_window_long(self.hwnd, GWL_STYLE))
            desired = style | FRAMELESS_NATIVE_STYLE
            if desired != style:
                self._set_window_long(self.hwnd, GWL_STYLE, desired)
            self._set_window_pos(
                self.hwnd, 0, 0, 0, 0, 0,
                SWP_FRAMECHANGED | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE,
            )
            return True
        except (OSError, ValueError):
            return False

    def _window_dpi(self, hwnd: int) -> int:
        if self._get_dpi_for_window is not None:
            try:
                dpi = int(self._get_dpi_for_window(hwnd))
                if dpi > 0:
                    return dpi
            except (OSError, ValueError):
                pass
        return 96

    def _metric_for_dpi(self, index: int, dpi: int) -> int:
        if self._get_system_metrics_for_dpi is not None:
            try:
                return int(self._get_system_metrics_for_dpi(index, dpi))
            except (OSError, ValueError):
                pass
        return int(round(self._get_system_metrics(index) * (dpi / 96.0)))

    def _dwm_composition_active(self) -> bool:
        if self._dwm_comp_enabled is None:
            return False
        try:
            enabled = wintypes.BOOL(0)
            return self._dwm_comp_enabled(ctypes.byref(enabled)) == 0 and bool(enabled.value)
        except (OSError, ValueError):
            return False

    def _autohide_taskbar_edge(self, hwnd: int) -> int | None:
        if self._sh_appbar_message is None:
            return None
        try:
            state_data = _APPBARDATA()
            state_data.cbSize = ctypes.sizeof(_APPBARDATA)
            state = int(self._sh_appbar_message(ABM_GETSTATE, ctypes.byref(state_data)))
            if not (state & ABS_AUTOHIDE):
                return None
            pos_data = _APPBARDATA()
            pos_data.cbSize = ctypes.sizeof(_APPBARDATA)
            if not self._sh_appbar_message(ABM_GETTASKBARPOS, ctypes.byref(pos_data)):
                return None
            mon = self.monitor_from_window(hwnd, MONITOR_DEFAULTTONEAREST)
            if mon:
                info = _MONITORINFO()
                info.cbSize = ctypes.sizeof(_MONITORINFO)
                if self.get_monitor_info(mon, ctypes.byref(info)):
                    m = info.rcMonitor
                    tb = pos_data.rc
                    if tb.right <= m.left or tb.left >= m.right or tb.bottom <= m.top or tb.top >= m.bottom:
                        return None
            return int(pos_data.uEdge)
        except (OSError, ValueError):
            return None

    def detach(self):
        self.hwnd = 0
        self.window = None
        self._on_exit_size_move = None
        self._on_theme_refresh = None
        self._on_taskbar_created = None
        self.in_size_move = False

    def nativeEventFilter(self, event_type, message):
        if not self.hwnd or event_type != b'windows_generic_MSG':
            return False, 0
        event = wintypes.MSG.from_address(int(message))
        if event.hWnd != self.hwnd:
            return False, 0

        if self._taskbar_message_id and event.message == self._taskbar_message_id:
            if self._on_taskbar_created is not None:
                try:
                    self._on_taskbar_created()
                except (RuntimeError, OSError, ValueError):
                    pass
            return False, 0

        if self.frameless:
            if event.message == WM_NCCALCSIZE:
                if event.wParam and event.lParam:
                    if self._is_zoomed(event.hWnd):
                        dpi = self._window_dpi(event.hWnd)
                        fx = self._metric_for_dpi(SM_CXSIZEFRAME, dpi)
                        fy = self._metric_for_dpi(SM_CYSIZEFRAME, dpi)
                        pad = self._metric_for_dpi(SM_CXPADDEDBORDER, dpi)
                        edge = self._autohide_taskbar_edge(event.hWnd)
                        il, it, ir, ib = compute_maximized_inset(fx, fy, pad, autohide_edge=edge)
                        params = _NCCALCSIZE_PARAMS.from_address(int(event.lParam))
                        params.rgrc[0].left += il
                        params.rgrc[0].top += it
                        params.rgrc[0].right -= ir
                        params.rgrc[0].bottom -= ib
                    return True, 0
                return True, 0

            if event.message == WM_GETMINMAXINFO and event.lParam:
                # Let Windows compute default maximize metrics (compatible with WM_NCCALCSIZE inset),
                # and only clamp DPI-scaled minimum track dimensions.
                self.default_proc(event.hWnd, event.message, event.wParam, event.lParam)
                dpi = self._window_dpi(event.hWnd)
                scale = max(0.5, dpi / 96.0)
                min_w = self._min_width
                min_h = self._min_height
                if self.window is not None:
                    try:
                        win_min_w = int(self.window.minimumWidth())
                        win_min_h = int(self.window.minimumHeight())
                        if win_min_w > 0:
                            min_w = win_min_w
                        if win_min_h > 0:
                            min_h = win_min_h
                    except (RuntimeError, ValueError, TypeError):
                        pass
                mmi = _MINMAXINFO.from_address(int(event.lParam))
                mmi.ptMinTrackSize.x = int(round(min_w * scale))
                mmi.ptMinTrackSize.y = int(round(min_h * scale))
                return True, 0

            if event.message == WM_NCHITTEST:
                if not self._is_zoomed(event.hWnd):
                    rect = wintypes.RECT()
                    if self._get_window_rect(event.hWnd, ctypes.byref(rect)):
                        x = ctypes.c_short(event.lParam & 0xFFFF).value
                        y = ctypes.c_short((event.lParam >> 16) & 0xFFFF).value
                        hit = classify_resize_hit(
                            x, y, rect.left, rect.top, rect.right, rect.bottom,
                            dpi=self._window_dpi(event.hWnd),
                        )
                        if hit:
                            return True, hit
                return False, 0

            if event.message == WM_NCACTIVATE:
                if self._dwm_composition_active():
                    return True, 1
                return False, 0

            if event.message == WM_ERASEBKGND:
                return True, 1

            if event.message == WM_ENTERSIZEMOVE:
                self.in_size_move = True
                return False, 0

            if event.message == WM_EXITSIZEMOVE:
                self.in_size_move = False
                if self._on_exit_size_move is not None:
                    try:
                        self._on_exit_size_move()
                    except RuntimeError:
                        pass
                return False, 0

            if event.message in (WM_DWMCOMPOSITIONCHANGED, WM_THEMECHANGED):
                if self._on_theme_refresh is not None:
                    try:
                        self._on_theme_refresh()
                    except RuntimeError:
                        pass
                return False, 0

            return False, 0

        if event.message == WM_SYSCOMMAND and (event.wParam & 0xFFF0) == SC_SIZE:
            self.blocked_size_commands += 1
            return True, 0
        if event.message == WM_NCHITTEST:
            hit = self.default_proc(event.hWnd, event.message, event.wParam, event.lParam)
            if hit in SIZING_HITS:
                return True, HTBORDER
        return False, 0


WindowsSizingFilter = Win32FramelessHost


class WindowModes(QObject):
    """Apply a screen-aware default size while supporting native resize, maximize and Aero Snap."""

    def __init__(self, app, window, preferred_size, *, fixture_viewport=False, restored=False):
        super().__init__(window)
        self.app = app
        self.window = window
        self.preferred_size = preferred_size
        self.fixture_viewport = fixture_viewport
        self.frameless = bool(window.flags() & Qt.WindowType.FramelessWindowHint)
        self.screen = None
        self._screen_signals = ()
        self._closed = False
        self._initial_fit_done = restored
        self._restored = restored
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.fit_normal_window)
        signals = [
            (window.screenChanged, self._screen_changed),
            (window.destroyed, self._window_destroyed),
        ]
        if not self.frameless:
            signals.extend([
                (window.visibilityChanged, self.schedule_fit),
                (window.widthChanged, self.schedule_fit),
                (window.heightChanged, self.schedule_fit),
            ])
        self._window_signals = tuple(signals)
        for signal, slot in self._window_signals:
            signal.connect(slot)
        self.native_filter = None
        self._theme_tokens = None
        if app.platformName() == 'windows':
            self.native_filter = Win32FramelessHost(
                window,
                on_exit_size_move=self.schedule_fit,
                on_theme_refresh=self._sync_titlebar_theme,
            )
            app.installNativeEventFilter(self.native_filter)
            self._bind_titlebar_theme()
        self.set_screen(window.screen())

    def attach_taskbar(self, taskbar) -> None:
        """Listen for Explorer's TaskbarButtonCreated message to rebind ITaskbarList3."""
        if self.native_filter is None or taskbar is None:
            return
        from vwa.ui.win_taskbar import taskbar_created_message_id

        msg_id = taskbar_created_message_id()
        if msg_id:
            self.native_filter.set_taskbar_callback(msg_id, taskbar.rebind)

    def _is_in_size_move(self) -> bool:
        return bool(self.native_filter is not None and getattr(self.native_filter, 'in_size_move', False))

    def _bind_titlebar_theme(self):
        tokens = self.window.property('tokens')
        self._theme_tokens = tokens
        self._sync_titlebar_theme()
        if tokens is not None and hasattr(tokens, 'darkChanged'):
            tokens.darkChanged.connect(self._sync_titlebar_theme)

    def _sync_titlebar_theme(self, *_):
        if self._closed:
            return
        tokens = self._theme_tokens
        dark = bool(tokens.property('dark')) if tokens is not None else True
        cap = str(tokens.property('sidebar').name()) if (tokens is not None and tokens.property('sidebar')) else ''
        txt = str(tokens.property('text').name()) if (tokens is not None and tokens.property('text')) else ''
        brd = str(tokens.property('line').name()) if (tokens is not None and tokens.property('line')) else ''
        apply_windows_titlebar_theme(self.window, dark, cap, txt, brd)

    def close(self):
        """Release all native and signal connections; safe to call repeatedly."""
        if self._closed:
            return
        self._closed = True
        self.timer.stop()
        _disconnect(self.timer.timeout, self.fit_normal_window)
        if self._theme_tokens is not None and hasattr(self._theme_tokens, 'darkChanged'):
            _disconnect(self._theme_tokens.darkChanged, self._sync_titlebar_theme)
        self._theme_tokens = None
        if self.native_filter is not None:
            native_filter = self.native_filter
            try:
                self.app.removeNativeEventFilter(native_filter)
            except (RuntimeError, TypeError):
                pass
            native_filter.detach()
            self.native_filter = None
        for signal, slot in self._window_signals:
            _disconnect(signal, slot)
        self._disconnect_screen()
        self.screen = None

    def _window_destroyed(self, *_):
        self.close()

    def _screen_changed(self, screen):
        self.set_screen(screen)

    def _connect_screen(self, screen):
        signals = ()
        if screen is not None:
            signals = (
                (screen.availableGeometryChanged, self.schedule_fit),
                (screen.logicalDotsPerInchChanged, self.schedule_fit),
            )
            for signal, slot in signals:
                signal.connect(slot)
        self._screen_signals = signals

    def _disconnect_screen(self):
        for signal, slot in self._screen_signals:
            _disconnect(signal, slot)
        self._screen_signals = ()

    def set_screen(self, screen):
        """Move sizing ownership to ``screen`` and drop every old-screen hook."""
        if self._closed:
            return
        if self.screen is screen:
            self.schedule_fit()
            return
        self._disconnect_screen()
        self.screen = screen
        self._connect_screen(screen)
        self.schedule_fit()

    def schedule_fit(self, *_):
        if (not self._closed and not self._is_in_size_move()
                and self.window.visibility() == QWindow.Visibility.Windowed):
            self.timer.start(0)

    def fit_normal_window(self):
        """Clamp or restore the normal mode using the active logical work area."""
        if (self._closed or self.screen is None or self._is_in_size_move()
                or self.window.visibility() != QWindow.Visibility.Windowed):
            return
        preferred = QSize(max(1, self.preferred_size.width()),
                          max(1, self.preferred_size.height()))
        if self.fixture_viewport:
            if self.window.size() != preferred:
                self.window.resize(preferred)
            return

        area = self.screen.availableGeometry()
        margins = self.window.frameMargins()
        available_width = area.width() - margins.left() - margins.right()
        available_height = area.height() - margins.top() - margins.bottom()
        horizontal_gap = 40 if available_width >= 1120 else 12
        vertical_gap = 42 if available_height >= 760 else 12
        max_w = max(960, available_width - horizontal_gap)
        max_h = max(640, available_height - vertical_gap)
        if (self.frameless or self._restored) and self._initial_fit_done:
            # Preserve user-resized dimensions; only clamp if monitor shrunk.
            cur = self.window.size()
            fitted = QSize(max(1, min(cur.width(), available_width)), max(1, min(cur.height(), available_height)))
        else:
            fitted = QSize(
                max(1, min(preferred.width(), max_w)),
                max(1, min(preferred.height(), max_h)),
            )
            self._initial_fit_done = True
        if self.window.size() != fitted:
            self.window.resize(fitted)

        top_left = self.window.framePosition()
        outer_width = fitted.width() + margins.left() + margins.right()
        outer_height = fitted.height() + margins.top() + margins.bottom()
        x = min(max(top_left.x(), area.left()),
                area.x() + max(0, area.width() - outer_width))
        y = min(max(top_left.y(), area.top()),
                area.y() + max(0, area.height() - outer_height))
        if top_left != QPoint(x, y):
            self.window.setFramePosition(QPoint(x, y))


__all__ = (
    'WindowModes',
    'Win32FramelessHost',
    'WindowsSizingFilter',
    'apply_windows_titlebar_theme',
    'classify_resize_hit',
    'compute_maximized_inset',
    'normal_window_geometry',
    'WM_ERASEBKGND',
    'WM_GETMINMAXINFO',
    'WM_NCCALCSIZE',
    'WM_NCHITTEST',
    'WM_NCACTIVATE',
    'WM_SYSCOMMAND',
    'WM_ENTERSIZEMOVE',
    'WM_EXITSIZEMOVE',
    'WM_THEMECHANGED',
    'WM_DWMCOMPOSITIONCHANGED',
    'SC_SIZE',
    'HTCLIENT',
    'HTLEFT',
    'HTRIGHT',
    'HTTOP',
    'HTTOPLEFT',
    'HTTOPRIGHT',
    'HTBOTTOM',
    'HTBOTTOMLEFT',
    'HTBOTTOMRIGHT',
    'HTBORDER',
    'SIZING_HITS',
    'ABE_LEFT',
    'ABE_TOP',
    'ABE_RIGHT',
    'ABE_BOTTOM',
)
