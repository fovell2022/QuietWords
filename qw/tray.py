"""System tray icon: a message-only window plus Shell_NotifyIcon.

The icon lives on its own thread; nothing here touches Tk. The Tk thread
drains ``poll()`` and acts on the menu choices, mirroring ``hotkeys.py``.
"""
from __future__ import annotations

import ctypes
import queue
import threading
from ctypes import wintypes

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
gdi32 = ctypes.windll.gdi32
shell32 = ctypes.windll.shell32

WM_APP = 0x8000
WM_TRAY = WM_APP + 1
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_NULL = 0x0000
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205

NIM_ADD = 0x00000000
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004

MF_STRING = 0x00000000
MF_SEPARATOR = 0x00000800
TPM_RETURNCMD = 0x0100
TPM_RIGHTBUTTON = 0x0002
TPM_NONOTIFY = 0x0080

WS_EX_TOOLWINDOW = 0x00000080
SM_CXSMICON = 49
SM_CYSMICON = 50
CLASS_NAME = "QuietWordsTray"

CMD_SHOW = 1
CMD_PANEL = 2
CMD_QUIT = 3
CMD_HIDE = 4
CMD_SUPPORT = 5
CMD_HELP = 6

LABEL_SHOW = "显示卡片"
LABEL_HIDE = "隐藏卡片"
LABEL_PANEL = "打开词库"
LABEL_HELP = "使用帮助"
LABEL_SUPPORT = "支持作者"
LABEL_QUIT = "退出 QuietWords"
TIP_TEXT = "QuietWords · 左键唤回 · 右键菜单"


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
    wintypes.WPARAM, wintypes.LPARAM,
)

user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                  wintypes.WPARAM, wintypes.LPARAM]
user32.RegisterClassW.restype = ctypes.c_ushort
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.CreateWindowExW.restype = wintypes.HWND
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.RegisterWindowMessageW.restype = wintypes.UINT
user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
user32.GetMessageW.restype = ctypes.c_int
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                               wintypes.UINT, wintypes.UINT]
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = ctypes.c_ssize_t
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                wintypes.WPARAM, wintypes.LPARAM]
user32.CreatePopupMenu.restype = wintypes.HMENU
user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT,
                               wintypes.LPCWSTR]
user32.GetMenuItemCount.restype = ctypes.c_int
user32.GetMenuItemCount.argtypes = [wintypes.HMENU]
user32.TrackPopupMenu.restype = ctypes.c_int
user32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int,
                                  ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                  wintypes.LPVOID]
user32.DestroyMenu.argtypes = [wintypes.HMENU]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.CreateIconIndirect.restype = wintypes.HICON
user32.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
user32.DestroyIcon.argtypes = [wintypes.HICON]
shell32.Shell_NotifyIconW.restype = wintypes.BOOL
shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD,
                                      ctypes.POINTER(NOTIFYICONDATAW)]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.POINTER(BITMAPINFO),
                                   wintypes.UINT,
                                   ctypes.POINTER(ctypes.c_void_p),
                                   wintypes.HANDLE, wintypes.DWORD]
gdi32.CreateBitmap.restype = wintypes.HBITMAP
gdi32.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.UINT,
                               wintypes.UINT, ctypes.c_void_p]
gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
gdi32.DeleteDC.argtypes = [wintypes.HDC]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]

PLATE = (0x16, 0x19, 0x20)      # theme.SURFACE
ACCENT = (0x8F, 0xA9, 0xF2)     # theme.ACCENT
FAINT = (0x5A, 0x62, 0x70)      # theme.FAINT


def icon_pixels(size: int) -> tuple[bytearray, bytes]:
    """A small card glyph: accent frame, one bright and one dim line."""
    def rounded(x: float, y: float, box: tuple[float, ...]) -> bool:
        x0, y0, x1, y1, r = box
        if x < x0 or x > x1 or y < y0 or y > y1:
            return False
        cx = min(max(x, x0 + r), x1 - r)
        cy = min(max(y, y0 + r), y1 - r)
        return (x - cx) ** 2 + (y - cy) ** 2 <= r * r

    s = float(size)
    outer = (s * 0.06, s * 0.13, s * 0.94, s * 0.87, s * 0.20)
    inner = (s * 0.13, s * 0.20, s * 0.87, s * 0.80, s * 0.13)
    title = (s * 0.26, s * 0.31, s * 0.74, s * 0.45)
    subtitle = (s * 0.26, s * 0.55, s * 0.58, s * 0.66)

    row_bytes = ((size + 15) // 16) * 2
    color = bytearray(size * size * 4)
    mask = bytearray(row_bytes * size)
    for y in range(size):
        for x in range(size):
            px, py = x + 0.5, y + 0.5
            rgb = None
            if rounded(px, py, outer):
                rgb = ACCENT
                if rounded(px, py, inner):
                    rgb = PLATE
                    if title[0] <= px <= title[2] and title[1] <= py <= title[3]:
                        rgb = ACCENT
                    elif (subtitle[0] <= px <= subtitle[2]
                          and subtitle[1] <= py <= subtitle[3]):
                        rgb = FAINT
            if rgb is None:
                mask[y * row_bytes + x // 8] |= 0x80 >> (x % 8)
                continue
            i = (y * size + x) * 4
            color[i] = rgb[2]
            color[i + 1] = rgb[1]
            color[i + 2] = rgb[0]
            color[i + 3] = 0xFF
    return color, bytes(mask)


def make_icon(size: int) -> int:
    """Build an HICON from the drawn pixels; caller owns DestroyIcon."""
    color, mask = icon_pixels(size)
    hdc = gdi32.CreateCompatibleDC(None)
    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = size
    bmi.bmiHeader.biHeight = -size
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = 0  # BI_RGB
    bits = ctypes.c_void_p()
    hbm = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0,
                                 ctypes.byref(bits), None, 0)
    hmask = gdi32.CreateBitmap(size, size, 1, 1, mask)
    if not hbm or not hmask:
        gdi32.DeleteObject(hbm)
        gdi32.DeleteObject(hmask)
        gdi32.DeleteDC(hdc)
        return 0
    ctypes.memmove(bits.value, bytes(color), len(color))
    info = ICONINFO(True, 0, 0, hmask, hbm)
    hicon = user32.CreateIconIndirect(ctypes.byref(info))
    gdi32.DeleteObject(hbm)
    gdi32.DeleteObject(hmask)
    gdi32.DeleteDC(hdc)
    return int(hicon or 0)


def tray_size() -> int:
    size = 0
    try:
        size = min(user32.GetSystemMetrics(SM_CXSMICON),
                   user32.GetSystemMetrics(SM_CYSMICON))
    except Exception:
        size = 0
    return size if size >= 16 else 16


class TrayIcon:
    """Tray icon with a small menu; poll() feeds the Tk thread."""

    def __init__(self, tip: str = TIP_TEXT, log=None):
        self._tip = tip[:127]
        self._log = log
        self._queue: queue.Queue[str] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._stopping = False
        self._hwnd = 0
        self._hicon = 0
        self._taskbar_created = 0
        self._proc = WNDPROC(self._on_message)
        self.added = False

    # ------------------------------------------------------------ public
    def start(self) -> None:
        self._stopping = False
        self._ready.clear()
        self._thread = threading.Thread(
            target=self._run, name="qw-tray", daemon=True
        )
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def stop(self) -> None:
        self._stopping = True
        self._ready.wait(timeout=2.0)
        hwnd = self._hwnd
        if hwnd:
            user32.PostMessageW(wintypes.HWND(hwnd), WM_CLOSE, 0, 0)
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2.0)
            if thread.is_alive():
                if self._log:
                    self._log.warning(
                        "tray thread did not exit; removing icon directly"
                    )
                self._remove()
        else:
            self._remove()
        self._thread = None

    def poll(self) -> list[str]:
        actions: list[str] = []
        while True:
            try:
                actions.append(self._queue.get_nowait())
            except queue.Empty:
                return actions

    # ------------------------------------------------------------ thread
    def _run(self) -> None:
        try:
            self._loop()
        except Exception:
            if self._log:
                self._log.exception("tray loop failed")
        finally:
            self._ready.set()

    def _loop(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.lpfnWndProc = ctypes.cast(self._proc, ctypes.c_void_p)
        wc.hInstance = hinst
        wc.lpszClassName = CLASS_NAME
        user32.RegisterClassW(ctypes.byref(wc))
        # A hidden top-level window (not HWND_MESSAGE) so TaskbarCreated
        # broadcasts still reach it when Explorer restarts.
        hwnd = user32.CreateWindowExW(
            WS_EX_TOOLWINDOW, CLASS_NAME, "QuietWords", 0, 0, 0, 0, 0,
            None, None, hinst, None,
        )
        self._hwnd = int(hwnd or 0)
        if not self._hwnd:
            if self._log:
                self._log.warning("tray window creation failed")
            return
        try:
            self._taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
            self._hicon = make_icon(tray_size())
            if not self._stopping:
                self._add()
            self._ready.set()
            if self._stopping:
                return
            msg = wintypes.MSG()
            while True:
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    if ret < 0 and self._log:
                        self._log.warning("tray GetMessage failed")
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._remove()
            hwnd = self._hwnd
            if hwnd:
                user32.DestroyWindow(wintypes.HWND(hwnd))
            self._hwnd = 0
            self._ready.set()

    def _data(self) -> NOTIFYICONDATAW:
        data = NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        data.hWnd = wintypes.HWND(self._hwnd)
        data.uID = 1
        data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        data.uCallbackMessage = WM_TRAY
        data.hIcon = wintypes.HICON(self._hicon)
        data.szTip = self._tip
        return data

    def _add(self) -> bool:
        if not self._hicon:
            if self._log:
                self._log.warning("tray icon creation failed")
            return False
        data = self._data()
        ok = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(data)))
        self.added = ok
        if self._log:
            if ok:
                self._log.info("tray icon added")
            else:
                self._log.warning("tray NIM_ADD failed")
        return ok

    def _remove(self) -> bool:
        hwnd = self._hwnd
        if not hwnd:
            return False
        was_added = self.added
        data = self._data()
        ok = bool(shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(data)))
        self.added = False
        if self._log:
            if ok:
                self._log.info("tray icon removed")
            elif was_added:
                self._log.warning("tray NIM_DELETE failed")
        return ok

    def _on_message(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                if lparam == WM_LBUTTONUP:
                    self._queue.put("show")
                elif lparam == WM_RBUTTONUP:
                    self._menu(hwnd)
                return 0
            if msg == WM_CLOSE:
                self._stopping = True
                user32.PostQuitMessage(0)
                return 0
            if msg == WM_DESTROY:
                if self._hicon:
                    user32.DestroyIcon(wintypes.HICON(self._hicon))
                    self._hicon = 0
                user32.PostQuitMessage(0)
                return 0
            if self._taskbar_created and msg == self._taskbar_created:
                # Explorer restarted: put the icon back.
                if self._log:
                    self._log.info("taskbar recreated; restoring tray icon")
                self._remove()
                self._add()
                return 0
        except Exception:
            if self._log:
                self._log.exception("tray message failed")
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _build_menu(self) -> int:
        menu = user32.CreatePopupMenu()
        user32.AppendMenuW(menu, MF_STRING, CMD_SHOW, LABEL_SHOW)
        user32.AppendMenuW(menu, MF_STRING, CMD_HIDE, LABEL_HIDE)
        user32.AppendMenuW(menu, MF_STRING, CMD_PANEL, LABEL_PANEL)
        user32.AppendMenuW(menu, MF_STRING, CMD_HELP, LABEL_HELP)
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, CMD_SUPPORT, LABEL_SUPPORT)
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, CMD_QUIT, LABEL_QUIT)
        return int(menu or 0)

    def _menu(self, hwnd) -> None:
        menu = self._build_menu()
        if not menu:
            return
        point = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        user32.SetForegroundWindow(hwnd)
        choice = user32.TrackPopupMenu(
            wintypes.HMENU(menu),
            TPM_RETURNCMD | TPM_RIGHTBUTTON | TPM_NONOTIFY,
            point.x, point.y, 0, hwnd, None,
        )
        user32.PostMessageW(hwnd, WM_NULL, 0, 0)
        user32.DestroyMenu(wintypes.HMENU(menu))
        if choice == CMD_SHOW:
            self._queue.put("show")
        elif choice == CMD_HIDE:
            self._queue.put("hide")
        elif choice == CMD_PANEL:
            self._queue.put("panel")
        elif choice == CMD_HELP:
            self._queue.put("help")
        elif choice == CMD_SUPPORT:
            self._queue.put("support")
        elif choice == CMD_QUIT:
            self._queue.put("quit")
