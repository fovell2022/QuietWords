"""Global hotkeys via RegisterHotKey + a dedicated message-loop thread.

The Tk thread polls ``poll()``; no Tk call ever happens on the hotkey thread.
"""
from __future__ import annotations

import ctypes
import queue
import threading
from ctypes import wintypes

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
PM_NOREMOVE = 0x0000

_VK_NAMES = {
    "SPACE": 0x20,
    "ENTER": 0x0D,
    "TAB": 0x09,
    "UP": 0x26,
    "DOWN": 0x28,
    "LEFT": 0x25,
    "RIGHT": 0x27,
    "HOME": 0x24,
    "END": 0x23,
    "PAGEUP": 0x21,
    "PAGEDOWN": 0x22,
    "[": 0xDB,
    "]": 0xDD,
    ";": 0xBA,
    "'": 0xDE,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
    "-": 0xBD,
    "=": 0xBB,
    "`": 0xC0,
}
for _i in range(1, 13):
    _VK_NAMES[f"F{_i}"] = 0x6F + _i
for _c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789":
    _VK_NAMES[_c] = ord(_c)

PRESETS = {
    "default": {
        "toggle": "Ctrl+Alt+H",
        "next": "Ctrl+Alt+J",
        "fail": "Ctrl+Alt+K",
        "fuzzy": "Ctrl+Alt+M",
        "pass": "Ctrl+Alt+L",
        "brief": "Ctrl+Alt+B",
        "panel": "Ctrl+Alt+P",
    },
    "safe": {
        "toggle": "Ctrl+Shift+Alt+H",
        "next": "Ctrl+Shift+Alt+J",
        "fail": "Ctrl+Shift+Alt+K",
        "fuzzy": "Ctrl+Shift+Alt+M",
        "pass": "Ctrl+Shift+Alt+L",
        "brief": "Ctrl+Shift+Alt+B",
        "panel": "Ctrl+Shift+Alt+O",
    },
    "off": {},
}

PRESET_LABELS = {
    "default": "常用组合",
    "safe": "避让组合",
    "off": "关闭",
}

ACTION_LABELS = {
    "toggle": "显示 / 隐藏",
    "next": "翻面 / 下一张",
    "fail": "不认识 / 忘了",
    "fuzzy": "模糊 / 不确定",
    "pass": "认识 / 记得",
    "brief": "简报模式",
    "panel": "打开词库",
}


def parse_combo(combo: str) -> tuple[int, int]:
    mods = 0
    vk = None
    for part in [p.strip() for p in combo.split("+") if p.strip()]:
        key = part.upper()
        if key in ("CTRL", "CONTROL"):
            mods |= MOD_CONTROL
        elif key == "ALT":
            mods |= MOD_ALT
        elif key == "SHIFT":
            mods |= MOD_SHIFT
        elif key == "WIN":
            mods |= MOD_WIN
        elif key in _VK_NAMES:
            vk = _VK_NAMES[key]
        else:
            raise ValueError(f"不支持的按键：{part}")
    if vk is None:
        raise ValueError(f"缺少主键：{combo}")
    return mods, vk


class HotkeyManager(threading.Thread):
    def __init__(self, bindings: dict[str, str] | None = None):
        super().__init__(daemon=True, name="quietwords-hotkeys")
        self.bindings = dict(bindings or {})
        self._events: queue.Queue[str] = queue.Queue()
        self._status: dict[str, bool] = {}
        self._ready = threading.Event()
        self._thread_id: int | None = None
        self._registered: dict[int, str] = {}

    # -- public API ------------------------------------------------
    def start(self) -> None:  # type: ignore[override]
        super().start()
        self._ready.wait(timeout=2.0)

    def poll(self) -> list[str]:
        out = []
        while True:
            try:
                out.append(self._events.get_nowait())
            except queue.Empty:
                break
        return out

    def status(self) -> dict[str, bool]:
        return dict(self._status)

    def stop(self) -> None:
        if self._thread_id:
            try:
                user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass
        if self.is_alive():
            self.join(timeout=1.5)

    # -- thread ----------------------------------------------------
    def run(self) -> None:
        self._thread_id = int(kernel32.GetCurrentThreadId())
        msg = wintypes.MSG()
        # Force creation of this thread's message queue before RegisterHotKey.
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)

        idx = 1
        for action, combo in self.bindings.items():
            try:
                mods, vk = parse_combo(combo)
            except ValueError:
                self._status[action] = False
                continue
            ok = bool(user32.RegisterHotKey(None, idx, mods | MOD_NOREPEAT, vk))
            self._status[action] = ok
            if ok:
                self._registered[idx] = action
                idx += 1
        self._ready.set()

        try:
            while True:
                ret = int(user32.GetMessageW(ctypes.byref(msg), None, 0, 0))
                if ret == 0 or ret == -1:
                    break
                if msg.message == WM_HOTKEY:
                    action = self._registered.get(int(msg.wParam))
                    if action:
                        self._events.put(action)
        finally:
            for hotkey_id in list(self._registered):
                try:
                    user32.UnregisterHotKey(None, hotkey_id)
                except Exception:
                    pass
