"""Small, click-through Win32 layer for card transitions.

Only the destination Tk client is copied. On collapse that is the word strip
or the tab, so a revealed answer cannot linger in a shrinking preview.
"""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
from functools import lru_cache
from math import exp, hypot

from .winutil import gdi32, user32, parent_hwnd


def spring(t: float) -> float:
    """Critically damped unit step, normalized to land on the exact last frame."""
    return (1 - (1 + 7.5 * t) * exp(-7.5 * t)) / (1 - 8.5 * exp(-7.5))


def interpolate(start, end, progress):
    """Interpolate edges independently, keeping a shared dock edge stationary."""
    x, y, w, h = start
    u, v, a, b = end
    left = round(x + (u - x) * progress)
    top = round(y + (v - y) * progress)
    right = round(x + w + (u + a - x - w) * progress)
    bottom = round(y + h + (v + b - y - h) * progress)
    return left, top, right - left, bottom - top


class _Header(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("width", wt.LONG), ("height", wt.LONG),
                ("planes", wt.WORD), ("bits", wt.WORD), ("unused", wt.DWORD * 6)]


class _Blend(ct.Structure):
    _fields_ = [("op", wt.BYTE), ("flags", wt.BYTE),
                ("alpha", wt.BYTE), ("format", wt.BYTE)]


def _api(dll, name, result, *arguments):
    # Indexing creates a private function object. The tray uses its own
    # BITMAPINFO structure with the same CreateDIBSection entry point.
    fn = dll[name]
    fn.argtypes = arguments
    fn.restype = result
    return fn


_int, _uint, _dc, _handle, _window = ct.c_int, wt.UINT, wt.HDC, wt.HANDLE, wt.HWND
_get_dc = _api(user32, "GetDC", _dc, _window)
_release = _api(user32, "ReleaseDC", _int, _window, _dc)
_create_dc = _api(gdi32, "CreateCompatibleDC", _dc, _dc)
_delete_dc = _api(gdi32, "DeleteDC", wt.BOOL, _dc)
_dib = _api(gdi32, "CreateDIBSection", _handle, _dc, ct.POINTER(_Header),
            _uint, ct.POINTER(ct.c_void_p), _handle, wt.DWORD)
_select = _api(gdi32, "SelectObject", _handle, _dc, _handle)
_copy = _api(gdi32, "BitBlt", wt.BOOL, _dc, _int, _int, _int, _int, _dc,
             _int, _int, wt.DWORD)
_stretch = _api(gdi32, "StretchBlt", wt.BOOL, _dc, _int, _int, _int, _int,
                _dc, _int, _int, _int, _int, wt.DWORD)
_set_mode = _api(gdi32, "SetStretchBltMode", _int, _dc, _int)
_create = _api(user32, "CreateWindowExW", _window, wt.DWORD, wt.LPCWSTR,
               wt.LPCWSTR, wt.DWORD, _int, _int, _int, _int, _window,
               wt.HMENU, wt.HINSTANCE, ct.c_void_p)
_show = _api(user32, "ShowWindow", wt.BOOL, _window, _int)
_destroy = _api(user32, "DestroyWindow", wt.BOOL, _window)
_update = _api(user32, "UpdateLayeredWindow", wt.BOOL, _window, _dc,
               ct.POINTER(wt.POINT), ct.POINTER(wt.SIZE), _dc,
               ct.POINTER(wt.POINT), wt.DWORD, ct.POINTER(_Blend), wt.DWORD)
_SRCCOPY = 0x00CC0020


def _require(result):
    if not result:
        raise OSError("Card animation surface unavailable")
    return result


class _Buffer:
    def __init__(self, source, width, height):
        self.stride = 4 * width
        self.dc = _require(_create_dc(source))
        self.bitmap = self.old = None
        try:
            header = _Header(ct.sizeof(_Header), width, -height, 1, 32)
            address = ct.c_void_p()
            self.bitmap = _require(_dib(source, ct.byref(header), 0,
                                        ct.byref(address), None, 0))
            self.old = _require(_select(self.dc, self.bitmap))
            raw = (ct.c_ubyte * (self.stride * height)).from_address(address.value)
            self.pixels = memoryview(raw).cast("B")
        except Exception:
            self.close()
            raise

    def close(self):
        if self.old:
            _select(self.dc, self.old)
        if self.bitmap:
            gdi32.DeleteObject(self.bitmap)
        _delete_dc(self.dc)


def _bgr(color):
    return bytes.fromhex(color.lstrip("#"))[::-1]


@lru_cache(maxsize=64)
def _corners(radius, surface, border):
    """Precompute only the antialiased corner tiles, in premultiplied BGRA."""
    rows = []
    for y in range(radius):
        row = []
        for x in range(radius):
            d = radius - hypot(radius - x - .5, radius - y - .5)
            alpha = min(1, max(0, d + .5))
            fill = min(1, max(0, d - .5))
            pixel = [round(alpha * (b + (s - b) * fill)) for s, b in zip(surface, border)]
            row.append(bytes((*pixel, round(255 * alpha))))
        rows.append((b"".join(row), b"".join(reversed(row))))
    return rows


class CardLayer:
    """Keep the real Tk windows still and interactive during a short zoom."""
    def __init__(self, client, start, end, expanding, radius, surface, border):
        self.hwnd = self.source = self.frame = None
        self.rect = self.start = start
        self.end = end
        self.expanding = expanding
        self.radius = radius
        self.bg, self.line = _bgr(surface), _bgr(border)
        owner = _require(parent_hwnd(_require(client)))
        w, h = end[2:]
        width, height = max(w, start[2]), max(h, start[3])
        # Read the private, already painted layered Tk client only. Never
        # sample the desktop, other applications, or a previous answer.
        dc = _require(_get_dc(client))
        try:
            self.source = _Buffer(dc, w, h)
            _require(_copy(self.source.dc, 0, 0, w, h, dc, 0, 0, _SRCCOPY))
            gdi32.GdiFlush()
            # Some remote sessions return an unpainted buffer. Fall back to
            # the live Tk fade instead of ever presenting a black rectangle.
            _require(self.source.pixels.tobytes().count(self.bg) > w * h // 8)
            self._clear_source_edges(w, h)
            self.frame = _Buffer(dc, width, height)
            _set_mode(self.frame.dc, 4)  # HALFTONE
            self.background = memoryview((self.bg + b"\xff") * (width * height))
            self.opaque = memoryview(b"\xff" * (width * height))
            # WS_EX_LAYERED | NOACTIVATE | TRANSPARENT | TOOLWINDOW, WS_POPUP.
            self.hwnd = _require(_create(0x080800A0, "STATIC", "", 0x80000000,
                                         *start, owner, None, None, None))
        except Exception:
            self.close()
            raise
        finally:
            _release(client, dc)
        self.shown = False

    def _clear_source_edges(self, w, h):
        # The clipped-out pixels of a rounded Tk client may be black.
        # Replace the old outline before resampling to prevent dark seams.
        pixels = self.source.pixels
        r = min(self.radius, w // 2, h // 2)
        color = self.bg + b"\xff"
        for y in range(h):
            n = w if y in (0, h - 1) else (r if y < r or y >= h - r else 1)
            i = y * w
            pixels[4*i:4*(i+n)] = pixels[4*(i+w-n):4*(i+w)] = color * n

    def _outline(self, w, h):
        pixels, stride = self.frame.pixels, self.frame.stride
        edge = self.line + b"\xff"
        pixels[:4*w] = pixels[(h-1)*stride:(h-1)*stride+4*w] = edge * w
        for i in range(0, stride * h, stride):
            pixels[i:i+4] = pixels[i+4*w-4:i+4*w] = edge
        r = min(self.radius, w // 2, h // 2)
        for j, (left, right) in enumerate(_corners(r, self.bg, self.line)):
            for i in (stride * j, stride * (h - j - 1)):
                pixels[i:i+4*r] = left
                pixels[i+4*(w-r):i+4*w] = right

    def draw(self, p, opacity):
        rect = interpolate(self.start, self.end, p)
        if self.shown and self.rect == rect:
            return
        self.rect = rect
        x, y, w, h = rect
        _, _, sw, sh = self.end
        buf = self.frame
        size = buf.stride * h
        # Scale uniformly while the surrounding outline changes aspect ratio.
        # A closing plate carries just the small tab or word, at reading size.
        buf.pixels[:size] = self.background[:size]
        scale = min(w / sw, h / sh) if self.expanding else 1 + .15 * (1 - p)
        dw, dh = max(1, round(sw * scale)), max(1, round(sh * scale))
        _require(_stretch(buf.dc, (w - dw) // 2, (h - dh) // 2, dw, dh,
                          self.source.dc, 0, 0, sw, sh, _SRCCOPY))
        gdi32.GdiFlush()
        buf.pixels[3:size:4] = self.opaque[:size // 4]
        self._outline(w, h)
        blend = _Blend(0, 0, round(255 * opacity * (.7 + .3 * p)), 1)
        _require(_update(self.hwnd, None, ct.byref(wt.POINT(x, y)),
                         ct.byref(wt.SIZE(w, h)), buf.dc, ct.byref(wt.POINT()),
                         0, ct.byref(blend), 2))
        if not self.shown:
            _show(self.hwnd, 4)  # SW_SHOWNOACTIVATE
            self.shown = True

    def close(self):
        if self.hwnd:
            _destroy(self.hwnd)
            self.hwnd = None
        for buffer in (self.source, self.frame):
            if buffer:
                buffer.close()
        self.source = self.frame = None
