"""Thin Win32 helpers: singleton, work area, title bar color, autostart."""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from pathlib import Path

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32
# Tk returns the client HWND. The window manager operates on its wrapper.
# Explicit handle types prevent pointer truncation on 64-bit Windows.
user32.GetParent.argtypes = [wintypes.HWND]
user32.GetParent.restype = wintypes.HWND
gdi32.CreateRoundRectRgn.argtypes = [ctypes.c_int] * 6
gdi32.CreateRoundRectRgn.restype = wintypes.HRGN
user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
user32.RedrawWindow.argtypes = [wintypes.HWND, ctypes.c_void_p, wintypes.HRGN, wintypes.UINT]
gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
_mutex_api = ctypes.WinDLL("kernel32", use_last_error=True)
_mutex_api.CreateMutexW.argtypes = [
    ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR,
]
_mutex_api.CreateMutexW.restype = wintypes.HANDLE

SPI_GETWORKAREA = 0x0030
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010

_mutex_handle = None


def enable_dpi_awareness() -> None:
    """Make Tk render sharply on scaled displays (call before creating Tk)."""
    try:
        # 2 = PROCESS_PER_MONITOR_DPI_AWARE
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def work_area() -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    try:
        if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
            return rect.left, rect.top, rect.right, rect.bottom
    except Exception:
        pass
    return 0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def monitor_work_area(x: int, y: int) -> tuple[int, int, int, int]:
    """Work area of the monitor nearest to a point (multi-monitor aware)."""
    try:
        user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        user32.MonitorFromPoint.restype = wintypes.HMONITOR
        user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        monitor = user32.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 2)
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if monitor and user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            rect = info.rcWork
            return rect.left, rect.top, rect.right, rect.bottom
    except Exception:
        pass
    return work_area()


def single_instance(name: str = "Local\\QuietWords.Singleton") -> bool:
    """True when this process is the first instance.

    The handle intentionally lives for the whole process; Windows releases the
    named mutex when the process exits.
    """
    global _mutex_handle
    ERROR_ALREADY_EXISTS = 183
    ERROR_ACCESS_DENIED = 5
    try:
        handle = _mutex_api.CreateMutexW(None, False, name)
        err = ctypes.get_last_error()
    except Exception:
        return True
    if not handle:
        # Access denied means another instance (usually elevated) owns it.
        return err != ERROR_ACCESS_DENIED
    _mutex_handle = handle
    return err != ERROR_ALREADY_EXISTS


def request_show(flag_path: Path) -> None:
    try:
        flag_path.parent.mkdir(parents=True, exist_ok=True)
        flag_path.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass


def _style(hwnd: int) -> int:
    return user32.GetWindowLongW(int(hwnd), GWL_EXSTYLE)


def hide_from_taskbar(hwnd: int) -> None:
    try:
        hwnd = parent_hwnd(hwnd) or hwnd
        style = _style(hwnd)
        user32.SetWindowLongW(
            int(hwnd), GWL_EXSTYLE,
            (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW,
        )
    except Exception:
        pass


def set_dark_titlebar(hwnd: int, enabled: bool = True) -> None:
    try:
        value = ctypes.c_int(1 if enabled else 0)
        parent = user32.GetParent(int(hwnd))
        for target in (parent, int(hwnd)):
            if not target:
                continue
            # 20 is DWMWA_USE_IMMERSIVE_DARK_MODE on current Windows 10/11.
            for attr in (20, 19):
                res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    target, attr, ctypes.byref(value), ctypes.sizeof(value)
                )
                if res == 0:
                    break
    except Exception:
        pass


def paint_now(hwnd: int) -> None:
    """Paint pending client and child updates before revealing a layered HWND."""
    # RDW_INVALIDATE | RDW_NOERASE | RDW_ALLCHILDREN | RDW_UPDATENOW.
    user32.RedrawWindow(parent_hwnd(hwnd) or hwnd, None, None, 0x0001 | 0x0020 | 0x0080 | 0x0100)


def round_region(hwnd: int, width: int, height: int, radius: int,
                 x: int = 0, y: int = 0) -> None:
    """Clip borderless and layered windows even when DWM ignores the hint."""
    diameter = min(width, height, 2 * radius)
    if diameter < 2:
        return
    region = gdi32.CreateRoundRectRgn(x, y, x + width + 1, y + height + 1,
                                      diameter, diameter)
    # Windows owns the region after a successful call, even on later resizes.
    if region and not user32.SetWindowRgn(hwnd, region, True):
        gdi32.DeleteObject(region)


def animations_enabled() -> bool:
    """Honor Windows' accessibility setting for client-area animations."""
    enabled = wintypes.BOOL(1)
    user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
    return bool(enabled.value)


def raise_window(hwnd: int) -> None:
    try:
        user32.SetWindowPos(
            parent_hwnd(hwnd) or int(hwnd), HWND_TOPMOST, 0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )
    except Exception:
        pass


def drop_topmost(hwnd: int) -> None:
    try:
        user32.SetWindowPos(
            int(hwnd), HWND_NOTOPMOST, 0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )
    except Exception:
        pass


def parent_hwnd(hwnd: int) -> int:
    try:
        return int(user32.GetParent(int(hwnd)) or 0)
    except Exception:
        return 0


def left_button_down() -> bool:
    """True while the physical left mouse button is held."""
    try:
        return bool(user32.GetAsyncKeyState(0x01) & 0x8000)
    except Exception:
        return False


def force_foreground(hwnd: int) -> None:
    """Best-effort activation for a window created while another app is active."""
    try:
        target = parent_hwnd(hwnd) or int(hwnd)
        user32.SetWindowPos(target, HWND_TOPMOST, 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE)
        user32.SetForegroundWindow(target)
    except Exception:
        pass


def centre_on_screen(width: int, height: int) -> tuple[int, int]:
    l, t, r, b = work_area()
    return max(l, l + (r - l - width) // 2), max(t, t + (b - t - height) // 3)


# ------------------------------------------------------------------ autostart
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "QuietWords"


def set_autostart(enable: bool, command: str) -> bool:
    try:
        import winreg

        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            if enable:
                winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, command)
            else:
                try:
                    winreg.DeleteValue(key, RUN_VALUE)
                except FileNotFoundError:
                    pass
        return True
    except Exception:
        return False


def get_autostart() -> bool:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, RUN_VALUE)
        return True
    except Exception:
        return False


def launch_command(app_path: Path) -> str:
    if getattr(sys, "frozen", False):
        # Packaged build: the exe is the entry point, there is no app.py.
        return f'"{Path(sys.executable).resolve()}"'
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exe = pythonw if pythonw.exists() else Path(sys.executable)
    return f'"{exe}" "{app_path}"'


def open_folder(path: Path) -> None:
    try:
        os.startfile(str(path))  # type: ignore[attr-defined]
    except Exception:
        pass
