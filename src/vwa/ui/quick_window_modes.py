"""Qt 6 frameless-aware window policy with native Windows 10/11 maximize, snap, shadow & DWM chrome."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, QPoint, QSize, Qt, QTimer
from PySide6.QtGui import QWindow


WM_GETMINMAXINFO = 0x0024
WM_NCHITTEST = 0x0084
WM_SYSCOMMAND = 0x0112
SC_SIZE = 0xF000
HTBORDER = 18
SIZING_HITS = range(10, 18)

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


class WindowsSizingFilter(QAbstractNativeEventFilter):
    """Clamp frameless maximize bounds to the active monitor work area (never covering taskbar)."""

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.hwnd = int(window.winId())
        self.frameless = bool(window.flags() & Qt.WindowType.FramelessWindowHint)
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
        self.blocked_size_commands = 0

    def detach(self):
        self.hwnd = 0
        self.window = None

    def nativeEventFilter(self, event_type, message):
        if not self.hwnd or event_type != b'windows_generic_MSG':
            return False, 0
        event = wintypes.MSG.from_address(int(message))
        if event.hWnd != self.hwnd:
            return False, 0
        if self.frameless:
            if event.message == WM_GETMINMAXINFO and event.lParam:
                monitor = self.monitor_from_window(event.hWnd, MONITOR_DEFAULTTONEAREST)
                if monitor:
                    info = _MONITORINFO()
                    info.cbSize = ctypes.sizeof(_MONITORINFO)
                    if self.get_monitor_info(monitor, ctypes.byref(info)):
                        work = info.rcWork
                        full = info.rcMonitor
                        mmi = _MINMAXINFO.from_address(int(event.lParam))
                        mmi.ptMaxPosition.x = work.left - full.left
                        mmi.ptMaxPosition.y = work.top - full.top
                        mmi.ptMaxSize.x = work.right - work.left
                        mmi.ptMaxSize.y = work.bottom - work.top
                        return True, 0
            return False, 0
        if event.message == WM_SYSCOMMAND and (event.wParam & 0xFFF0) == SC_SIZE:
            self.blocked_size_commands += 1
            return True, 0
        if event.message == WM_NCHITTEST:
            hit = self.default_proc(event.hWnd, event.message, event.wParam, event.lParam)
            if hit in SIZING_HITS:
                return True, HTBORDER
        return False, 0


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
            self.native_filter = WindowsSizingFilter(window)
            app.installNativeEventFilter(self.native_filter)
            self._bind_titlebar_theme()
        self.set_screen(window.screen())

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
            except RuntimeError:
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
        if not self._closed and self.window.visibility() == QWindow.Visibility.Windowed:
            self.timer.start(0)

    def fit_normal_window(self):
        """Clamp or restore the normal mode using the active logical work area."""
        if (self._closed or self.screen is None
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
    'WindowsSizingFilter',
    'apply_windows_titlebar_theme',
    'WM_GETMINMAXINFO',
    'WM_NCHITTEST',
    'WM_SYSCOMMAND',
    'SC_SIZE',
    'HTBORDER',
    'SIZING_HITS',
)
