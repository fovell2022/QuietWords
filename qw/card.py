"""The always-on-top word card - the part you actually see while working."""
from __future__ import annotations

import time
import tkinter as tk
from tkinter import font as tkfont

from . import theme as t
from . import winutil
from .db import Word
from .homophone import gloss
from .motion import CardLayer, spring
from .hotkeys import PRESETS

BASE_W = 428
BASE_H = 166
BASE_BRIEF_W = 248
BASE_BRIEF_H = 38


def _round_widget(widget: tk.Widget, radius: int) -> None:
    """Follow size changes without recreating a region on each drag event."""
    last = None

    def resize(event):
        nonlocal last
        hwnd = widget.winfo_id()
        size = hwnd, event.width, event.height
        if hwnd and size != last:
            last = size
            winutil.round_region(hwnd, event.width, event.height, radius)

    widget.bind("<Configure>", resize, add="+")


_base_px = t.px


def dock_tab_size(edge: str) -> tuple[int, int]:
    thick, length = _base_px(9), _base_px(88)
    if edge in ("left", "right"):
        return thick, length
    return length, thick


class CardView:
    def px(self, value: float) -> int:
        return max(1, int(round(t.px(value) * self.zoom)))

    def _font_px(self, size: float) -> int:
        # Tk interprets negative sizes as pixels. Scale text and the fixed
        # card geometry together, including at desktop DPI above our cap.
        return -max(8, self.px(size * 96 / 72))

    def f_ui(self, size: int = 10, weight: str = "normal") -> tuple:
        return t.f_ui(self._font_px(size), weight)

    def f_mono(self, size: int = 9, weight: str = "normal") -> tuple:
        return t.f_mono(self._font_px(size), weight)

    def f_serif(self, size: int = 20, weight: str = "bold") -> tuple:
        return t.f_serif(self._font_px(size), weight)

    def __init__(self, app):
        self.app = app
        self.root = app.root
        self.zoom = float(getattr(app, "card_scale", 1.0))
        self.w = self.px(BASE_W)
        self.h = self.px(BASE_H)
        self.brief_w = self.px(BASE_BRIEF_W)
        self.brief_h = self.px(BASE_BRIEF_H)
        self.root.configure(bg=t.SURFACE)
        self.container = tk.Frame(self.root, bg=t.BORDER, bd=1, relief="flat")
        self.container.pack(fill="both", expand=True)
        # Keep the full card laid out at all times. Expanding a small layered
        # HWND exposes an unpainted backing surface on some Windows drivers.
        self.strip = tk.Toplevel(self.root)
        self.strip.withdraw()
        self.strip.overrideredirect(True)
        self.strip.configure(bg=t.SURFACE)
        self.strip.attributes("-alpha", 0, "-topmost", self.root.attributes("-topmost"))
        self.strip_border = tk.Frame(self.strip, bg=t.BORDER, bd=1, relief="flat")
        self.strip_border.pack(fill="both", expand=True)
        self._shapes = {}
        self._visible_window = None
        self._opacity = float(self.root.attributes("-alpha"))
        self._pending_frame = None
        self._paint_job = None
        self._layer = None
        self._zoom_from = None
        self._frame_job = None
        self.container.bind("<Configure>", self._shape_card, add="+")
        self.container.bind("<Destroy>", lambda _: self._drop_layer(), add="+")
        self.strip_border.bind("<Configure>", self._shape_card, add="+")
        self._motion_enabled = winutil.animations_enabled()
        self._effects = {}
        self._title_font = tkfont.Font(font=self.f_serif(22))
        self._brief_font = tkfont.Font(font=self.f_serif(11))
        self._mono = tkfont.Font(font=self.f_mono(9))
        self._ui = tkfont.Font(font=self.f_ui(10))
        self._note_font = tkfont.Font(font=self.f_ui(8))
        self._example_font = tkfont.Font(font=self.f_serif(8, "normal"))
        # tkfont.Font(font=spec, underline=1) silently drops the extra style,
        # so build the underlined face from its attributes instead.
        self._mono_link = tkfont.Font(family=t.MONO, size=self._font_px(9), underline=1)
        self._full_gloss = ""
        self._full_phonetic = ""
        self._empty_tip = ""
        self._hint_width = self.w - self.px(34)
        self._build_main()
        self._build_brief()
        self._dock_edge: str | None = None
        self._dock_collapsed = False
        self._build_dock()
        for frame in (self.main, self.brief, self.dock_frame):
            _round_widget(frame, self.px(12) - 1)
            frame.bind("<Map>", self._frame_mapped, add="+")
        self._kind = "due"
        self._hovering = False
        self._drag = None
        self._drag_job = None
        self._drag_moved = False
        self._gloss_popup = None
        self._review_popup = None
        self._popup_job = None
        self._leave_job = None
        self._build_bindings()

    # ------------------------------------------------------------ build
    def _build_main(self) -> None:
        self.main = tk.Frame(self.container, bg=t.SURFACE)
        self.main.place(x=0, y=0, width=self.w - 2, height=self.h - 2)

        self.chip = t.Btn(
            self.main, "本轮", command=lambda: self.app.open_panel("overview"),
            bg=t.SURFACE_2, fg=t.ACCENT, hover_bg=t.SURFACE_3,
            hover_fg=t.ACCENT_FG, font=self.f_ui(8, "bold"), padx=9, pady=3,
            tooltip="本轮进度 · 点击打开面板",
        )
        self.chip.place(x=self.px(14), y=self.px(8), height=self.px(20))

        self.exit_btn = t.Btn(
            self.main, "退出复习", self.app.exit_review,
            bg=t.SURFACE_2, fg=t.DIM, hover_bg=t.SURFACE_3,
            hover_fg=t.FG, font=self.f_ui(8, "bold"), padx=9, pady=3,
            tooltip="退出主动复习，回到主卡片",
        )

        self.stat = tk.Label(
            self.main, text="", bg=t.SURFACE, fg=t.DIM,
            font=self.f_ui(8), cursor="hand2",
        )
        self.stat.place(relx=1.0, x=-self.px(82), y=self.px(8), anchor="ne",
                        height=self.px(20))
        self.stat.bind("<Button-1>", lambda _e: self.app.open_panel("overview"))
        self.stat.bind("<Enter>", self._stat_enter)
        self.stat.bind("<Leave>", self._stat_leave)

        for i, (text, tip, cb) in enumerate(
            (
                ("×", self._hide_tip, self.app.hide),
                ("⋯", "词库与统计  Ctrl+P", self.app.open_panel),
                ("?", "使用说明", lambda: self.app.open_panel("help")),
            )
        ):
            btn = t.IconBtn(
                self.main, text, cb, size=9, padx=5, pady=1,
                bg=t.SURFACE, fg=t.DIM, hover_bg=t.SURFACE_3,
                hover_fg=t.FG, tooltip=tip,
            )
            btn.configure(font=self.f_ui(9))
            btn.place(relx=1.0, x=-self.px(10 + i * 22), y=self.px(7), anchor="ne",
                      width=self.px(20), height=self.px(20))
            _round_widget(btn, self.px(5))

        self.word = tk.Label(
            self.main, text="", bg=t.SURFACE, fg=t.FG,
            font=self._title_font, anchor="w", justify="left",
            bd=0, padx=0, pady=0,
        )
        self.word.place(x=self.px(16), y=self.px(49), anchor="w")
        self._word_tip = t.Tooltip(self.word, lambda: self._full_if_clipped(
            self.word, self.app.current.term if self.app.current else ""))

        self.phonetic = tk.Label(
            self.main, text="", bg=t.SURFACE, fg=t.DIM,
            font=self._mono, anchor="w", justify="left", bd=0, padx=0, pady=0,
        )
        self.phonetic.place(x=self.px(17), y=self.px(70), anchor="nw")
        self._phonetic_tip = t.Tooltip(self.phonetic, lambda: self._full_if_clipped(
            self.phonetic, self._full_phonetic))

        self.gloss = tk.Label(
            self.main, text="", bg=t.SURFACE, fg=t.DIM,
            font=self._mono_link, anchor="w", cursor="hand2", bd=0, padx=0, pady=0,
        )
        self.gloss.bind("<Button-1>", self._edit_gloss)
        self._gloss_tip = t.Tooltip(self.gloss, self._reading_tip)

        self.meaning = tk.Label(
            self.main, text="", bg=t.SURFACE, fg=t.SOFT,
            font=self._ui, anchor="nw", justify="left", bd=0, padx=0, pady=0,
            wraplength=self.w - self.px(32),
        )
        # Clears the phonetic label's descenders (g/p/q tails) at every scale.
        self.meaning.place(x=self.px(16), y=self.px(90), anchor="nw")
        self._definition_tip = t.Tooltip(self.meaning, self._meaning_tip)

        self.example = tk.Label(
            self.main, text="", bg=t.SURFACE, fg=t.DIM,
            font=self._example_font, anchor="nw", justify="left",
            bd=0, padx=0, pady=0,
        )
        self.example.place(x=self.px(16), y=self.px(111), anchor="nw")
        self._example_tip = t.Tooltip(self.example, self._example_text)

        self.hint = tk.Label(
            self.main, text="", bg=t.SURFACE, fg=t.FAINT,
            font=self._note_font, anchor="w", justify="left", bd=0, padx=0, pady=0,
        )
        self.hint.place(x=self.px(16), y=self.h - self.px(23), anchor="w")
        self.hint.bind("<Button-1>", self._on_hint_click)

        # Top centre stays free in every state, so the support link lives
        # there; the reading area below is never covered.
        self.support = tk.Label(
            self.main, text="♡ 支持作者", bg=t.SURFACE, fg=t.FAINT,
            font=self.f_ui(8), cursor="hand2",
        )
        self.support.place(relx=0.43, y=self.px(8), anchor="n", height=self.px(20))
        self.support.bind("<Button-1>",
                          lambda _e: self.app.open_panel("support"))
        self.support.bind("<Enter>",
                          lambda _e: self.support.configure(fg=t.ACCENT))
        self.support.bind("<Leave>",
                          lambda _e: self.support.configure(fg=t.FAINT))
        t.Tooltip(self.support, "支持作者 · 打开面板")

        self.pass_btn = t.Btn(
            self.main, "认识", lambda: self.app.grade("know"),
            bg=t.ACCENT_SOFT, fg=t.ACCENT_FG,
            hover_bg=t.mix(t.ACCENT_SOFT, t.ACCENT, 0.22),
            hover_fg=t.ACCENT_FG, font=self.f_ui(9, "bold"),
        )
        self.fuzzy_btn = t.Btn(
            self.main, "模糊", lambda: self.app.grade("fuzzy"),
            bg=t.SURFACE_3, fg=t.GOLD, hover_bg=t.lift(t.SURFACE_3, 0.10),
            hover_fg=t.GOLD, font=self.f_ui(9),
        )
        self.fail_btn = t.Btn(
            self.main, "不认识", lambda: self.app.grade("unknown"),
            bg=t.SURFACE_3, fg=t.SOFT, hover_bg=t.lift(t.SURFACE_3, 0.10),
            hover_fg=t.FG, font=self.f_ui(9),
        )
        # Only the prompt state uses a third button (custom size).
        self.more_btn = t.Btn(
            self.main, "自定义", self.app.ask_round_size,
            bg=t.SURFACE_3, fg=t.DIM, hover_bg=t.lift(t.SURFACE_3, 0.08),
            hover_fg=t.FG, font=self.f_ui(9),
        )

        # In-card confirmation for moving a review word back to unlearned.
        self.confirm_frame = tk.Frame(self.main, bg=t.SURFACE)
        self.confirm_title = tk.Label(
            self.confirm_frame, text="重新加入未背？", bg=t.SURFACE,
            fg=t.FG, font=self.f_ui(10, "bold"), anchor="w",
        )
        self.confirm_title.place(x=self.px(16), y=self.px(6), anchor="nw")
        self.confirm_note = tk.Label(
            self.confirm_frame, text="", bg=t.SURFACE, fg=t.DIM,
            font=self.f_ui(8), anchor="nw", justify="left",
            wraplength=self.w - self.px(32),
        )
        self.confirm_note.place(x=self.px(16), y=self.px(32), anchor="nw")
        confirm_h = self.h - self.px(30)
        cbtn_h = self.px(27)
        cancel_w = self.px(84)
        ok_w = self.px(112)
        cbtn_y = confirm_h - self.px(9) - cbtn_h
        self.confirm_cancel = t.Btn(
            self.confirm_frame, "取消", self.app.cancel_review_forgot,
            bg=t.SURFACE_3, fg=t.SOFT, hover_bg=t.lift(t.SURFACE_3, 0.10),
            hover_fg=t.FG, font=self.f_ui(9),
        )
        self.confirm_cancel.place(
            x=self.w - self.px(15) - ok_w - self.px(9) - cancel_w,
            y=cbtn_y, width=cancel_w, height=cbtn_h,
        )
        self.confirm_ok = t.Btn(
            self.confirm_frame, "重新加入未背", self.app.confirm_review_forgot,
            bg=t.BAD_SOFT, fg=t.BAD,
            hover_bg=t.mix(t.BAD_SOFT, t.BAD, 0.18), hover_fg=t.BAD,
            font=self.f_ui(9, "bold"),
        )
        self.confirm_ok.place(
            x=self.w - self.px(15) - ok_w, y=cbtn_y,
            width=ok_w, height=cbtn_h,
        )

        for button in (self.chip, self.exit_btn, self.pass_btn, self.fuzzy_btn,
                       self.fail_btn, self.more_btn, self.confirm_ok,
                       self.confirm_cancel):
            _round_widget(button, self.px(6))
        for button in (self.pass_btn, self.fail_btn, self.more_btn):
            button.configure(padx=self.px(7), pady=0)

        for widget in (self.main, self.word, self.phonetic, self.meaning,
                       self.example):
            self._bind_drag(widget)

    def _build_brief(self) -> None:
        self.brief = tk.Frame(self.strip_border, bg=t.SURFACE, cursor="hand2")
        self.brief_word = tk.Label(
            self.brief, text="", bg=t.SURFACE, fg=t.SOFT,
            font=self._brief_font, anchor="w",
        )
        self.brief_word.pack(side="left", padx=(self.px(12), 0), pady=self.px(6))
        self.brief_dot = tk.Label(
            self.brief, text="●", bg=t.SURFACE, fg=t.ACCENT,
            font=self.f_ui(6),
        )
        self.brief_dot.pack(side="right", padx=(0, self.px(10)))
        for widget in (self.brief, self.brief_word, self.brief_dot):
            widget.bind("<ButtonPress-1>", self._press, add="+")
            widget.bind("<B1-Motion>", self._motion, add="+")
            widget.bind("<ButtonRelease-1>", self._release, add="+")

    def _build_dock(self) -> None:
        self.dock_frame = tk.Frame(self.strip_border, bg=t.SURFACE, cursor="hand2")
        self.dock_canvas = tk.Canvas(
            self.dock_frame, bg=t.SURFACE, bd=0, highlightthickness=0,
            cursor="hand2",
        )
        self.dock_canvas.pack(fill="both", expand=True)
        self.dock_canvas.bind("<Configure>", lambda _e: self._draw_dock())
        for widget in (self.dock_frame, self.dock_canvas):
            widget.bind("<ButtonPress-1>", self._press, add="+")
            widget.bind("<B1-Motion>", self._motion, add="+")
            widget.bind("<ButtonRelease-1>", self._release, add="+")

    def _build_bindings(self) -> None:
        # Bound on the toplevel: child Enter/Leave events bubble here, and the
        # delayed pointer check filters out transitions between children.
        self._enter_id = self.root.bind("<Enter>", self._enter, add="+")
        self._leave_id = self.root.bind("<Leave>", self._leave, add="+")
        self._hide_id = self.root.bind("<Unmap>", self._on_hide, add="+")
        self.strip.bind("<Enter>", self._enter)
        self.strip.bind("<Leave>", self._leave)
        self.strip.bind("<Escape>", lambda _e: self.app.hide())
        self.strip.bind("<Control-p>", lambda _e: self.app.open_panel())

    def _hide_tip(self) -> str:
        if not self.app.hotkey_status().get("toggle"):
            return "隐藏窗口  Esc\n点击托盘图标唤回"
        keys = PRESETS.get(self.app.cfg.get("hotkey_preset") or "off", {})
        return "隐藏窗口  " + keys.get("toggle", "Esc")

    def _on_hide(self, event=None) -> None:
        if event is not None and event.widget is not self.root:
            return
        if event is not None and self._visible_window is self.strip:
            return  # Intentional handoff to the small window.
        self._cancel_paint()
        self._hovering = False
        self._close_popups()
        self._cancel_leave()
        self._stop_drag_job()
        self._drag = None
        self._cancel_animation("ink")
        self._cancel_animation("answer")
        self._cancel_animation("border")
        self._cancel_animation("window", finish=False)

    def _close_popups(self) -> None:
        self.close_review_popup()
        t.Tooltip.dismiss()
        if self._gloss_popup:
            self._gloss_popup._cancel()
        if getattr(self.app, "_size_popup", None):
            self.app._size_popup._cancel()

    def destroy(self) -> None:
        """Tear down for a theme rebuild; the app builds a fresh CardView."""
        self._on_hide()
        self.strip.destroy()
        for sequence, funcid in (("<Enter>", self._enter_id),
                                 ("<Leave>", self._leave_id),
                                 ("<Unmap>", self._hide_id)):
            try:
                self.root.unbind(sequence, funcid)
            except tk.TclError:
                pass
        self.container.destroy()

    # ------------------------------------------------------------ window drag
    def _bind_drag(self, widget: tk.Misc) -> None:
        widget.bind("<ButtonPress-1>", self._press, add="+")
        widget.bind("<B1-Motion>", self._motion, add="+")
        widget.bind("<ButtonRelease-1>", self._release, add="+")

    def _press(self, e) -> None:
        self._cancel_animation("window")
        self._stop_drag_job()
        self._drag_window = self._visible_window or self.root
        self._drag = (
            e.x_root - self._drag_window.winfo_x(),
            e.y_root - self._drag_window.winfo_y(),
            e.x_root,
            e.y_root,
        )
        self._drag_moved = False
        try:
            self._drag_window.focus_force()
        except tk.TclError:
            pass
        self._drag_poll()

    def _move_to(self, px: int, py: int) -> None:
        if not self._drag:
            return
        self._drag_window.geometry(f"+{px - self._drag[0]}+{py - self._drag[1]}")

    def _motion(self, e) -> None:
        if not self._drag:
            return
        self._move_to(e.x_root, e.y_root)
        if abs(e.x_root - self._drag[2]) + abs(e.y_root - self._drag[3]) > 3:
            self._drag_moved = True

    def _drag_poll(self) -> None:
        """Follow the physical cursor even after it leaves this window."""
        self._drag_job = None
        if not self._drag:
            return
        try:
            px, py = self.root.winfo_pointerxy()
        except tk.TclError:
            return
        self._move_to(px, py)
        if abs(px - self._drag[2]) + abs(py - self._drag[3]) > 3:
            self._drag_moved = True
        if not winutil.left_button_down():
            self._finish_drag()
            return
        self._drag_job = self.root.after(15, self._drag_poll)

    def _stop_drag_job(self) -> None:
        if self._drag_job:
            try:
                self.root.after_cancel(self._drag_job)
            except Exception:
                pass
            self._drag_job = None

    def _release(self, _e=None) -> None:
        if self._drag:
            self._finish_drag()

    def _finish_drag(self) -> None:
        self._stop_drag_job()
        self._drag = None
        if self._drag_moved:
            self.app.finish_drag()
        elif self.app.dock_collapsed:
            self.app.expand_dock(force=True)
        else:
            self.app.peek()

    # ------------------------------------------------------------ hover
    def _enter(self, _e=None) -> None:
        if self._pending_frame or self._drag:
            return
        if _e and _e.widget.winfo_toplevel() is not self._visible_window:
            return
        self._cancel_leave()
        self._hovering = True
        self.app.on_card_enter()

    def _leave(self, _e=None) -> None:
        if self._pending_frame or (_e and _e.widget.winfo_toplevel() is not self._visible_window):
            return
        self._cancel_leave()
        self._leave_job = self.root.after(70, self._check_pointer)

    def _cancel_leave(self) -> None:
        if self._leave_job:
            self.root.after_cancel(self._leave_job)
            self._leave_job = None

    def _check_pointer(self) -> None:
        self._leave_job = None
        if not self.visible():
            return
        inside = self._pointer_in_root() or self._pointer_in_popup()
        self._hovering = inside
        if not inside:
            # The app ignores leave while it commits a grade. Check again
            # once feedback ends so the next card doesn't stay exposed.
            if self.app.busy and not self.app._review_confirm:
                self._leave_job = self.root.after(100, self._check_pointer)
            elif not getattr(self.app, "_size_popup", None):
                self.app.pointer_left()

    def _pointer_in_root(self) -> bool:
        try:
            px, py = self.root.winfo_pointerxy()
            target = self._visible_window or self.root
            x, y = target.winfo_rootx(), target.winfo_rooty()
            return (
                x <= px < x + target.winfo_width()
                and y <= py < y + target.winfo_height()
            )
        except tk.TclError:
            return False

    def _pointer_in_widget(self, widget: tk.Misc) -> bool:
        try:
            if not widget.winfo_ismapped():
                return False
            px, py = self.root.winfo_pointerxy()
            x, y = widget.winfo_rootx(), widget.winfo_rooty()
            return (x <= px < x + widget.winfo_width()
                    and y <= py < y + widget.winfo_height())
        except tk.TclError:
            return False

    def _pointer_in_popup(self) -> bool:
        if self._review_popup is None:
            return False
        return self._pointer_in_widget(self._review_popup)

    def _stat_enter(self, _e=None) -> None:
        if getattr(self.app, "_review_confirm", False):
            return
        self._cancel_popup_hide()
        if self._review_popup is None:
            self._popup_job = self.root.after(200, self._open_review_popup)
        else:
            self._review_popup.refresh()

    def _open_review_popup(self) -> None:
        self._popup_job = None
        if self.stat.winfo_viewable() and self._pointer_in_widget(self.stat):
            self._review_popup = ReviewPopup(self)

    def _stat_leave(self, _e=None) -> None:
        self._schedule_popup_hide()

    def _schedule_popup_hide(self, delay: int = 220) -> None:
        self._cancel_popup_hide()
        self._popup_job = self.root.after(delay, self._check_popup_hide)

    def _cancel_popup_hide(self) -> None:
        if self._popup_job:
            try:
                self.root.after_cancel(self._popup_job)
            except Exception:
                pass
            self._popup_job = None

    def _check_popup_hide(self) -> None:
        self._popup_job = None
        if self._review_popup is None:
            return
        if self._pointer_in_widget(self.stat) or self._pointer_in_popup():
            return
        self.close_review_popup()
        if not self._pointer_in_root():
            self._hovering = False
            self.app.pointer_left()

    def close_review_popup(self) -> None:
        self._cancel_popup_hide()
        popup, self._review_popup = self._review_popup, None
        if popup is not None:
            try:
                popup.destroy()
            except tk.TclError:
                pass

    # ------------------------------------------------------------ render
    def set_progress(self, text: str, kind: str = "due") -> None:
        """Chip shows how far the round got; colour tells new from review."""
        self._kind = kind
        self.chip.set_text(text or "本轮")
        self.chip.set_colors(t.SURFACE_2,
                             t.GOLD if kind in ("new", "recheck") else t.ACCENT)

    def set_review_mode(self, active: bool) -> None:
        if active:
            self.chip.place_forget()
            self.exit_btn.place(x=self.px(14), y=self.px(8), height=self.px(20))
        else:
            self.exit_btn.place_forget()
            self.chip.place(x=self.px(14), y=self.px(8), height=self.px(20))

    def _clear_word_tips(self) -> None:
        for tip in (self._word_tip, self._phonetic_tip, self._gloss_tip,
                    self._definition_tip, self._example_tip):
            tip.hide()

    def _paint_word(self, word: Word) -> None:
        self._cancel_animation("window")
        self._clear_word_tips()
        self._empty_tip = ""
        if self._gloss_popup:
            self._gloss_popup._cancel()
        width = self.w - self.px(34)
        for size in (22, 20, 18, 16, 14, 12):
            self._title_font.configure(size=self._font_px(size))
            if self._title_font.measure(word.term) <= width:
                break
        self.word.configure(text=self._fit(word.term, width, self._title_font),
                            font=self._title_font)
        self.meaning.place_configure(y=self.px(90))
        self.set_pronunciation(word)
        self.example.configure(text="")
        self._fade_in()

    def render(self, word: Word, revealed: bool, kind: str = "due") -> None:
        self.set_review_mode(False)
        self.hide_review_confirm()
        self.reset_actions()
        self.fuzzy_btn.set_text("不确定" if kind == "new" else "模糊")
        self._paint_word(word)
        self.set_revealed(revealed)
        self.set_busy(False)
        self.set_hint(
            "" if revealed else "空格 看释义 · 点击卡片",
            t.FAINT,
        )
        self._reset_border()

    def render_review(self, word: Word, revealed: bool,
                      scope_label: str = "", confirm: bool = False) -> None:
        self.set_review_mode(True)
        self.reset_actions()
        self.pass_btn.set_text("认识")
        self.fuzzy_btn.set_text("模糊")
        self.fail_btn.set_text("忘了")
        self.pass_btn.set_command(lambda: self.app.review_rate("know"))
        self.fuzzy_btn.set_command(lambda: self.app.review_rate("fuzzy"))
        self.fail_btn.set_command(lambda: self.app.review_rate("forgot"))
        self._paint_word(word)
        self.set_revealed(revealed)
        self.set_busy(False)
        if revealed:
            hint = "主动复习 · 不影响进度"
        elif scope_label:
            hint = f"{scope_label} · 点击卡片看释义"
        else:
            hint = "点击卡片看释义"
        self.set_hint(hint, t.FAINT)
        self._reset_border()
        if confirm:
            self.show_review_confirm(word.term)
        else:
            self.hide_review_confirm()

    def show_review_confirm(self, term: str) -> None:
        self.confirm_note.configure(
            text=f"将「{term}」移回未背，之后会按正常流程重新学习。"
        )
        self.confirm_frame.place(
            x=0, y=self.px(30), width=self.w, height=self.h - self.px(30)
        )
        self.confirm_frame.lift()

    def hide_review_confirm(self) -> None:
        self.confirm_frame.place_forget()

    def set_pronunciation(self, word: Word) -> None:
        """Reserve space for both readings, even on the smallest card."""
        self._phonetic_tip.hide()
        self._gloss_tip.hide()
        ipa = word.phonetic.strip()
        if ipa and not ipa.startswith(("/", "[")):
            ipa = f"/{ipa.strip('/')}/"
        self._full_phonetic = ipa
        custom = (word.homophone or "").strip()
        hint = (custom or gloss(ipa)) if self.app.show_gloss else ""
        self._full_gloss = hint
        x, y = self.px(17), self.px(70)
        available = self.w - 2 * x - 2
        if ipa:
            gap = self.px(10) if hint else 0
            reserve = min(available * 2 // 5, self._mono_link.measure(hint))
            shown = self._fit(ipa, available - gap - reserve, self._mono)
            self.phonetic.configure(text=shown)
            self.phonetic.place(x=x, y=y, anchor="nw")
            x += self._mono.measure(shown) + gap
        else:
            self.phonetic.configure(text="")
            self.phonetic.place_forget()
        if not hint:
            self.gloss.place_forget()
            return
        self.gloss.configure(text=self._fit(hint, self.w - x - self.px(17) - 2,
                                            self._mono_link))
        self.gloss.place(x=x, y=y, anchor="nw")

    def _reading_tip(self) -> str:
        word = self.app.current
        if not word or not self._full_gloss:
            return ""
        note = "自定义谐音 · 清空后保存可恢复自动提示" if word.homophone else "近似读音 · 点击修改"
        clipped = self._full_if_clipped(self.gloss, self._full_gloss)
        return f"{clipped}\n{note}" if clipped else note

    def _edit_gloss(self, _event=None) -> str:
        self._cancel_animation("window")
        if self._gloss_popup is None and self.app.current:
            self._gloss_popup = GlossPopup(self, self._full_gloss)
        return "break"

    def _finish_gloss(self, text: str | None) -> None:
        self._gloss_popup = None
        if text is not None:
            self.app.set_gloss_text(text)

    @property
    def editing_gloss(self) -> bool:
        return self._gloss_popup is not None

    def set_revealed(self, revealed: bool) -> None:
        self._cancel_animation("window")
        self._definition_tip.hide()
        self._example_tip.hide()
        self._cancel_animation("answer")
        if not revealed:
            self.meaning.configure(text="·  ·  ·", fg=t.FAINT, wraplength=0, font=self._ui)
            self.example.configure(text="")
            self._hide_rating()
            return
        word: Word | None = self.app.current
        if not word:
            return
        # One line only: long meanings get an ellipsis, the full text is on hover.
        self.meaning.configure(
            text=self._fit(word.meaning, self.w - self.px(34)),
            fg=t.SOFT, wraplength=0, font=self._ui,
        )
        self.example.configure(
            text=self._fit(word.example, self.w - self.px(34), self._example_font)
        )
        self._show_rating()
        self._animate("answer", 130, self._fade_answer)

    def _fit(self, text: str, width: int, font=None) -> str:
        """Trim to a single line that fits ``width`` pixels, with an ellipsis."""
        font = font or self._ui
        text = " ".join((text or "").split())
        if not text or font.measure(text) <= width:
            return text
        lo, hi = 0, len(text)
        while lo + 1 < hi:
            mid = (lo + hi) // 2
            if font.measure(text[:mid] + "…") <= width:
                lo = mid
            else:
                hi = mid
        return text[:lo].rstrip() + "…" if font.measure("…") <= width else ""

    @staticmethod
    def _full_if_clipped(widget, text: str) -> str:
        full = " ".join((text or "").split())
        return "" if full == widget.cget("text") else full

    def _example_text(self) -> str:
        word = self.app.current
        if not word or not self.app.revealed:
            return ""
        return self._full_if_clipped(self.example, word.example)

    def _meaning_tip(self) -> str:
        """Tooltip text: the full meaning, but never while it is masked."""
        word: Word | None = self.app.current
        if not word:
            return self._empty_tip
        if not self.app.revealed:
            return ""
        return self._full_if_clipped(self.meaning, word.meaning)

    def set_empty(self, title: str, subtitle: str) -> None:
        self._cancel_animation("window")
        self._clear_word_tips()
        if self._gloss_popup:
            self._gloss_popup._cancel()
        self._cancel_animation("answer")
        self._reset_border()
        self.set_review_mode(False)
        self.hide_review_confirm()
        self.gloss.place_forget()
        self.word.configure(text=title, font=self.f_ui(15, "bold"))
        self.phonetic.configure(text="")
        self.phonetic.place_forget()
        self.meaning.place_configure(y=self.px(65))
        width = self.w - self.px(34)
        room = self.h - self.px(103)
        lines = subtitle.splitlines()
        if len(lines) > 3:
            lines[:2] = ["  ·  ".join(lines[:2])]
        self._empty_tip = ""
        for font in (self._ui, self._note_font):
            self.meaning.configure(text="\n".join(lines), fg=t.DIM, font=font,
                                   wraplength=width)
            if self.meaning.winfo_reqheight() <= room:
                break
        else:
            count = max(1, room // self._note_font.metrics("linespace"))
            lines[count - 1:] = ["  ·  ".join(lines[count - 1:])]
            self._empty_tip = subtitle
            self.meaning.configure(text="\n".join(
                self._fit(line, width, self._note_font) for line in lines),
                wraplength=0)
        self.example.configure(text="")
        self._fade_in()
        self.set_hint("", t.FAINT)
        self.set_busy(False)

    def set_stat(self, text: str) -> None:
        self.stat.configure(text=text)

    def set_hint(self, text: str, color: str | None = None,
                 clickable: bool = False) -> None:
        self.hint.configure(text=text, fg=color or t.FAINT, wraplength=self._hint_width,
                            cursor="hand2" if clickable else "arrow")

    def _on_hint_click(self, _event=None) -> str:
        self.app.card_hint_clicked()
        return "break"

    def set_busy(self, busy: bool) -> None:
        for btn in (self.pass_btn, self.fuzzy_btn, self.fail_btn):
            btn.set_enabled(not busy)

    def set_actions(self, fail_text: str, fail_cb, pass_text: str, pass_cb,
                    third: tuple[str, object] | None = None) -> None:
        self.fail_btn.set_text(fail_text)
        self.pass_btn.set_text(pass_text)
        self.fail_btn.set_command(fail_cb)
        self.pass_btn.set_command(pass_cb)
        self.fail_btn.set_enabled(True)
        self.pass_btn.set_enabled(True)
        self.fuzzy_btn.place_forget()
        buttons = [self.pass_btn, self.fail_btn]
        if third:
            text, cb = third
            self.more_btn.set_text(text)
            self.more_btn.set_command(cb)
            self.more_btn.set_enabled(True)
            buttons.append(self.more_btn)
        else:
            self.more_btn.place_forget()
        self._place_actions(buttons)

    def _place_actions(self, buttons) -> None:
        x = self.w - self.px(15)
        for btn in buttons:
            width = max(self.px(84), btn.winfo_reqwidth())
            x -= width
            btn.place(x=x, y=self.h - self.px(36), width=width, height=self.px(27))
            x -= self.px(9)
        self._hint_width = max(self.px(32), x - self.px(16))

    def reset_actions(self) -> None:
        """Restore the three rating buttons after the prompt state used them."""
        self.more_btn.place_forget()
        self.fail_btn.set_text("不认识")
        self.fuzzy_btn.set_text("模糊")
        self.pass_btn.set_text("认识")
        self.fail_btn.set_command(lambda: self.app.grade("unknown"))
        self.fuzzy_btn.set_command(lambda: self.app.grade("fuzzy"))
        self.pass_btn.set_command(lambda: self.app.grade("know"))

    def _show_rating(self) -> None:
        self.more_btn.place_forget()
        self._place_actions((self.fail_btn, self.fuzzy_btn, self.pass_btn))

    def _hide_rating(self) -> None:
        self._hint_width = self.w - self.px(34)
        for btn in (self.fail_btn, self.fuzzy_btn, self.pass_btn):
            btn.place_forget()

    # ------------------------------------------------------ presentation
    @property
    def window(self):
        return self._visible_window or self.root

    def visible(self) -> bool:
        return bool(self.window.winfo_viewable())

    def set_opacity(self, alpha: float) -> None:
        self._opacity = alpha
        if not self._pending_frame and "window" not in self._effects:
            self.window.attributes("-alpha", alpha)

    def set_topmost(self, enabled: bool) -> None:
        for window in (self.root, self.strip):
            window.attributes("-topmost", enabled)

    def withdraw(self) -> None:
        """Hide both surfaces immediately, including during a handoff."""
        self._visible_window = None
        self._cancel_animation("window", finish=False)
        self.root.withdraw()
        self.strip.withdraw()
        self._on_hide()

    def arrange(self, full, compact=None, *, show=False) -> None:
        """Size the two independent surfaces. Never animate the window mask."""
        x, y, w, h = full
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        if compact:
            sx, sy, sw, sh = compact
            self.strip.geometry(f"{sw}x{sh}+{sx}+{sy}")
        target = self.strip if compact else self.root
        frame = self.main
        if compact:
            frame = self.dock_frame if self._dock_collapsed else self.brief
        old = self._visible_window
        if not show and old is None:
            return
        if old is target and (self._pending_frame is frame or
                              (self._pending_frame is None and frame.winfo_viewable())):
            return

        # A fast reversal starts at the current visual bounds, not at the
        # already mapped (and possibly much larger) Tk input window.
        origin = None
        if self._motion_enabled and old is not None and old is not target:
            if self._layer:
                origin = self._layer.rect
            elif old.winfo_viewable():
                origin = self._bounds(old)
        self._cancel_paint()
        self._cancel_animation("window", finish=False)
        self._cancel_leave()
        self._visible_window = target
        if target is self.strip:
            # Remove sensitive content immediately on pointer leave.
            self.root.withdraw()
            self._on_hide()
        self._zoom_from = origin
        self._pending_frame = frame
        target.attributes("-alpha", 0.0)
        target.deiconify()
        target.lift()
        # An already mapped child won't get another <Map> event.
        if self._pending_frame and self._pending_frame.winfo_viewable():
            self._frame_mapped()

    def _cancel_paint(self) -> None:
        self._zoom_from = None
        if self._paint_job is not None:
            self.root.after_cancel(self._paint_job)
            self._paint_job = None
        self._pending_frame = None

    def _frame_mapped(self, event=None) -> None:
        # On Windows deiconify() may return before child windows are mapped.
        # Wait for the content, then let Tk finish its layout and idle paints.
        if self._pending_frame is None or self._paint_job is not None:
            return
        if event is None or event.widget is self._pending_frame:
            self._paint_job = self.root.after_idle(self._present)

    def _present(self) -> None:
        self._paint_job = None
        if self._pending_frame is None or not self._pending_frame.winfo_viewable():
            return
        target = self._visible_window
        target.update_idletasks()
        winutil.paint_now(target.winfo_id())
        target.update_idletasks()
        self._pending_frame = None
        start, self._zoom_from = self._zoom_from, None
        if start and start == self._bounds(target):
            # Reversing before the first animation tick already landed here.
            if target is self.root:
                self.strip.withdraw()
            target.attributes("-alpha", self._opacity)
        elif start and self._start_zoom(target, start):
            if target is self.root:
                self.strip.withdraw()
        elif target is self.root and self.strip.winfo_viewable() and self._motion_enabled:
            initial = float(self.strip.attributes("-alpha"))

            def blend(p):
                self.root.attributes("-alpha", self._opacity * p)
                if p >= 1:
                    self.strip.withdraw()
                else:
                    self.strip.attributes("-alpha", initial * (1 - p) ** 2)

            self._animate("window", 155, blend)
        else:
            if target is self.root:
                self.strip.withdraw()
            # Only the new surface fades in. Hidden definitions never linger.
            self._animate("window", 90, lambda p: target.attributes(
                "-alpha", self._opacity * (0.5 + 0.5 * p)))
        if self._hovering:
            self._leave()  # Also detect a quick pass over the strip during mapping.

    @staticmethod
    def _bounds(window):
        return (window.winfo_rootx(), window.winfo_rooty(),
                window.winfo_width(), window.winfo_height())

    def _drop_layer(self):
        if self._layer:
            self._layer.close()
            self._layer = None

    def _start_zoom(self, target, start) -> bool:
        end = self._bounds(target)
        expanding = target is self.root
        outer, inner = (end, start) if expanding else (start, end)
        x, y, w, h = outer
        u, v, a, b = inner
        # Never fly across monitors on a drag, a settings change or restore.
        if not (w >= a >= 4 and h >= b >= 4 and x <= u + a and y <= v + b
                and u <= x + w and v <= y + h):
            return False
        try:
            self._layer = CardLayer(target.winfo_id(), start, end, expanding,
                                    self.px(12), t.SURFACE, t.BORDER)
            self._layer.draw(0, self._opacity)
        except OSError:
            self._drop_layer()
            return False
        # A nonzero input alpha keeps clicks and hover tracking on the real
        # card while the visual layer above it passes mouse events through.
        target.attributes("-alpha", min(self._opacity, 1 / 255))

        def zoom(p):
            if p < 1:
                try:
                    self._layer.draw(p, self._opacity)
                    return
                except OSError:
                    self._effects.pop("window", None)
            target.attributes("-alpha", self._opacity)
            self._drop_layer()

        self._animate("window", 235 if expanding else 175, zoom, curve=spring)
        return True

    def _shape_card(self, event) -> None:
        """One static outer mask per size, never one mask per frame."""
        window = event.widget.winfo_toplevel()
        hwnd = winutil.parent_hwnd(window.winfo_id())
        size = (hwnd, event.width, event.height)
        if not hwnd or self._shapes.get(window) == size:
            return
        self._shapes[window] = size
        winutil.hide_from_taskbar(window.winfo_id())
        winutil.round_region(hwnd, event.width, event.height, self.px(12))

    # ------------------------------------------------------------ feedback
    def _cancel_animation(self, name: str, *, finish: bool = True) -> None:
        effect = self._effects.pop(name, None)
        if not self._effects and self._frame_job is not None:
            self.root.after_cancel(self._frame_job)
            self._frame_job = None
        if effect and finish:
            effect[2](1.0)
        if name == "window" and effect:
            self._drop_layer()

    def _animate(self, name: str, duration_ms: int, draw, *, curve=None) -> None:
        self._cancel_animation(name, finish=False)
        surface = self.window if name == "window" else self.main
        if not self._motion_enabled or not surface.winfo_viewable():
            draw(1.0)
            return
        self._effects[name] = time.perf_counter(), duration_ms / 1000, draw, curve
        draw(0.0)
        if self._frame_job is None:
            self._frame_job = self.root.after(8, self._frame)

    def _frame(self) -> None:
        """One monotonic clock for all effects; a late frame skips ahead."""
        self._frame_job = None
        now = time.perf_counter()
        for name, (start, duration, draw, curve) in list(self._effects.items()):
            p = min(1.0, (now - start) / duration)
            if p >= 1:
                self._effects.pop(name, None)
            draw(curve(p) if curve else p * p * (3 - 2 * p))
        if self._effects and self._frame_job is None:
            # Budget the drawing time too, especially at 150% and 200% DPI.
            elapsed = round(1000 * (time.perf_counter() - now))
            self._frame_job = self.root.after(max(1, 8 - elapsed), self._frame)

    def _fade_in(self) -> None:
        # Keep the glyph baseline fixed. Integer-pixel movement was visible
        # as a succession of jumps at the default 80% scale.
        def paint(amount):
            self.word.configure(fg=t.mix(t.FAINT, t.FG, amount))
            secondary = t.mix(t.FAINT, t.DIM, amount)
            self.gloss.configure(fg=secondary)
            self.phonetic.configure(fg=secondary)

        self._animate("ink", 180, paint, curve=spring)

    def _fade_answer(self, amount: float) -> None:
        self.meaning.configure(fg=t.mix(t.FAINT, t.SOFT, amount))
        self.example.configure(fg=t.mix(t.SURFACE, t.DIM, amount))

    def _reset_border(self) -> None:
        self._cancel_animation("border")
        self.container.configure(bg=t.BORDER)

    def flash(self, rating: str, text: str) -> None:
        color = (t.OK if rating == "know"
                 else t.GOLD if rating == "fuzzy" else t.BAD)
        self.set_hint(text, color)
        self.set_busy(True)
        self._animate("border", 290, lambda p: self.container.configure(
            bg=t.mix(color, t.BORDER, p)))

    # ------------------------------------------------------------ brief
    def set_brief(self, on: bool) -> None:
        if not on or self._dock_collapsed:
            return
        self._clear_word_tips()
        self._close_popups()
        self.dock_frame.place_forget()
        self.brief.place(x=0, y=0, width=self.brief_w - 2, height=self.brief_h - 2)
        word = self.app.current
        if word:
            label = word.term
        else:
            empty = getattr(self.app, "_empty", None)
            label = (empty[0] if empty else "") or "QuietWords"
        self.brief_word.configure(text=self._fit(
            label, self.brief_w - self.px(42), self._brief_font))
        self.brief_dot.configure(
            fg=t.ACCENT if self._kind not in ("new", "recheck") else t.GOLD
        )

    # ------------------------------------------------------------ dock tab
    def set_dock_view(self, edge: str | None, collapsed: bool) -> None:
        self._dock_edge = edge
        self._dock_collapsed = bool(collapsed and edge)
        if self._dock_collapsed:
            self._clear_word_tips()
            self._close_popups()
            self.brief.place_forget()
            w, h = dock_tab_size(edge)
            self.dock_frame.place(x=0, y=0, width=w - 2, height=h - 2)
            self._draw_dock()

    def _draw_dock(self) -> None:
        c = self.dock_canvas
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 2 or h < 2:
            return
        edge = self._dock_edge
        accent = t.ACCENT if self._kind not in ("new", "recheck") else t.GOLD
        line = max(2, self.px(2))
        if edge == "right":
            c.create_rectangle(w - line, 0, w, h, fill=accent, outline="")
        elif edge == "left":
            c.create_rectangle(0, 0, line, h, fill=accent, outline="")
        elif edge == "top":
            c.create_rectangle(0, 0, w, line, fill=accent, outline="")
        else:
            c.create_rectangle(0, h - line, w, h, fill=accent, outline="")
        dot = self.px(1.6)
        gap = self.px(9)
        if edge in ("left", "right"):
            cx, cy = w / 2, h / 2
            for i in (-1, 0, 1):
                c.create_oval(cx - dot, cy + i * gap - dot,
                              cx + dot, cy + i * gap + dot,
                              fill=t.DIM, outline="")
        else:
            cx, cy = w / 2, h / 2
            for i in (-1, 0, 1):
                c.create_oval(cx + i * gap - dot, cy - dot,
                              cx + i * gap + dot, cy + dot,
                              fill=t.DIM, outline="")

    def is_hovering(self) -> bool:
        return self._hovering

    def reset_hover(self) -> None:
        self._hovering = False


class _CardPopup(tk.Toplevel):
    """Post in place, and cancel pending work even on a very fast hide."""

    def __init__(self, card: CardView):
        super().__init__(card.root)
        self.withdraw()
        self.card = card
        self.overrideredirect(True)
        self.configure(bg=t.BORDER)
        self.attributes("-alpha", card._opacity)
        self._timer = None

    def px(self, value: float) -> int:
        return self.card.px(value)

    def f_ui(self, size: int = 10, weight: str = "normal") -> tuple:
        return self.card.f_ui(size, weight)

    def _defer(self, delay: int, callback) -> None:
        if self._timer:
            self.after_cancel(self._timer)
        self._timer = self.after(delay, callback)

    def destroy(self) -> None:
        if self._timer:
            self.after_cancel(self._timer)
            self._timer = None
        super().destroy()

    def _post(self) -> None:
        self._timer = None
        self.update_idletasks()
        self.attributes("-topmost", True)
        self._place()
        self.deiconify()
        self.lift()
        self._place()
        self.update_idletasks()


class _EntryPopup(_CardPopup):
    def __init__(self, card, current, on_done, width, instructions, anchor=None):
        super().__init__(card)
        self.on_done = on_done
        self._anchor = anchor
        self._done = False
        body = tk.Frame(self, bg=t.SURFACE_2)
        body.pack(padx=1, pady=1)
        self.entry = t.entry(body, width=width, font=self.f_ui(9))
        self.entry.pack(side="left", padx=(self.px(8), self.px(6)), pady=self.px(6),
                        ipady=self.px(2))
        self.entry.insert(0, str(current))
        self.entry.select_range(0, "end")
        self.note = tk.Label(body, text=instructions, bg=t.SURFACE_2, fg=t.DIM,
                             font=self.f_ui(8))
        self.note.pack(side="left", padx=(0, self.px(10)))
        for widget in (self, self.entry):
            widget.bind("<Return>", self._ok)
            widget.bind("<Escape>", self._cancel)
        self.entry.bind("<FocusOut>", lambda _e: self._defer(150, self._blurred))
        self._defer(10, self._post)

    def _post(self) -> None:
        if not self.card.root.winfo_viewable():
            self._cancel()
            return
        try:
            super()._post()
            self.entry.focus_force()
        except tk.TclError:
            self._cancel()

    def _place(self) -> None:
        self.update_idletasks()
        root = self.card.root
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        rx, ry = root.winfo_rootx(), root.winfo_rooty()
        left, top, right, bottom = winutil.monitor_work_area(rx, ry)
        x = self._anchor.winfo_rootx() if self._anchor else rx + self.px(16)
        y = ry + root.winfo_height() + self.px(4)
        if y + h > bottom - self.px(8):
            y = ry - h - self.px(4)
        x = max(left, min(x, right - w - self.px(8)))
        self.geometry(f"+{x}+{max(top, y)}")

    def _ok(self, _event=None) -> str:
        self._close(self.entry.get().strip())
        return "break"

    def _cancel(self, _event=None) -> str:
        self._close(None)
        return "break"

    def _blurred(self) -> None:
        self._timer = None
        try:
            focused = self.focus_get()
        except (tk.TclError, KeyError):
            focused = None
        if focused not in (self, self.entry):
            self._cancel()

    def _close(self, text: str | None) -> None:
        if self._done:
            return
        self._done = True
        self.destroy()
        self.on_done(text)
        if self.card.root.winfo_viewable():
            self.card._leave()


class NumberPopup(_EntryPopup):
    """Tiny one-field editor for a custom round size."""

    instructions = "张 · Enter 开始 · Esc 取消"

    def __init__(self, card: CardView, current: int, on_done, warn=None):
        super().__init__(card, current, on_done, 5, self.instructions)
        self.warn = warn
        self.entry.bind("<KeyRelease>", self._digits)

    def _digits(self, _event=None) -> None:
        text = "".join(ch for ch in self.entry.get() if ch.isdecimal())[:3]
        if self.entry.get() != text:
            self.entry.delete(0, "end")
            self.entry.insert(0, text)
        message = self.warn(text) if self.warn else ""
        self.note.configure(text=message or self.instructions,
                            fg=t.GOLD if message else t.DIM)
        self._place()


class GlossPopup(_EntryPopup):
    """One-line editor for the reading hint, anchored under the card."""

    def __init__(self, card: CardView, current: str):
        super().__init__(card, current, card._finish_gloss, 16,
                         "Enter 保存 · 留空恢复自动", anchor=card.gloss)


class ReviewPopup(_CardPopup):
    """Hover mini-panel over the 已背 stat with two active-review entries."""

    def __init__(self, card: CardView):
        super().__init__(card)
        body = tk.Frame(self, bg=t.SURFACE_2)
        body.pack(padx=1, pady=1)
        self.today_label = tk.Label(
            body, text="", bg=t.SURFACE_2, fg=t.SOFT,
            font=self.f_ui(9), anchor="w",
        )
        self.today_label.grid(
            row=0, column=0, sticky="w",
            padx=(self.px(11), self.px(14)),
            pady=(self.px(8), self.px(3)),
        )
        self.today_btn = t.Btn(
            body, "复习", lambda: self._start("today"),
            bg=t.SURFACE_3, fg=t.ACCENT_FG,
            hover_bg=t.mix(t.SURFACE_3, t.ACCENT, 0.22),
            hover_fg=t.ACCENT_FG, font=self.f_ui(8, "bold"),
            padx=9, pady=3,
        )
        self.today_btn.grid(row=0, column=1, padx=(0, self.px(8)),
                            pady=(self.px(7), self.px(2)))
        self.all_label = tk.Label(
            body, text="", bg=t.SURFACE_2, fg=t.SOFT,
            font=self.f_ui(9), anchor="w",
        )
        self.all_label.grid(
            row=1, column=0, sticky="w",
            padx=(self.px(11), self.px(14)),
            pady=(self.px(3), self.px(8)),
        )
        self.all_btn = t.Btn(
            body, "复习", lambda: self._start("all"),
            bg=t.SURFACE_3, fg=t.ACCENT_FG,
            hover_bg=t.mix(t.SURFACE_3, t.ACCENT, 0.22),
            hover_fg=t.ACCENT_FG, font=self.f_ui(8, "bold"),
            padx=9, pady=3,
        )
        self.all_btn.grid(row=1, column=1, padx=(0, self.px(8)),
                          pady=(self.px(2), self.px(7)))
        self.bind("<Enter>", lambda _e: self.card._cancel_popup_hide())
        self.bind("<Leave>", lambda _e: self.card._schedule_popup_hide())
        self.refresh()
        self._defer(10, self._post)

    def refresh(self) -> None:
        today, learned = self.card.app.review_counts()
        self.today_label.configure(text=f"今日已背 {today}")
        self.all_label.configure(text=f"全部已背 {learned}")
        self.today_btn.set_enabled(today > 0)
        self.all_btn.set_enabled(learned > 0)
        if self.winfo_viewable():
            self._place()

    def _post(self) -> None:
        if self.card._review_popup is not self:
            return
        try:
            super()._post()
        except tk.TclError:
            if self.card._review_popup is self:
                self.card.close_review_popup()

    def _place(self) -> None:
        try:
            self.update_idletasks()
            stat = self.card.stat
            w = self.winfo_reqwidth()
            h = self.winfo_reqheight()
            sx, sy = stat.winfo_rootx(), stat.winfo_rooty()
            x = sx + stat.winfo_width() - w
            y = sy + stat.winfo_height() + self.px(4)
            left, top, right, bottom = winutil.monitor_work_area(sx, sy)
            x = max(left + self.px(6), min(x, right - w - self.px(6)))
            if y + h > bottom - self.px(6):
                y = sy - h - self.px(4)
            y = max(top + self.px(6), y)
            self.geometry(f"+{x}+{y}")
        except tk.TclError:
            pass

    def _start(self, scope: str) -> None:
        self.card.close_review_popup()
        self.card.app.start_review(scope)
