"""QuietWords - a discreet vocabulary card that lives in the corner of your screen.

Run with ``pythonw app.py`` (no console) or ``python app.py`` for logs.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import logging
import os
import random
import shutil
import sqlite3
import sys
import tempfile
import time
import tkinter as tk
from logging.handlers import RotatingFileHandler
from pathlib import Path

from qw import books, engine, theme, winutil
from qw.card import CardView, NumberPopup, dock_tab_size
from qw.config import Config, DEFAULTS
from qw.db import Database
from qw.hotkeys import PRESETS, HotkeyManager
from qw.tray import TrayIcon

APP_NAME = "QuietWords"
# How many database snapshots to keep in data/backups.
BACKUP_KEEP = 10
# Window placement survives a factory reset; everything else goes back to defaults.
WINDOW_KEYS = ("x", "y", "dock", "dock_x", "dock_y", "panel_geometry")

# Above this many new words a day the review debt grows faster than it clears.
NEW_SOFT_LIMIT = engine.NEW_SOFT_LIMIT
_OVER_WARNINGS = (
    "今天已经 {n} 个新词了，明天的复习会堆成山哦",
    "背太多啦，{n} 个够记了，先把复习消化掉吧",
    "今天 {n} 个新词，遗忘曲线可不会跟你讲情面",
)
_PROJECT_WARNINGS = (
    "这一轮下去今天就是 {n} 个新词，明天会很累哦",
    "再多就是给明天的自己挖坑（今天会到 {n} 个）",
    "记忆不是越多越好，今天到 {n} 个就到头了",
)


def setup_logging(path: Path) -> logging.Logger:
    logger = logging.getLogger("quietwords")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = RotatingFileHandler(
            str(path), maxBytes=256_000, backupCount=2, encoding="utf-8"
        )
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(message)s")
        )
        logger.addHandler(handler)
    return logger


class QuietWords:
    def __init__(self, base_dir: Path, data_dir: Path,
                 show_flag: Path | None = None):
        self.base_dir = Path(base_dir)
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.log = setup_logging(self.data_dir / "app.log")
        self.cfg = Config(self.data_dir / "config.json")
        self.db = Database(self.data_dir / "words.db")
        self._initialize_books()
        self._deadline_check = 0.0
        self._due_snapshot = None
        self._advance_job = None
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(APP_NAME)
        theme.apply(self.cfg.get("theme") or "dark")
        theme.init_scale(self.root)
        theme.install_ttk(self.root)

        self.brief = bool(self.cfg.get("brief"))
        self.card_scale = theme.clamp_card_scale(self.cfg.get("card_scale", 0.8))
        self.show_gloss = bool(self.cfg.get("homophone", True))
        self.dock = self.cfg.get("dock")
        if self.dock not in ("left", "right", "top", "bottom"):
            self.dock = None
        self.dock_x = self.cfg.get("dock_x")
        self.dock_y = self.cfg.get("dock_y")
        self.dock_collapsed = bool(self.dock)
        self._dock_cooldown_until = 0.0
        self._resting_pointer: tuple[int, int] | None = None
        self.brief_collapsed = bool(self.brief) and not self.dock
        self.round: engine.Round | None = None
        self.round_kind = "new"
        self._round_summary: str | None = None
        self._round_early = False
        self._round_day = ""
        self._counted_new: set[int] = set()
        self._review_scope: str | None = None
        self._review_saved = None
        self._review_confirm = False
        self._size_popup = None
        self._prompt_size = 0
        self.current = None
        self._empty = None
        self.revealed = False
        self.busy = False
        self.panel = None
        self._last_activity = time.time()
        self._show_flag = (
            Path(show_flag) if show_flag is not None
            else self.data_dir / "show.request"
        )
        self._flag_mtime = self._flag_stamp()
        self._hotkeys: HotkeyManager | None = None
        self._tray: TrayIcon | None = None
        self._hotkey_status: dict[str, bool] = {}
        self._hotkey_poll_job = None
        self._hotkey_warn_job = None
        self._alpha_job = None
        self._open_panel_on_boot = False
        self._boot_tab: str | None = None
        self._quitting = False
        self._closed = False
        self._card_parked = False

        self.card = CardView(self)
        self._configure_window()
        self._bind_keys()
        self.root.report_callback_exception = self._on_error

    # ------------------------------------------------------------ startup
    def _initialize_books(self) -> None:
        try:
            books.initialize(self.db, self.base_dir / "data")
        except Exception:
            self.log.exception("Cannot load bundled vocabulary, keeping existing library")

    def select_book(self, book: str) -> None:
        if book not in books.TITLES or book == self.db.book:
            return
        if book in books.BOOKS:
            books.install(self.db, self.base_dir / "data", book)
        self.db.select_book(book)
        self.discard_round()

    def _configure_window(self) -> None:
        self.root.overrideredirect(True)
        try:
            self.card.set_topmost(bool(self.cfg.get("topmost")))
            self.card.set_opacity(float(self.cfg.get("alpha", 0.9)))
        except tk.TclError:
            pass
        if self.dock:
            self._normalize_dock()
            self._apply_dock(expanded=False)
        else:
            self._x, self._y = self._default_position()
            self._place(self._x, self._y)

    def _default_position(self) -> tuple[int, int]:
        left, top, right, _bottom = winutil.work_area()
        x = self.cfg.get("x")
        y = self.cfg.get("y")
        if x is None or y is None:
            return right - self.card.w - theme.px(28), top + theme.px(34)
        return int(x), int(y)

    def _brief_displayed(self) -> bool:
        return bool(self.brief and self.brief_collapsed and not self.dock)

    def _brief_strip_rect(self) -> tuple[int, int, int, int]:
        """Resting strip centered on the expanded card rect."""
        w, h = self.card.brief_w, self.card.brief_h
        x, y = int(self._x), int(self._y)
        cw = self.card.w
        left, top, right, bottom = winutil.monitor_work_area(
            x + cw // 2, y + self.card.h // 2
        )
        sx = x + (cw - w) // 2
        sy = y + (self.card.h - h) // 2
        sx = max(left + 6, min(sx, right - w - 6))
        sy = max(top + 6, min(sy, bottom - h - 6))
        return sx, sy, w, h

    def _place(self, x: int, y: int, *, show: bool = False) -> None:
        w, h = self.card.w, self.card.h
        left, top, right, bottom = winutil.monitor_work_area(
            int(x + w / 2), int(y + h / 2)
        )
        x = max(left + 6, min(int(x), right - w - 6))
        y = max(top + 6, min(int(y), bottom - h - 6))
        self._x, self._y = x, y
        compact = self._brief_strip_rect() if self._brief_displayed() else None
        self.card.set_brief(bool(compact))
        self.card.arrange((x, y, w, h), compact, show=show)

    # ------------------------------------------------------------ edge dock
    def _normalize_dock(self) -> None:
        if not isinstance(self.dock_x, (int, float)) or not isinstance(self.dock_y, (int, float)):
            left, top, right, bottom = winutil.work_area()
            self.dock_x = right - theme.px(140)
            self.dock_y = (top + bottom) // 2
        tx, ty, _tw, _th = self._tab_rect()
        self.dock_x, self.dock_y = tx, ty

    def _tab_rect(self) -> tuple[int, int, int, int]:
        edge = self.dock
        tw, th = dock_tab_size(edge)
        x, y = int(self.dock_x or 0), int(self.dock_y or 0)
        left, top, right, bottom = winutil.monitor_work_area(
            x + tw // 2, y + th // 2
        )
        if edge == "left":
            x = left
        elif edge == "right":
            x = right - tw
        elif edge == "top":
            y = top
        else:
            y = bottom - th
        x = max(left, min(x, right - tw))
        y = max(top, min(y, bottom - th))
        return x, y, tw, th

    def _expanded_rect(self) -> tuple[int, int, int, int]:
        tw, th = dock_tab_size(self.dock)
        tx, ty, _tw, _th = self._tab_rect()
        left, top, right, bottom = winutil.monitor_work_area(
            tx + tw // 2, ty + th // 2
        )
        w, h = self.card.w, self.card.h
        if self.dock in ("left", "right"):
            x = left if self.dock == "left" else right - w
            y = max(top, min(ty + th // 2 - h // 2, bottom - h))
        else:
            y = top if self.dock == "top" else bottom - h
            x = max(left, min(tx + tw // 2 - w // 2, right - w))
        return x, y, w, h

    def _apply_dock(self, expanded: bool, *, show: bool = False) -> None:
        if not self.dock:
            return
        full = self._expanded_rect()
        tab = self._tab_rect()
        self.dock_x, self.dock_y = tab[:2]
        self._x, self._y = (full if expanded else tab)[:2]
        self.brief_collapsed = False
        self.dock_collapsed = not expanded
        self.card.set_dock_view(self.dock, not expanded)
        self.card.arrange(full, None if expanded else tab, show=show)

    def _persist_dock(self) -> None:
        if not self.dock:
            return
        tx, ty, _tw, _th = self._tab_rect()
        self.dock_x, self.dock_y = tx, ty
        self.cfg.update(dock=self.dock, dock_x=tx, dock_y=ty)

    def on_card_enter(self) -> None:
        self.note_activity()
        # Mapping a strip underneath a stationary cursor also emits <Enter>.
        # Only a real hover should undo the return to the resting state.
        if self._resting_pointer is not None:
            if (self.root.winfo_pointerxy() == self._resting_pointer
                    and self._pointer_inside_card()):
                return
            self._resting_pointer = None
        # A pending "forgot" confirmation blocks grading, but the user
        # must still be able to reopen it after visiting the panel.
        if self.busy and not self._review_confirm:
            return
        if self.dock and self.dock_collapsed:
            self.expand_dock()
        elif self.brief and not self.dock and self.brief_collapsed:
            self.expand_brief()

    def expand_dock(self, force: bool = False) -> None:
        if not self.dock or not self.dock_collapsed:
            return
        if not self.card.visible() and not force:
            return
        if not force and time.time() < self._dock_cooldown_until:
            return
        self._apply_dock(expanded=True, show=force)
        self._idle_hint()
        self.note_activity()

    def collapse_dock(self, force: bool = False) -> None:
        if not self.dock or self.dock_collapsed:
            return
        if self._panel_visible():
            return
        if not force and (self.card.is_hovering() or self._pointer_inside_card()):
            return
        # Keep the current card state (revealed or hidden) so expanding the
        # dock brings back exactly what the user was looking at.
        self._apply_dock(expanded=False)
        # Its position was saved when it was dragged. A hover must not write
        # config.json or block the next entry into the strip.
        self._dock_cooldown_until = 0.0
        self.note_activity()

    def expand_brief(self, force: bool = False) -> None:
        if not self.brief or self.dock or not self.brief_collapsed:
            return
        if not self.card.visible() and not force:
            return
        self.brief_collapsed = False
        self._place(self._x, self._y, show=force)
        self.note_activity()

    def collapse_brief(self, force: bool = False) -> None:
        if not self.brief or self.dock or self.brief_collapsed:
            return
        if not force and self._panel_visible():
            return
        if not force and (self.card.is_hovering() or self._pointer_inside_card()):
            return
        self.brief_collapsed = True
        self._place(self._x, self._y)
        self.note_activity()

    def _pointer_inside_card(self) -> bool:
        try:
            target = self.card.window
            px, py = self.root.winfo_pointerxy()
            x, y = target.winfo_rootx(), target.winfo_rooty()
            return (x <= px < x + target.winfo_width()
                    and y <= py < y + target.winfo_height())
        except tk.TclError:
            return False

    def finish_drag(self) -> None:
        target = self.card.window
        x, y = target.winfo_x(), target.winfo_y()
        w, h = target.winfo_width(), target.winfo_height()
        cx, cy = x + w / 2, y + h / 2
        work = winutil.monitor_work_area(int(cx), int(cy))
        edge = engine.pick_dock_edge(x, y, w, h, work, theme.px(28))
        if edge:
            self._dock_to(edge, cx, cy)
        else:
            self._undock_to(cx, cy)

    def _dock_to(self, edge: str, cx: float, cy: float) -> None:
        self.dock = edge
        tw, th = dock_tab_size(edge)
        left, top, right, bottom = winutil.monitor_work_area(int(cx), int(cy))
        if edge in ("left", "right"):
            self.dock_x = left if edge == "left" else right - tw
            self.dock_y = max(top, min(int(cy - th / 2), bottom - th))
        else:
            self.dock_y = top if edge == "top" else bottom - th
            self.dock_x = max(left, min(int(cx - tw / 2), right - tw))
        # Snap and tuck immediately; no one-second delay.
        self._apply_dock(expanded=False)
        self._persist_dock()
        # The pointer usually ends up on the freshly tucked tab, which would
        # fire <Enter> and expand it again straight away. Ignore that first
        # hover so the card really stays collapsed after the drop.
        self._dock_cooldown_until = time.time() + 0.4
        self.note_activity()

    def _undock_to(self, cx: float, cy: float) -> None:
        self.dock = None
        self.dock_collapsed = False
        self.card.set_dock_view(None, False)
        self.brief_collapsed = False
        self.card.set_brief(False)
        w, h = self.card.w, self.card.h
        self._place(int(cx - w / 2), int(cy - h / 2))
        self.cfg.update(dock=None, x=self._x, y=self._y)

    def undock(self, show_card: bool = False) -> None:
        if not self.dock:
            return
        if self.dock_collapsed:
            x, y, w, h = self._tab_rect()
        else:
            x, y, w, h = self._expanded_rect()
        self._undock_to(x + w / 2, y + h / 2)
        if show_card:
            self.show(expand=True)

    def dock_to_nearest(self) -> str | None:
        """Dock to the closest screen edge (used by the settings button)."""
        if self.dock:
            return self.dock
        x = int(self._x or 0)
        y = int(self._y or 0)
        w, h = self.card.w, self.card.h
        work = winutil.monitor_work_area(x + w // 2, y + h // 2)
        edge = engine.pick_dock_edge(x, y, w, h, work, 10 ** 6)
        if edge:
            self._dock_to(edge, x + w / 2, y + h / 2)
        return edge

    def _restore_view(self) -> None:
        if self.dock:
            self.card.set_dock_view(self.dock, self.dock_collapsed)
        elif self._brief_displayed():
            self.card.set_brief(True)
        else:
            self.card.set_brief(False)

    def _bind_keys(self) -> None:
        self.root.bind("<space>", self._on_space)
        self.root.bind("<Escape>", lambda _e: self.hide())
        self.root.bind("<Key-1>", lambda _e: self.grade("know"))
        self.root.bind("<Key-2>", lambda _e: self.grade("fuzzy"))
        self.root.bind("<Key-3>", lambda _e: self.grade("unknown"))
        self.root.bind("<Right>", lambda _e: self.skip())
        self.root.bind("<n>", lambda _e: self.skip())
        self.root.bind("<Control-d>", lambda _e: self.toggle_brief())
        self.root.bind("<Control-p>", lambda _e: self.open_panel())

    def run(self) -> None:
        self.root.after(60, self._boot)
        self.root.mainloop()

    def _boot(self) -> None:
        self._start_hotkeys()
        self._start_tray()
        if not self._restore_round():
            self.load_next()
        self.show()
        self.log.info(
            "boot screen=%sx%s work=%s card=%sx%s at=%s,%s scale=%.2f",
            self.root.winfo_screenwidth(), self.root.winfo_screenheight(),
            winutil.work_area(), self.card.w, self.card.h,
            self._x, self._y, theme.SCALE,
        )
        self.root.after(120, self._poll_tray)
        self.root.after(1500, self._tick)
        if self._open_panel_on_boot:
            self.root.after(200, lambda: self.open_panel(self._boot_tab or "overview"))
        elif self.db.meta_get("onboarded") != "1":
            self.db.meta_set("onboarded", "1")
            self.root.after(400, self._onboarding_hint)

    def _idle_hint(self) -> None:
        """Put back the hint that matches what is on screen right now.

        The prompt and the summary have no hint of their own; only a word
        card shows the key reminder.
        """
        if self._review_scope is not None:
            if self.current is None:
                self.card.set_hint("", theme.FAINT)
            elif self.revealed:
                self.card.set_hint("主动复习 · 不影响进度", theme.FAINT)
            else:
                self.card.set_hint(
                    f"{self._review_scope_label()} · 点击卡片看释义",
                    theme.FAINT,
                )
            return
        if self.current is None:
            self.card.set_hint("", theme.FAINT)
            return
        self.card.set_hint(
            "" if self.revealed else "空格 看释义 · 点击卡片",
            theme.FAINT,
        )

    def _onboarding_hint(self) -> None:
        self.card.set_hint("点 × 隐藏 · 点击托盘图标唤回", theme.DIM)
        self.root.after(7000, self._idle_hint)

    def _stop_hotkeys(self) -> None:
        for job in (self._hotkey_poll_job, self._hotkey_warn_job):
            if job is not None:
                self.root.after_cancel(job)
        self._hotkey_poll_job = self._hotkey_warn_job = None
        if self._hotkeys:
            self._hotkeys.stop()
            self._hotkeys = None
        self._hotkey_status = {}

    def _start_hotkeys(self) -> None:
        self._stop_hotkeys()
        bindings = PRESETS.get(self.cfg.get("hotkey_preset"), {})
        if not bindings:
            return
        try:
            self._hotkeys = HotkeyManager(bindings)
            self._hotkeys.start()
            self._hotkey_status = self._hotkeys.status()
            self._hotkey_poll_job = self.root.after(90, self._poll_hotkeys)
            if not all(self._hotkey_status.values()):
                self._hotkey_warn_job = self.root.after(700, self._check_hotkey_conflicts)
            self.log.info("hotkeys: %s", self._hotkey_status)
        except Exception:
            self.log.exception("hotkey manager failed")
            self._stop_hotkeys()

    def _poll_hotkeys(self) -> None:
        self._hotkey_poll_job = None
        manager = self._hotkeys
        if not manager:
            return
        for action in manager.poll():
            try:
                self._handle_hotkey(action)
            except Exception:
                self.log.exception("hotkey action %s failed", action)
            if manager is not self._hotkeys:
                return
        self._hotkey_poll_job = self.root.after(90, self._poll_hotkeys)

    def _start_tray(self) -> None:
        try:
            self._tray = TrayIcon(log=self.log)
            self._tray.start()
            self.log.info("tray icon started")
        except Exception:
            self.log.exception("tray icon failed")
            self._tray = None

    def _poll_tray(self) -> None:
        if self._tray:
            for action in self._tray.poll():
                try:
                    self._handle_tray(action)
                except Exception:
                    self.log.exception("tray action %s failed", action)
        self.root.after(120, self._poll_tray)

    def _handle_tray(self, action: str) -> None:
        if action == "show":
            self.wake()
        elif action == "hide":
            self.hide_all()
        elif action == "panel":
            self.open_panel()
        elif action == "help":
            self.open_panel("help")
        elif action == "support":
            self.open_panel("support")
        elif action == "quit":
            self.quit_app()
        self.note_activity()

    def _handle_hotkey(self, action: str) -> None:
        if action == "toggle":
            self.toggle_visible()
        elif action == "brief":
            self.toggle_brief()
        elif action == "panel":
            self.open_panel()
        elif action == "next":
            if self.root.winfo_viewable() and not self._panel_visible():
                self.skip()
        elif action == "fail":
            if self.root.winfo_viewable() and not self._panel_visible():
                self.grade("unknown")
        elif action == "fuzzy":
            if self.root.winfo_viewable() and not self._panel_visible():
                self.grade("fuzzy")
        elif action == "pass":
            if self.root.winfo_viewable() and not self._panel_visible():
                self.grade("know")
        self.note_activity()

    def _panel_visible(self) -> bool:
        return bool(
            self.panel and self.panel.winfo_exists() and self.panel.winfo_viewable()
        )

    def _check_hotkey_conflicts(self) -> None:
        self._hotkey_warn_job = None
        missing = [a for a, ok in self._hotkey_status.items() if not ok]
        if missing:
            preset = self.cfg.get("hotkey_preset") or "off"
            names = "、".join(PRESETS.get(preset, {}).get(a, a) for a in missing)
            self.log.warning("hotkeys unavailable: %s", names)
            self.card.set_hint("热键冲突 · 设置里更换", theme.GOLD)
            self.root.after(6000, self._idle_hint)

    # ------------------------------------------------------------ visibility
    def show(self, focus: bool = False, expand: bool = False) -> None:
        """Show the configured resting view unless expansion was requested."""
        self.card.close_review_popup()
        self._card_parked = False
        self._resting_pointer = (self.root.winfo_pointerxy()
                                 if not expand and (self.dock or self.brief) else None)
        if self.dock:
            if expand:
                self._dock_cooldown_until = 0.0
            self._apply_dock(expanded=expand, show=True)
        else:
            self.brief_collapsed = self.brief and not expand
            self._place(self._x, self._y, show=True)
        target = self.card.window
        if self.cfg.get("topmost"):
            winutil.raise_window(target.winfo_id())
        if focus:
            target.focus_force()
        self.card.reset_hover()
        self.note_activity()

    def hide(self) -> None:
        self.card.withdraw()
        self.note_activity()

    def hide_all(self) -> None:
        self.hide()
        if self.panel and self.panel.winfo_exists():
            self.panel.withdraw()

    def wake(self) -> None:
        """Bring the card back, or the panel when that is the open window."""
        if self.panel and self.panel.winfo_exists():
            self.panel.deiconify()
            self.panel.lift()
            self.panel.focus_force()
            self.panel.refresh()
            self._park_card()
        else:
            self.show(expand=True)
        self.note_activity()

    def toggle_visible(self) -> None:
        panel_visible = bool(self.panel and self.panel.winfo_exists()
                             and self.panel.winfo_viewable())
        if self.card.visible() or panel_visible:
            self.hide_all()
        elif self.panel and self.panel.winfo_exists():
            self.panel.deiconify()
            self.panel.lift()
            self.panel.refresh()
            self._park_card()
        else:
            self.show(expand=True)

    def toggle_brief(self, force: bool | None = None) -> None:
        self.brief = (not self.brief) if force is None else bool(force)
        self.cfg.set("brief", self.brief)
        if self.dock:
            return
        if self.brief:
            if not self.brief_collapsed:
                self.collapse_brief(force=True)
            else:
                self.card.set_brief(True)
        else:
            self.brief_collapsed = False
            self.card.set_brief(False)
            self._place(self._x, self._y)
        self.note_activity()

    def set_alpha(self, alpha: float) -> None:
        alpha = max(0.3, min(1.0, float(alpha)))
        try:
            self.card.set_opacity(alpha)
        except tk.TclError:
            return
        if self.panel and self.panel.winfo_exists():
            self.panel.set_alpha(alpha)
        self.cfg.set("alpha", round(alpha, 2), save=False)
        if self._alpha_job:
            self.root.after_cancel(self._alpha_job)
        self._alpha_job = self.root.after(600, self.cfg.save)

    def set_card_scale(self, value: float) -> None:
        """Resize only the card; values are clamped to the safe range."""
        self.cfg.set("card_scale", theme.clamp_card_scale(value))
        self._rebuild_card()

    def set_gloss(self, enabled: bool) -> None:
        """Show or hide the reading hint behind the phonetic."""
        self.show_gloss = bool(enabled)
        self.cfg.set("homophone", self.show_gloss)
        if self.current:
            self.card.set_pronunciation(self.current)

    def set_gloss_text(self, hint: str) -> None:
        """Store a hand-written reading hint for the current word."""
        if not self.current:
            return
        self.db.update_word(self.current.id, homophone=hint)
        word = self.db.get(self.current.id)
        if word:
            self.current = word
            self.card.set_pronunciation(word)

    def set_theme(self, name: str) -> None:
        """Repaint the whole UI in another palette (no restart needed)."""
        name = theme.apply(name)
        self.cfg.set("theme", name)
        theme.install_ttk(self.root)
        tab = self.panel.current_tab_name() if self._panel_visible() else None
        if self.panel and self.panel.winfo_exists():
            # Repainting the panel must not briefly reveal a parked card.
            self.cfg.set("panel_geometry", self.panel.geometry())
            self.panel.destroy()
            self.panel = None
        self._rebuild_card()
        if tab:
            self.open_panel(tab)

    def _rebuild_card(self) -> None:
        was_visible = self.card.visible()
        self.card_scale = theme.clamp_card_scale(self.cfg.get("card_scale", 0.8))
        self.card.withdraw()
        self.card.destroy()
        self.card = CardView(self)
        self.card.set_topmost(bool(self.cfg.get("topmost")))
        self.card.set_opacity(float(self.cfg.get("alpha")))
        self.card.set_stat(self._stat_text())
        if self._review_scope is not None:
            if self.current is not None:
                self._render_current()
                self._restore_view()
            else:
                self._draw_review_word()
        elif self.current:
            self._render_current()
            self.card.set_progress(self._round_progress(), self.round_kind)
            self._restore_view()
        else:
            self._apply_empty()
        if self.dock:
            self._apply_dock(expanded=not self.dock_collapsed, show=was_visible)
        else:
            self._place(self._x, self._y, show=was_visible)

    def set_topmost(self, enabled: bool) -> None:
        self.cfg.set("topmost", bool(enabled))
        try:
            self.card.set_topmost(bool(enabled))
            if enabled:
                winutil.raise_window(self.card.window.winfo_id())
        except tk.TclError:
            pass

    def hotkey_status(self) -> dict[str, bool]:
        return dict(self._hotkey_status)

    def apply_hotkey_preset(self, preset: str) -> None:
        if preset not in PRESETS:
            preset = "off"
        self.cfg.set("hotkey_preset", preset)
        self._start_hotkeys()

    def set_autostart(self, enabled: bool) -> bool:
        command = winutil.launch_command(self.base_dir / "app.py")
        ok = winutil.set_autostart(bool(enabled), command)
        if ok:
            self.cfg.set("autostart", bool(enabled))
        return ok

    def save_position(self) -> None:
        if self.dock:
            self._persist_dock()
            return
        self._place(self._x, self._y)
        self.cfg.update(x=self._x, y=self._y)

    def note_activity(self) -> None:
        self._last_activity = time.time()

    def pointer_left(self) -> None:
        self._resting_pointer = None
        if self.busy and not self._review_confirm:
            return
        if (self.dock and not self.dock_collapsed
                and not self.card.editing_gloss):
            # Leaving a docked card tucks it back to the edge immediately; the
            # revealed state is kept for the next hover.
            self.collapse_dock()
        elif (self.brief and not self.dock and not self.brief_collapsed
              and not self.card.editing_gloss):
            self.collapse_brief()

    # ------------------------------------------------------------ flow
    def start_round(self, size: int | None = None,
                    review_only: bool = False) -> None:
        """Open a round. No size means "take the suggested amount"."""
        self._cancel_advance()
        self._clear_review_state()
        due_all = self.db.due_ids()
        cap = int(self.cfg.get("daily_new") or 0)
        quota = engine.remaining_quota(cap, self._daily_used())
        left_new = self.db.new_count()
        fresh: list[int] = []
        if review_only:
            due = list(due_all)
            size = len(due)
        else:
            if size is None:
                size = engine.suggest_round(
                    len(due_all), int(self.cfg.get("round_size") or 20),
                    left_new, quota,
                )
            reviews, fresh_count = engine.plan_round(
                size, len(due_all), left_new, quota
            )
            fresh = self.db.pick_new_ids(fresh_count) if fresh_count else []
            due = due_all[:reviews]
            size = reviews + fresh_count
        if not due and not fresh:
            self.round = None
            self._round_summary = None
            self.load_next()
            return
        self.round = engine.Round(
            new_ids=fresh, due_ids=due,
            first_sight=self.db.unseen_ids(fresh),
        )
        self._round_summary = None
        self._round_early = False
        self._round_day = self._today_key()
        self._counted_new = set()
        self.load_next()

    # ------------------------------------------------------------ quota
    def _today_key(self) -> str:
        return datetime.now().strftime("%Y-%m-%d")

    def _daily_used(self) -> int:
        return self.db.daily_used(self._today_key())

    def _bump_daily(self, count: int) -> None:
        if count > 0:
            self.db.bump_daily(self._today_key(), count)

    def _quota_note(self) -> str:
        cap = int(self.cfg.get("daily_new") or 0)
        if not cap:
            return ""
        return f"今日新词已用 {self._daily_used()} / {cap} 个。"

    def _too_many_note(self, projected: int) -> str:
        """A gentle warning once today's new words get heavy."""
        used = self._daily_used()
        if used <= NEW_SOFT_LIMIT and projected <= NEW_SOFT_LIMIT:
            return ""
        rng = random.Random(f"{self._today_key()}-{used}-{projected}")
        if used > NEW_SOFT_LIMIT:
            return rng.choice(_OVER_WARNINGS).format(n=used)
        return rng.choice(_PROJECT_WARNINGS).format(n=projected)

    # ------------------------------------------------------------ resume
    def _save_round(self, show_current: bool = True) -> None:
        """Keep the live round on disk so a restart can pick it up.

        The live card (and whether its meaning is revealed) is stored so a
        restart resumes the same view.  Once graded we store no card: a
        restart should draw the next one instead of showing the word the
        user already rated.
        """
        if self.round is None:
            self.db.meta_set("round_state", "")
            return
        # A round that kept running across midnight now belongs to the new
        # day: otherwise a restart would throw away work in progress.
        today = self._today_key()
        if self._round_day != today:
            self._round_day = today
        word, revealed, kind = self._review_saved or (self.current, self.revealed, self.round_kind)
        current = word.id if (show_current and word) else None
        payload = {
            "book": self.db.book,
            "day": self._round_day or self._today_key(),
            "round": self.round.to_state(),
            "current": current,
            "kind": kind,
            "revealed": bool(revealed),
            "counted_new": sorted(self._counted_new),
        }
        self.db.meta_set("round_state", json.dumps(payload))

    def _restore_round(self) -> bool:
        """Resume today's round; yesterday's round is thrown away."""
        raw = self.db.meta_get("round_state")
        if not raw:
            return False
        try:
            data = json.loads(raw)
            if data.get("day") != self._today_key() or data.get("book", "all") != self.db.book:
                self.log.info("round from %s dropped: new day", data.get("day"))
                self.db.meta_set("round_state", "")
                return False
            round_ = engine.Round.from_state(data["round"])
            counted = {int(i) for i in data.get("counted_new", [])}
            current = int(data["current"]) if data.get("current") else None
            if current is not None and current not in round_.new_ids + round_.due_ids:
                raise ValueError("Invalid saved card")
        except Exception:
            self.log.exception("round state unreadable, starting fresh")
            self.db.meta_set("round_state", "")
            return False
        if round_.total <= 0:
            self.db.meta_set("round_state", "")
            return False
        self.round = round_
        self._round_summary = None
        self._round_early = False
        self._round_day = data.get("day") or self._today_key()
        self._counted_new = counted
        word = self.db.get(current) if current else None
        if word is None:
            if current:
                round_.remove(current)
            self.current = None
            self.load_next()
            return True
        self.current = word
        self.round_kind = data.get("kind") or "due"
        self.revealed = bool(data.get("revealed"))
        self._render_current()
        self.card.set_progress(self._round_progress(), self.round_kind)
        self.card.set_stat(self._stat_text())
        self._restore_view()
        self.log.info("round resumed: %s", self._round_progress())
        return True

    def load_next(self) -> None:
        self.busy = False
        if self.round is None:
            self._save_round()
            if self._round_summary is not None:
                self._show_round_done()
            else:
                self._show_round_prompt()
            return
        while True:
            picked = self.round.next_word()
            if picked is None:
                self.round_done()
                return
            word_id, kind = picked
            word = self.db.get(word_id)
            if (word is None or (kind in ("new", "recheck") and word.learned)
                    or (kind in ("due", "relearn") and not word.learned
                        and word.next_due_at is None)):
                self.round.remove(word_id)
                continue
            if kind == "new" and word_id not in self._counted_new:
                cap = int(self.cfg.get("daily_new") or 0)
                if cap and self._daily_used() >= cap:
                    self.round.remove(word_id)
                    continue
            break
        self.current = word
        self.round_kind = kind
        self.revealed = False
        heavy = False
        if kind == "new" and word_id not in self._counted_new:
            # Daily quota counts cards that were actually shown, not picked.
            self._counted_new.add(word_id)
            self._bump_daily(1)
            used = self._daily_used()
            heavy = used > NEW_SOFT_LIMIT
        self.card.render(word, self.revealed, kind)
        if heavy:
            self.card.set_hint(self._too_many_note(self._daily_used()), theme.GOLD)
        self.card.set_progress(self._round_progress(), kind)
        self.card.set_stat(self._stat_text())
        self._restore_view()
        self._last_activity = time.time()
        self._save_round()

    def _render_current(self) -> None:
        """Redraw the current card in its current revealed state."""
        if self.current is None:
            return
        if self._review_scope is not None:
            self.card.render_review(
                self.current, self.revealed, self._review_scope_label(),
                confirm=self._review_confirm,
            )
        else:
            self.card.render(self.current, self.revealed, self.round_kind)

    def _round_progress(self) -> str:
        if self.round is None:
            return "本轮"
        return f"本轮 {self.round.progress}/{self.round.total}"

    def round_done(self, early: bool = False) -> None:
        self._cancel_advance()
        r = self.round
        if r is None:
            return
        self._clear_review_state()
        parts = [r.summary()]
        next_rows = self.db.upcoming(1)
        if next_rows:
            when = next_rows[0]["next_due_at"]
            if when is None or when <= time.time():
                parts.append(f"另有 {self.db.due_count()} 个词到期")
            else:
                parts.append(f"下次复习 {datetime.fromtimestamp(when):%m-%d %H:%M}")
        hardest = self.db.hardest(r.seen_ids)
        if hardest:
            parts.append("最难记：" + "、".join(row["term"] for row in hardest))
        self._round_summary = "\n".join(parts)
        self._due_snapshot = (self._today_key(), self.db.due_count())
        self._round_early = early
        self.round = None
        self.current = None
        self._save_round()
        self.load_next()

    def end_round(self) -> None:
        """Stop a round early; unfinished words simply stay where they were."""
        if self.round is not None:
            self.round_done(early=True)

    def discard_round(self) -> None:
        """Drop the live round without a summary (used after wiping progress)."""
        self._cancel_advance()
        self._clear_review_state()
        self.round = None
        self.current = None
        self._round_summary = None
        self._round_early = False
        self._prompt_size = 0
        self._counted_new = set()
        self._save_round()
        self.load_next()

    # ------------------------------------------------------------ backups
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    def backup_now(self, reason: str = "manual") -> Path | None:
        """Write a snapshot of the database plus config; None when it failed."""
        folder = self.backup_dir()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = folder / f"{stamp}-{reason}.db"
        try:
            self.db.backup_to(dest)
            cfg = self.data_dir / "config.json"
            if cfg.exists():
                shutil.copy2(cfg, dest.with_suffix(".json"))
        except Exception:
            self.log.exception("backup failed")
            return None
        self._prune_backups()
        self.log.info("backup written: %s", dest.name)
        return dest

    def _prune_backups(self) -> None:
        files = sorted(self.backup_dir().glob("*.db"))
        for old in files[:-BACKUP_KEEP]:
            for path in (old, old.with_suffix(".json")):
                try:
                    path.unlink()
                except OSError:
                    pass

    def list_backups(self) -> list[tuple[Path, str, int]]:
        """Newest first: (path, label, size in bytes)."""
        rows: list[tuple[Path, str, int]] = []
        for path in self.backup_dir().glob("*.db"):
            try:
                stat = path.stat()
            except OSError:
                continue
            stamp = path.stem.split("-", 2)
            reason = stamp[2] if len(stamp) > 2 else ""
            label = datetime.fromtimestamp(stat.st_mtime).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
            rows.append((path, f"{label}  {reason}".strip(), stat.st_size))
        rows.sort(key=lambda row: row[0].stat().st_mtime, reverse=True)
        return rows

    def factory_reset(self) -> bool:
        """Back up, then wipe the library and settings back to a fresh install."""
        if self.backup_now("pre-reset") is None:
            return False
        self.round = None
        self.current = None
        self._round_summary = None
        self._counted_new = set()
        try:
            self.db.reset_library()
            books.initialize(self.db, self.base_dir / "data")
        except Exception:
            self.log.exception("factory reset failed")
            return False
        for key, value in DEFAULTS.items():
            if key not in WINDOW_KEYS:
                self.cfg.set(key, value, save=False)
        self.cfg.save()
        self._reload_ui()
        self.log.info("factory reset done: %s", self.db.stats())
        return True

    def restore_backup(self, db_path: Path) -> bool:
        """Validate and migrate an isolated copy before overwriting live data."""
        cfg_path = db_path.with_suffix(".json")
        try:
            with tempfile.TemporaryDirectory(dir=self.data_dir) as tmp:
                path = Path(tmp) / "snapshot.db"
                shutil.copyfile(db_path, path)
                check = sqlite3.connect(str(path))
                try:
                    tables = {r[0] for r in check.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )}
                    if (not {"words", "reviews", "meta"} <= tables or
                            check.execute("PRAGMA quick_check").fetchone()[0] != "ok"):
                        raise ValueError("Invalid QuietWords snapshot")
                finally:
                    check.close()
                candidate = Database(path)
                try:
                    books.initialize(candidate, self.base_dir / "data")
                    candidate.stats()
                    candidate.upcoming()
                    if candidate.conn.execute("PRAGMA foreign_key_check").fetchone():
                        raise ValueError("Broken references in snapshot")
                    cfg = None
                    if cfg_path.is_file():
                        if not isinstance(json.loads(cfg_path.read_text(encoding="utf-8")), dict):
                            raise ValueError("Invalid settings")
                        shutil.copyfile(cfg_path, path.with_suffix(".json"))
                        cfg = Config(path.with_suffix(".json"))
                    if self.backup_now("pre-restore") is None:
                        return False
                    # SQLite's backup API commits the replacement atomically,
                    # including WAL state, without removing live sidecar files.
                    if cfg:
                        cfg.path = self.cfg.path
                        cfg.save()
                    try:
                        self.db.replace_from(candidate)
                    except Exception:
                        self.cfg.save()
                        raise
                    if cfg:
                        self.cfg = cfg
                finally:
                    candidate.close()
        except Exception:
            self.log.exception("restore failed")
            return False
        self.round = None
        self.current = None
        self._round_summary = None
        self._counted_new = set()
        self._reload_ui()
        self.log.info("restored snapshot: %s", db_path.name)
        return True

    def _reload_ui(self) -> None:
        """Repaint everything after the database or the settings were swapped."""
        self._start_hotkeys()
        self._cancel_advance()
        self._clear_review_state()
        self.show_gloss = bool(self.cfg.get("homophone"))
        self.brief = bool(self.cfg.get("brief"))
        self.brief_collapsed = bool(self.brief and not self.dock)
        theme.apply(self.cfg.get("theme") or "dark")
        theme.install_ttk(self.root)
        self._rebuild_card()
        if self.panel and self.panel.winfo_exists():
            self.panel.destroy()
            self.panel = None
        if not self._restore_round():
            self.load_next()
        self.show()

    def _show_round_prompt(self) -> None:
        size = int(self.cfg.get("round_size") or 20)
        self._prompt_size = 0
        left_new = self.db.new_count()
        due = self.db.due_count()
        self._due_snapshot = (self._today_key(), due)
        cap = int(self.cfg.get("daily_new") or 0)
        used = self._daily_used()
        quota = engine.remaining_quota(cap, used)
        can_new = engine.plan_round(size, due, left_new, quota)[1]
        upcoming = self.db.upcoming(1)
        next_note = ""
        if not due and upcoming:
            deadline = datetime.fromtimestamp(upcoming[0]["next_due_at"])
            next_note = f"下次复习 {deadline:%m-%d %H:%M}"
        if not left_new and not due:
            self._show_empty(
                "暂时没有到期复习" if next_note else "这本词库还是空的",
                next_note or "打开词库新增单词，或切换学习词库。",
                ("打开词库", lambda: self.open_panel("library")),
                ("看统计", lambda: self.open_panel("overview")),
            )
            return
        if can_new <= 0 and not due:
            self._show_empty(
                "今天的新词额度用完了",
                self._quota_note() + ("\n" + next_note if next_note else ""),
                ("打开词库", lambda: self.open_panel("library")),
                ("看统计", lambda: self.open_panel("overview")),
            )
            return
        lines = []
        suggested = engine.suggest_round(due, size, left_new, quota)
        self._prompt_size = suggested
        if due:
            new_part = max(0, suggested - due)
            line = f"建议 {suggested} 张：复习 {due}"
            if new_part:
                line += f" + 新词 {new_part}"
            lines.append(line)
        elif suggested:
            lines.append(f"本轮 {suggested} 张新词")
            if next_note:
                lines.append(next_note)
        if cap:
            lines.append(f"今日新词 {used}/{cap}")
        elif used:
            lines.append(f"今天已学 {used} 个新词")
        warn = self._too_many_note(used + max(0, suggested - due))
        if warn:
            lines.append(warn)
        small = max(5, size // 2)
        if due:
            left = (f"只复习 {due} 个",
                    lambda: self.start_round(None, review_only=True))
            right = (f"建议 {suggested} 张",
                     lambda: self.start_round(suggested))
        else:
            left = (f"少一点 {min(small, suggested)} 个",
                    lambda: self.start_round(min(small, suggested)))
            right = (f"开始 {suggested} 个",
                     lambda: self.start_round(suggested))
        if self.db.book != "all":
            lines[0] = books.TITLES[self.db.book] + "  ·  " + lines[0]
        self._show_empty("开始一轮", "\n".join(lines), left, right,
                         third=("自定义", self.ask_round_size))
        self.card.set_progress("未开始", "due")

    def card_hint_clicked(self) -> None:
        """The clickable hint (when there is one) opens the custom-size box."""
        if self._review_scope is not None:
            return
        if not self.card.hint.cget("text"):
            return
        if self.round is None and self._round_summary is None:
            self.ask_round_size()

    def ask_round_size(self) -> None:
        if self._size_popup is not None:
            return
        self._size_popup = NumberPopup(
            self.card, int(self.cfg.get("round_size") or 20),
            self._custom_round_done, warn=self._size_warning,
        )

    def _size_warning(self, text: str) -> str:
        """Live note inside the size popup when the number gets heavy."""
        try:
            total = int(text)
        except ValueError:
            return ""
        used = self._daily_used()
        quota = engine.remaining_quota(int(self.cfg.get("daily_new") or 0), used)
        new_part = engine.plan_round(total, self.db.due_count(), self.db.new_count(), quota)[1]
        projected = used + new_part
        if projected <= NEW_SOFT_LIMIT:
            return ""
        if used:
            return (f"这轮 {new_part} 个 + 今天已学 {used} 个"
                    f" = {projected} 个，太多了")
        return f"这轮 {new_part} 个 = 今天 {projected} 个新词，太多了"

    def _custom_round_done(self, text: str | None) -> None:
        self._size_popup = None
        if not text:
            return
        try:
            size = int(text)
        except ValueError:
            return
        self.start_round(max(1, min(200, size)))

    def _show_round_done(self) -> None:
        title = "本轮结束" if getattr(self, "_round_early", False) else "本轮完成"
        self._show_empty(
            title,
            self._round_summary or "",
            ("看统计", lambda: self.open_panel("overview")),
            ("再来一轮", self._prompt_again),
        )
        self.card.set_progress("已完成", "due")

    def _prompt_again(self) -> None:
        """Back to the prompt so the next round still shows due/quota numbers."""
        self._round_summary = None
        self.load_next()

    def _show_empty(self, title: str, subtitle: str, fail, passing,
                    third: tuple[str, object] | None = None) -> None:
        self._empty = (title, subtitle, fail, passing, third)
        self._apply_empty()

    def _apply_empty(self) -> None:
        """Paint the empty state; also used after the card is rebuilt."""
        if not self._empty:
            return
        title, subtitle, fail, passing, third = self._empty
        self.current = None
        self.revealed = False
        self.card.set_empty(title, subtitle)
        self.card.set_actions(fail[0], fail[1], passing[0], passing[1],
                              third=third)
        self.card.set_stat(self._stat_text())
        self._restore_view()

    def _stat_text(self) -> str:
        s = self.db.stats()
        return f"已背 {s.learned}/{s.total}"

    def peek(self) -> None:
        if (self.dock_collapsed or self.brief_collapsed or self.revealed
                or not self.current or self.busy):
            return
        self.revealed = True
        self.card.set_revealed(True)
        if self._review_scope is None:
            self._save_round()
        self.card.set_hint(
            "主动复习 · 不影响进度" if self._review_scope is not None else "",
            theme.FAINT,
        )
        self.note_activity()

    def _on_space(self, _event=None) -> str:
        if self.brief_collapsed or self.dock_collapsed:
            return "break"
        if self._review_scope is not None:
            if not self.revealed:
                self.peek()
            else:
                self.skip()
            return "break"
        if self.round is None:
            if self._round_summary is not None:
                self._prompt_again()
            else:
                self.start_round(self._prompt_size or None)
        elif not self.revealed:
            self.peek()
        else:
            self.skip()
        return "break"

    def skip(self) -> None:
        if (self.busy or self.dock_collapsed or self.brief_collapsed
                or not self.current):
            return
        if self._review_scope is not None:
            if not self.revealed:
                self.peek()
                return
            self._review_advance()
            return
        if self.round is None:
            return
        if not self.revealed:
            self.peek()
            return
        self.round.first_sight.discard(self.current.id)
        if self.round_kind == "new" and self.current.next_due_at is None:
            now = time.time()
            self.db.start_learning(self.current.id, self.current.weight, now, now + 10 * engine.MINUTE)
        self.round.pending[self.current.id] = engine.CHECK_GAP
        if self.round.defer_if_alone(self.current.id):
            self.round_done(early=True)
            return
        self.load_next()

    def grade(self, rating: str) -> None:
        if (self.busy or self.dock_collapsed or self.brief_collapsed
                or not self.current):
            return
        if self._review_scope is not None:
            if not self.revealed:
                self.peek()
                return
            if rating == "know":
                self.review_rate("know")
            elif rating == "fuzzy":
                self.review_rate("fuzzy")
            else:
                self.review_rate("forgot")
            return
        if self.round is None:
            return
        if not self.revealed:
            # The meaning must be visible before self-rating.
            self.peek()
            return
        self._commit_grade(rating)

    def _commit_grade(self, rating: str) -> None:
        if (self.busy or self.dock_collapsed or self.brief_collapsed
                or not self.current or self.round is None
                or self._review_scope is not None):
            return
        word = self.current
        self.busy = True
        self.note_activity()
        action = self.round.grade(word.id, rating)
        if action == "ignored":
            self.busy = False
            return
        now = time.time()
        plan = engine.schedule(word, action, now)
        deadline = now + plan.delay
        weight = engine.adjust_weight(word.weight, rating)
        if action in ("learned", "learned_fast"):
            self.db.mark_learned(word.id, now, deadline, plan.step, weight)
        elif self.round_kind in ("new", "recheck"):
            self.db.start_learning(word.id, weight, now, deadline)
        else:
            self.db.record_review(
                word.id, rating == engine.RATING_KNOW, weight, now,
                step=plan.step, next_due_at=deadline,
                practice=self.round_kind == "relearn",
            )
        self.round.defer_if_alone(word.id)
        if word.id in self.round.pending:
            text = "再确认一次" if rating == "know" else "过几张再来"
        else:
            text = plan.label + "复习"
        label = {"know": "认识", "fuzzy": "模糊", "unknown": "不认识"}[rating]
        self.card.flash(rating, f"{label} · {text}")
        self.card.set_stat(self._stat_text())
        self.card.set_progress(self._round_progress(), self.round_kind)
        self._save_round(show_current=False)
        self._advance_job = self.root.after(520, self._advance)

    def _cancel_advance(self) -> None:
        if self._advance_job is not None:
            self.root.after_cancel(self._advance_job)
            self._advance_job = None
        self.busy = False

    def _advance(self) -> None:
        self._advance_job = None
        self.busy = False
        self.load_next()

    # ------------------------------------------------------------ active review
    def _clear_review_state(self) -> None:
        self._review_scope = None
        self._review_saved = None
        self._review_confirm = False
        card = getattr(self, "card", None)
        if card is not None:
            card.close_review_popup()
            card.hide_review_confirm()

    def review_counts(self) -> tuple[int, int]:
        """Numbers behind the hover panel: today learned, all learned."""
        stats = self.db.stats()
        return stats.today_learned, stats.learned

    def _review_scope_label(self) -> str:
        return "今日已背" if self._review_scope == "today" else "全部已背"

    def start_review(self, scope: str) -> None:
        if scope not in ("today", "all") or self.busy:
            return
        ids = self.db.learned_ids(today=(scope == "today"))
        if not ids:
            self.card.close_review_popup()
            self.card.set_hint(
                "今天还没有已背的单词" if scope == "today" else "还没有已背的单词",
                theme.DIM,
            )
            self.root.after(2500, self._idle_hint)
            return
        if self._review_scope is None:
            self._review_saved = (self.current, self.revealed, self.round_kind)
        self._review_scope = scope
        self._review_confirm = False
        self.busy = False
        self.card.close_review_popup()
        self.show(expand=True)
        self._draw_review_word()
        self.log.info("active review started: %s", scope)

    def _draw_review_word(self, avoid: int | None = None) -> None:
        if self._review_scope is None:
            return
        ids = self.db.learned_ids(today=(self._review_scope == "today"))
        if avoid is not None and len(ids) > 1:
            ids = [i for i in ids if i != avoid] or ids
        word = None
        while ids and word is None:
            wid = random.choice(ids)
            word = self.db.get(wid)
            if word is None:
                ids.remove(wid)
        if word is None:
            self.exit_review()
            self.card.set_hint("没有可复习的单词了", theme.DIM)
            return
        self.current = word
        self.revealed = False
        self._review_confirm = False
        self.busy = False
        self.card.render_review(word, False, self._review_scope_label())
        self.card.set_stat(self._stat_text())
        self._restore_view()
        self.note_activity()

    def review_rate(self, rating: str) -> None:
        if (self._review_scope is None or self.busy or self.dock_collapsed
                or self.brief_collapsed):
            return
        word = self.current
        if not word:
            return
        if not self.revealed:
            self.peek()
            return
        if rating == "forgot":
            self._review_forgot(word)
            return
        if rating not in ("know", "fuzzy"):
            return
        self.busy = True
        self.note_activity()
        text = "认识 · 下一个" if rating == "know" else "模糊 · 下一个"
        self.card.flash(rating, text)
        self.root.after(240, self._review_advance)

    def _review_forgot(self, word) -> None:
        if self._review_scope is None or self.busy:
            return
        self._review_confirm = True
        self.busy = True
        self.note_activity()
        self.card.close_review_popup()
        self.card.set_busy(True)
        self.card.show_review_confirm(word.term)

    def cancel_review_forgot(self) -> None:
        if not self._review_confirm:
            return
        self._review_confirm = False
        self.busy = False
        self.card.hide_review_confirm()
        self.card.set_busy(False)
        self.note_activity()

    def confirm_review_forgot(self) -> None:
        if not self._review_confirm or self._review_scope is None:
            return
        word = self.current
        if not word:
            self.cancel_review_forgot()
            return
        self._review_confirm = False
        self.card.hide_review_confirm()
        self.db.mark_unlearned(word.id)
        self.remove_from_round([word.id])
        self.card.set_stat(self._stat_text())
        self.card.set_hint("已重新加入未背", theme.DIM)
        self.busy = True
        self.card.set_busy(True)
        self.root.after(450, self._review_advance)

    def _review_advance(self) -> None:
        if self._review_scope is None or self._review_confirm:
            return
        self.busy = False
        avoid = self.current.id if self.current else None
        self._draw_review_word(avoid=avoid)

    def exit_review(self) -> None:
        if self._review_scope is None:
            return
        saved = self._review_saved or (None, False, "due")
        self._review_scope = None
        self._review_saved = None
        self._review_confirm = False
        self.busy = False
        self.card.hide_review_confirm()
        self.card.close_review_popup()
        self.current, self.revealed, self.round_kind = saved
        if self.current is not None:
            word = self.db.get(self.current.id)
            if word is not None:
                self.current = word
                self._render_current()
                self.card.set_progress(self._round_progress(), self.round_kind)
                self.card.set_stat(self._stat_text())
                self._restore_view()
                self.note_activity()
                return
            self.current = None
            self.revealed = False
        self.load_next()
        self.note_activity()

    # ------------------------------------------------------------ panel
    def remove_from_round(self, ids: list[int]) -> None:
        """A panel edit or active review must not resurrect a stale card."""
        if not self.round:
            return
        for wid in ids:
            self.round.remove(wid)
        if self._review_scope is not None:
            saved = self._review_saved
            if saved and saved[0] and saved[0].id in ids:
                self._review_saved = (None, False, "due")
            self._save_round()
        else:
            if self.current and self.current.id in ids:
                self._cancel_advance()
                self.current = None
            self._save_round(show_current=not self.busy)

    def open_panel(self, tab: str | None = None) -> None:
        self.note_activity()
        if self.panel and self.panel.winfo_exists():
            self.panel.deiconify()
            self.panel.lift()
            self.panel.focus_force()
            self.panel.refresh()
            if tab:
                self.panel.select_tab(tab)
            self._withdraw_card_for_panel()
            return
        from qw.panel import Panel

        self.panel = Panel(self)
        if tab:
            self.panel.select_tab(tab)
        self._withdraw_card_for_panel()

    def _withdraw_card_for_panel(self) -> None:
        # Wait for the independent panel to be visible before hiding the card.
        panel = self.panel

        def hide(attempt: int = 0) -> None:
            if not (panel and panel is self.panel and panel.winfo_exists()):
                return
            if panel.winfo_viewable():
                self._park_card()
            elif attempt < 20:
                self.root.after(100, lambda: hide(attempt + 1))

        self.root.after(80, hide)

    def _park_card(self) -> None:
        if not self._card_parked:
            self.card.withdraw()
            self._card_parked = True

    def on_panel_closed(self, *, expand: bool = False) -> None:
        # A fast close can beat the scheduled park. Refresh the old card
        # while hidden so the expanded surface cannot flash on screen.
        self._park_card()
        self.panel = None
        word = self.db.get(self.current.id) if self.current else None
        if word is None:
            self.current = None
            if self._review_scope is not None:
                self._draw_review_word()
            else:
                self.load_next()
        else:
            # The panel may have edited or deleted other words.
            self.current = word
            self._render_current()
            self.card.set_stat(self._stat_text())
        self.show(expand=expand)

    # ------------------------------------------------------------ periodic
    def _flag_stamp(self) -> float:
        try:
            return self._show_flag.stat().st_mtime
        except OSError:
            return 0.0

    def _tick(self) -> None:
        try:
            stamp = self._flag_stamp()
            if stamp != self._flag_mtime:
                self._flag_mtime = stamp
                self.wake()
            self._auto_hide()
            if time.time() >= self._deadline_check:
                self._deadline_check = time.time() + 20
                if self._panel_visible():
                    self.panel.refresh_deadlines()
                elif self.round is None and self._review_scope is None and not self._size_popup:
                    snapshot = (self._today_key(), self.db.due_count())
                    if snapshot != self._due_snapshot:
                        # Only update the content. Never raise a hidden card.
                        self._round_summary = None
                        self._show_round_prompt()
        except Exception:
            self.log.exception("tick failed")
        finally:
            self.root.after(1500, self._tick)

    def _auto_hide(self) -> None:
        seconds = self.cfg.get("auto_hide") or 0
        if not seconds:
            return
        if self.busy or self.dock:
            return
        if self.panel and self.panel.winfo_exists() and self.panel.winfo_viewable():
            return
        if not self.card.visible() or self.card.is_hovering():
            return
        if time.time() - self._last_activity >= float(seconds):
            self.hide()
            self.log.info("auto hidden after %ss idle", seconds)

    # ------------------------------------------------------------ errors
    def _on_error(self, exc_type, exc, tb) -> None:
        self.log.error("unhandled exception", exc_info=(exc_type, exc, tb))
        try:
            self.card.set_hint("出错了 · 详情见 data/app.log", theme.BAD)
        except Exception:
            pass

    # ------------------------------------------------------------ teardown
    def quit_app(self) -> None:
        if self._quitting or self._closed:
            return
        self._quitting = True
        self.shutdown()

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.save_position()
        except Exception:
            pass
        self._stop_hotkeys()
        if self._tray:
            self._tray.stop()
            self._tray = None
        if self.panel and self.panel.winfo_exists():
            try:
                self.cfg.set("panel_geometry", self.panel.geometry())
            except tk.TclError:
                pass
            try:
                self.panel.destroy()
            except tk.TclError:
                pass
            self.panel = None
        self.db.close()
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        try:
            logging.shutdown()
        except Exception:
            pass


def _smoke_test(base: Path) -> int:
    """Exercise a packed build without showing UI or touching an open instance."""
    with tempfile.TemporaryDirectory(prefix="quietwords-test-") as tmp:
        test = QuietWords(base, Path(tmp))
        try:
            test.load_next()
            for key in books.BOOKS:
                test.select_book(key)
                if not test.db.new_count():
                    return 1
            test.start_round(1)
            if not test.current or not test.current.meaning:
                return 1
            test.root.update_idletasks()
            return 0
        finally:
            test.shutdown()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="QuietWords desktop vocabulary card")
    parser.add_argument("--data-dir", default=None, help="override the data directory")
    parser.add_argument("--smoke-test", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--panel", action="store_true", help="open the library panel on start")
    parser.add_argument("--tab", default="overview",
                        choices=["overview", "library", "settings", "help",
                                 "support"],
                        help="panel tab to open with --panel")
    args = parser.parse_args(argv)

    if getattr(sys, "frozen", False):
        # Packaged: bundled files live in _MEIPASS (read-only, wiped on exit),
        # so writable data stays next to the exe.
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        app_dir = Path(sys.executable).resolve().parent
    else:
        base = Path(__file__).resolve().parent
        app_dir = base
    if args.smoke_test:
        winutil.enable_dpi_awareness()
        return _smoke_test(base)
    data = Path(args.data_dir or os.environ.get("QUIETWORDS_DATA")
                or (app_dir / "data"))
    data = data.resolve()
    data.mkdir(parents=True, exist_ok=True)

    mutex_name = "Local\\QuietWords.SingleInstance.v2"
    show_flag = (
        Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
        / "QuietWords" / "show.request"
    )
    if not winutil.single_instance(mutex_name):
        # Any second launch (including from another copy) wakes the first one.
        winutil.request_show(show_flag)
        return 0

    winutil.enable_dpi_awareness()
    app = QuietWords(base, data, show_flag=show_flag)
    app._open_panel_on_boot = args.panel
    app._boot_tab = args.tab
    app.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
