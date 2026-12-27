"""Visual language for QuietWords: dark, quiet, low-contrast.

Nothing here depends on ttk themes beyond what ``install_ttk`` sets up.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable

# ---------------------------------------------------------------- palette
# Two palettes. ``apply`` copies one into the module globals, so every widget
# built afterwards picks up the right colours; switching rebuilds the widgets
# (app.set_theme) instead of re-tinting them one by one.
DARK = {
    "BG": "#0f1115",          # window background
    "SURFACE": "#161920",     # card / panel surface
    "SURFACE_2": "#1c2029",   # raised surface
    "SURFACE_3": "#242a35",   # hover / chip
    "BORDER": "#2b323e",
    "BORDER_SOFT": "#222833",
    "FG": "#e9ecf3",
    "SOFT": "#c4cad6",
    "DIM": "#8a94a5",
    "FAINT": "#5a6270",
    "ACCENT": "#8fa9f2",
    "ACCENT_SOFT": "#26324d",
    "ACCENT_FG": "#b9c8ff",
    "OK": "#83c79a",
    "OK_SOFT": "#1d2d24",
    "BAD": "#df8580",
    "BAD_SOFT": "#342023",
    "GOLD": "#d9b878",
    "SCROLL_ACTIVE": "#39414f",
    "KNOB_ON": "#e9ecf3",
    "KNOB_OFF": "#9aa4b4",
}

LIGHT = {
    "BG": "#f5f6f9",          # window background
    "SURFACE": "#ffffff",     # card / panel surface
    "SURFACE_2": "#eef1f6",
    "SURFACE_3": "#e3e8f0",
    "BORDER": "#d9dfe9",
    "BORDER_SOFT": "#ecf0f6",
    "FG": "#1c2333",
    "SOFT": "#39435a",
    "DIM": "#6a7488",
    "FAINT": "#98a1b2",
    "ACCENT": "#4b63c9",
    "ACCENT_SOFT": "#e2e8ff",
    "ACCENT_FG": "#2c3f9e",
    "OK": "#2f8a55",
    "OK_SOFT": "#e2f3e9",
    "BAD": "#bf514b",
    "BAD_SOFT": "#fce9e8",
    "GOLD": "#9a7320",
    "SCROLL_ACTIVE": "#c7d0df",
    "KNOB_ON": "#ffffff",
    "KNOB_OFF": "#ffffff",
}

PALETTES = {"dark": DARK, "light": LIGHT}
MODE = "dark"
TINT = "#ffffff"   # what ``lift`` mixes toward: away from the page surface


def apply(name: str) -> str:
    """Make ``name`` the active palette; returns the name that won."""
    global MODE, TINT
    MODE = name if name in PALETTES else "dark"
    globals().update(PALETTES[MODE])
    TINT = "#000000" if MODE == "light" else "#ffffff"
    return MODE


apply("dark")

FONT = "Microsoft YaHei UI"
MONO = "Cascadia Mono"
SERIF = "Georgia"

SCALE = 1.0


def init_scale(root: tk.Misc) -> float:
    """Font sizes are in points and scale with Tk; pixel geometry must too."""
    global SCALE
    try:
        raw = float(root.tk.call("tk", "scaling")) / (96.0 / 72.0)
    except Exception:
        raw = 1.0
    SCALE = max(0.85, min(1.6, raw))
    return SCALE


def px(value: float) -> int:
    return int(round(value * SCALE))


CARD_SCALE_MIN = 0.8
CARD_SCALE_MAX = 1.2


def clamp_card_scale(value) -> float:
    """Keep the card zoom inside the range that still lays out cleanly."""
    try:
        zoom = float(value)
    except (TypeError, ValueError):
        return 1.0
    return round(max(CARD_SCALE_MIN, min(CARD_SCALE_MAX, zoom)), 2)


def f_ui(size: int = 10, weight: str = "normal") -> tuple:
    return (FONT, size, weight)


def f_mono(size: int = 9, weight: str = "normal") -> tuple:
    return (MONO, size, weight)


def f_serif(size: int = 20, weight: str = "bold") -> tuple:
    return (SERIF, size, weight)


# ---------------------------------------------------------------- helpers
def mix(c1: str, c2: str, t: float) -> str:
    """Blend two #rrggbb colors."""
    t = max(0.0, min(1.0, t))
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{int(round(a[i] + (b[i] - a[i]) * t)):02x}" for i in range(3))


def lift(color: str, amount: float = 0.08) -> str:
    """Move a colour away from the surface behind it (hover states)."""
    return mix(color, TINT, amount)


def sink(color: str, amount: float = 0.08) -> str:
    return mix(color, "#000000", amount)


def hline(parent: tk.Misc, color: str | None = None, padx: int = 0) -> tk.Frame:
    line = tk.Frame(parent, bg=color or BORDER_SOFT, height=1, bd=0,
                    highlightthickness=0)
    line.pack(fill="x", padx=padx)
    return line


def vline(parent: tk.Misc, color: str | None = None) -> tk.Frame:
    return tk.Frame(parent, bg=color or BORDER_SOFT, width=1, bd=0,
                    highlightthickness=0)


# ---------------------------------------------------------------- widgets
class Btn(tk.Label):
    """Flat label-as-button, fully controlled so it matches the dark theme."""

    def __init__(
        self,
        master,
        text: str = "",
        command=None,
        *,
        bg: str | None = None,
        fg: str | None = None,
        hover_bg: str | None = None,
        hover_fg: str | None = None,
        font=None,
        padx: int = 12,
        pady: int = 6,
        width: int = 0,
        anchor: str = "center",
        tooltip: str | Callable[[], str] | None = None,
        **kw,
    ):
        bg = bg or SURFACE_3
        fg = fg or SOFT
        super().__init__(
            master,
            text=text,
            bg=bg,
            fg=fg,
            font=font or f_ui(9),
            padx=px(padx),
            pady=px(pady),
            width=width,
            anchor=anchor,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            takefocus=0,
            **kw,
        )
        self._enabled = True
        self._command = command
        self._bg = bg
        self._fg = fg
        self._hover_bg = hover_bg or lift(bg, 0.07)
        self._hover_fg = hover_fg or fg
        self.bind("<Enter>", self._on_enter, add="+")
        self.bind("<Leave>", self._on_leave, add="+")
        self.bind("<Button-1>", self._on_press, add="+")
        self.bind("<ButtonRelease-1>", self._on_release, add="+")
        if tooltip:
            Tooltip(self, tooltip)

    # -- state
    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled
        self.configure(cursor="hand2" if enabled else "arrow")
        if enabled:
            self.configure(bg=self._bg, fg=self._fg)
        else:
            self.configure(bg=self._bg, fg=FAINT)

    def set_text(self, text: str) -> None:
        self.configure(text=text)

    def set_command(self, command) -> None:
        self._command = command

    def set_colors(self, bg: str, fg: str, hover_bg: str | None = None,
                   hover_fg: str | None = None) -> None:
        self._bg, self._fg = bg, fg
        self._hover_bg = hover_bg or lift(bg, 0.08)
        self._hover_fg = hover_fg or fg
        self.configure(bg=bg, fg=fg)

    # -- events
    def _on_enter(self, _e=None):
        if self._enabled:
            self.configure(bg=self._hover_bg, fg=self._hover_fg)

    def _on_leave(self, _e=None):
        if self._enabled:
            self.configure(bg=self._bg, fg=self._fg)

    def _on_press(self, _e=None):
        if self._enabled:
            self.configure(bg=sink(self._hover_bg, 0.10))

    def _on_release(self, e=None):
        if not self._enabled:
            return
        inside = (
            0 <= (e.x if e else 0) < self.winfo_width()
            and 0 <= (e.y if e else 0) < self.winfo_height()
        )
        self.configure(bg=self._hover_bg if inside else self._bg)
        if inside and self._command:
            self._command()


class IconBtn(Btn):
    def __init__(self, master, text, command=None, *, size=10, **kw):
        kw.setdefault("padx", 6)
        kw.setdefault("pady", 2)
        kw.setdefault("bg", SURFACE)
        kw.setdefault("fg", DIM)
        kw.setdefault("hover_bg", SURFACE_3)
        kw.setdefault("hover_fg", FG)
        super().__init__(master, text, command, font=f_ui(size), **kw)


class Segmented(tk.Frame):
    """Small segmented control: a row of quiet tabs."""

    def __init__(self, master, options, *, command=None, bg: str | None = None,
                 font=None, padx: int = 11, pady: int = 5,
                 active_bg: str | None = None, active_fg: str | None = None,
                 gap: int = 2):
        bg = bg or SURFACE
        active_bg = active_bg or SURFACE_3
        active_fg = active_fg or FG
        super().__init__(master, bg=bg, bd=0, highlightthickness=0)
        self._bg = bg
        self._command = command
        self._active_bg = active_bg
        self._active_fg = active_fg
        self._font = font or f_ui(9)
        self._padx = padx
        self._pady = pady
        self._gap = gap
        self._buttons: dict[str, tk.Label] = {}
        self._value = None
        self.set_options(options)

    def set_options(self, options) -> None:
        for w in self.winfo_children():
            w.destroy()
        self._buttons.clear()
        for i, (key, label) in enumerate(options):
            b = tk.Label(
                self, text=label, bg=self._bg, fg=DIM, font=self._font,
                padx=px(self._padx), pady=px(self._pady), bd=0,
                highlightthickness=0, cursor="hand2", takefocus=0,
            )
            b.pack(side="left", padx=(0 if i == 0 else px(self._gap), 0))
            b.bind("<Button-1>", lambda _e, k=key: self.select(k, notify=True))
            b.bind("<Enter>", lambda _e, k=key: self._hover(k, True))
            b.bind("<Leave>", lambda _e, k=key: self._hover(k, False))
            self._buttons[key] = b
        if self._value in self._buttons:
            self.select(self._value)
        elif options:
            self.select(options[0][0])

    def _hover(self, key, entering: bool) -> None:
        if key == self._value:
            return
        b = self._buttons[key]
        b.configure(bg=lift(self._bg, 0.04) if entering else self._bg,
                    fg=SOFT if entering else DIM)

    def select(self, key, notify: bool = False) -> None:
        if key not in self._buttons:
            return
        self._value = key
        for k, b in self._buttons.items():
            active = k == key
            b.configure(bg=self._active_bg if active else self._bg,
                        fg=self._active_fg if active else DIM)
        if notify and self._command:
            self._command(key)

    def get(self):
        return self._value


class Toggle(tk.Canvas):
    """A 38x21 pill switch."""

    def __init__(self, master, value: bool = False, command=None, *,
                 bg: str | None = None):
        bg = bg or BG
        super().__init__(master, width=px(40), height=px(22), bg=bg,
                         bd=0, highlightthickness=0, cursor="hand2", takefocus=0)
        self._value = bool(value)
        self._command = command
        self._bg = bg
        self.bind("<Button-1>", self._click)
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        w, h = px(40), px(22)
        pad = px(2)
        track = ACCENT if self._value else SURFACE_3
        self.create_oval(pad, pad, h - pad, h - pad, fill=track, outline="")
        self.create_oval(w - h + pad, pad, w - pad, h - pad, fill=track, outline="")
        self.create_rectangle(h / 2, pad, w - h / 2, h - pad, fill=track, outline="")
        knob_d = h - px(6)
        x = (w - h + px(3)) if self._value else px(3)
        self.create_oval(x, px(3), x + knob_d, px(3) + knob_d,
                         fill=KNOB_ON if self._value else KNOB_OFF, outline="")

    def _click(self, _e=None):
        self.set(not self._value, notify=True)

    def set(self, value: bool, notify: bool = False) -> None:
        self._value = bool(value)
        self._draw()
        if notify and self._command:
            self._command(self._value)

    def get(self) -> bool:
        return self._value


class Tooltip:
    """Hover bubble; ``text`` may be a str or a callable resolved on show."""

    _visible = None

    def __init__(self, widget: tk.Misc, text, *, delay: int = 500):
        self.widget = widget
        self.text = text
        self.delay = delay
        self._after = None
        self._tip = None
        widget.bind("<Enter>", self._schedule, add="+")
        for event in ("<Leave>", "<ButtonPress>", "<Unmap>", "<Destroy>"):
            widget.bind(event, self.hide, add="+")

    def _schedule(self, _e=None):
        self._cancel()
        self._after = self.widget.after(self.delay, self._show)

    def _cancel(self):
        if self._after:
            try:
                self.widget.after_cancel(self._after)
            except Exception:
                pass
            self._after = None

    def _show(self):
        self._after = None
        if self._tip or not self.widget.winfo_viewable():
            return
        text = self.text() if callable(self.text) else self.text
        if not text:
            return
        self.dismiss()
        x = self.widget.winfo_rootx() + px(4)
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + px(4)
        tip = tk.Toplevel(self.widget)
        tip.withdraw()
        tip.wm_overrideredirect(True)
        tip.configure(bg=BORDER)
        try:
            tip.attributes("-topmost", True)
        except Exception:
            pass
        label = tk.Label(
            tip, text=text, bg=SURFACE_2, fg=SOFT, font=f_ui(8),
            padx=px(8), pady=px(5), justify="left",
            wraplength=px(320), bd=0, highlightthickness=0,
        )
        label.pack(padx=1, pady=1)
        tip.update_idletasks()
        if self.widget.tk.call("tk", "windowingsystem") == "win32":
            from .winutil import monitor_work_area
            left, top, right, bottom = monitor_work_area(x, self.widget.winfo_rooty())
        else:
            left, top, right, bottom = 0, 0, tip.winfo_screenwidth(), tip.winfo_screenheight()
        x = max(left, min(x, right - tip.winfo_reqwidth() - px(8)))
        if y + tip.winfo_reqheight() > bottom - px(8):
            y = max(top, self.widget.winfo_rooty() - tip.winfo_reqheight() - px(4))
        tip.geometry(f"+{x}+{y}")
        self._tip = tip
        Tooltip._visible = self
        tip.deiconify()

    @classmethod
    def dismiss(cls) -> None:
        if cls._visible:
            cls._visible.hide()

    def hide(self, _e=None):
        self._cancel()
        if Tooltip._visible is self:
            Tooltip._visible = None
        if self._tip:
            try:
                self._tip.destroy()
            except Exception:
                pass
            self._tip = None


# ---------------------------------------------------------------- ttk
def install_ttk(root: tk.Misc) -> None:
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    style.configure(
        "Treeview",
        background=SURFACE,
        fieldbackground=SURFACE,
        foreground=SOFT,
        borderwidth=0,
        relief="flat",
        rowheight=px(31),
        font=f_ui(9),
    )
    style.map(
        "Treeview",
        background=[("selected", ACCENT_SOFT)],
        foreground=[("selected", FG)],
    )
    style.configure(
        "Treeview.Heading",
        background=SURFACE_2,
        foreground=DIM,
        relief="flat",
        borderwidth=0,
        padding=(px(8), px(7)),
        font=f_ui(8, "bold"),
    )
    style.map(
        "Treeview.Heading",
        background=[("active", SURFACE_3)],
        foreground=[("active", SOFT)],
    )
    style.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])

    style.configure(
        "Vertical.TScrollbar",
        background=SURFACE_3,
        troughcolor=BG,
        bordercolor=BG,
        arrowcolor=DIM,
        darkcolor=SURFACE_3,
        lightcolor=SURFACE_3,
        width=px(10),
        arrowsize=px(10),
    )
    style.map(
        "Vertical.TScrollbar",
        background=[("active", SCROLL_ACTIVE)],
    )
    style.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(0, 0, 0, 0),
                    highlightthickness=0, bordercolor=BG, lightcolor=BG, darkcolor=BG)
    style.configure(
        "TNotebook.Tab",
        background=BG,
        foreground=DIM,
        padding=(px(16), px(8)),
        borderwidth=0,
        bordercolor=BG,
        lightcolor=BG,
        darkcolor=BG,
        font=f_ui(10),
    )
    style.map(
        "TNotebook.Tab",
        background=[("selected", SURFACE_2)],
        foreground=[("selected", FG)],
        lightcolor=[("selected", SURFACE_2)],
        darkcolor=[("selected", SURFACE_2)],
    )
    # The Windows theme grows the active tab a couple of pixels, which drops
    # its label below the other tabs; the panel draws its own tab strip instead.
    style.configure("TCombobox", fieldbackground=SURFACE_2, background=SURFACE_3,
                    foreground=SOFT, arrowcolor=DIM, borderwidth=0)
    root.option_add("*TCombobox*Listbox.background", SURFACE_2)
    root.option_add("*TCombobox*Listbox.foreground", SOFT)


def entry(parent, *, width: int = 20, font=None,
          bg: str | None = None) -> tk.Entry:
    return tk.Entry(
        parent,
        bg=bg or SURFACE_2,
        fg=FG,
        insertbackground=ACCENT,
        relief="flat",
        bd=0,
        highlightthickness=1,
        highlightbackground=BORDER,
        highlightcolor=ACCENT,
        font=font or f_ui(10),
        width=width,
    )


def textbox(parent, *, height: int = 3, font=None) -> tk.Text:
    return tk.Text(
        parent,
        bg=SURFACE_2,
        fg=SOFT,
        insertbackground=ACCENT,
        selectbackground=ACCENT_SOFT,
        selectforeground=FG,
        relief="flat",
        bd=0,
        highlightthickness=1,
        highlightbackground=BORDER,
        highlightcolor=ACCENT,
        font=font or f_ui(10),
        height=height,
        wrap="word",
        padx=px(6),
        pady=px(4),
    )
