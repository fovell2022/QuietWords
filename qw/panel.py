"""Management panel: overview, word library, settings and help."""
from __future__ import annotations

import csv
import math
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import books, theme as t
from . import winutil
from .about import AUTHOR, DATE, VERSION
from .db import Database, DuplicateWord, Word
from .hotkeys import ACTION_LABELS, PRESETS, PRESET_LABELS
from .importer import ParsedRow, ParseReport, parse_file, parse_text

TAB_INDEX = {"overview": 0, "library": 1, "settings": 2, "help": 3,
            "support": 4}
MAX_TREE_ROWS = 300


def add_rows(db: Database, rows: list[ParsedRow]) -> tuple[int, int, int]:
    return db.bulk_add([(r.term, r.phonetic, r.meaning, r.example) for r in rows])


def _fmt_last(ts: float | None) -> str:
    if not ts:
        return "—"
    dt = datetime.fromtimestamp(ts)
    if dt.date() == datetime.now().date():
        return dt.strftime("%H:%M")
    return dt.strftime("%m-%d %H:%M")


class TabBar(tk.Frame):
    """Flat tab strip.

    ttk.Notebook's Windows theme grows the active tab a couple of pixels, so
    the selected label drops below the rest. Drawing the strip here keeps
    every label on one baseline: only the colours change on selection.
    """

    def __init__(self, master, on_change=None):
        super().__init__(master, bg=t.BG)
        self._on_change = on_change
        self._strip = tk.Frame(self, bg=t.BG)
        self._strip.pack(fill="x")
        self._host = tk.Frame(self, bg=t.BG)
        self._host.pack(fill="both", expand=True)
        self._labels: list[tk.Label] = []
        self._pages: list[tk.Frame] = []
        self._current = -1

    def add(self, text: str) -> tk.Frame:
        page = tk.Frame(self._host, bg=t.BG)
        label = tk.Label(self._strip, text=text, bg=t.BG, fg=t.DIM,
                         font=t.f_ui(10), padx=t.px(16), pady=t.px(8),
                         cursor="hand2", takefocus=0)
        label.pack(side="left")
        label.bind("<Button-1>", lambda _e, i=len(self._pages): self.select(i))
        self._pages.append(page)
        self._labels.append(label)
        if self._current < 0:
            self.select(0)
        return page

    def select(self, target=None):
        if target is None:
            return self._pages[self._current] if self._current >= 0 else None
        index = int(target)
        if not 0 <= index < len(self._pages) or index == self._current:
            return
        self._current = index
        for i, label in enumerate(self._labels):
            active = i == index
            label.configure(bg=t.SURFACE_2 if active else t.BG,
                            fg=t.FG if active else t.DIM)
        for i, page in enumerate(self._pages):
            if i == index:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()
        if self._on_change:
            self._on_change()

    def index(self, page) -> int:
        try:
            return self._pages.index(page)
        except ValueError:
            return 0

    def bind(self, sequence=None, func=None, add=None):
        if sequence == "<<NotebookTabChanged>>":
            self._on_change = func
            return
        super().bind(sequence, func, add)

    def tabs(self) -> list[tk.Frame]:
        return list(self._pages)


class Panel(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.db = app.db
        self.title("QuietWords")
        self.configure(bg=t.BG)
        self.set_alpha(float(self.app.cfg.get("alpha", 0.9)))
        try:
            self.attributes("-topmost", False)
        except tk.TclError:
            pass
        self._restore_geometry()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self._sort_key = "term"
        self._sort_desc = False
        self._search_job = None
        self._preview_job = None
        self._words: list[Word] = []
        self._page = 0
        self._rank_snapshot = None
        self._library_dirty = True
        self._qr_images: list[tk.PhotoImage] = []
        self._build()
        self.bind("<Escape>", lambda _e: self.app.hide_all())
        self.bind("<Control-Tab>", lambda _e: self._cycle_tab(1))
        self.bind("<Control-Next>", lambda _e: self._cycle_tab(1))
        self.bind("<Control-Prior>", lambda _e: self._cycle_tab(-1))
        for idx in range(len(TAB_INDEX)):
            self.bind(f"<Alt-Key-{idx + 1}>", lambda _e, i=idx: self.notebook.select(i))
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)
        # Map the window before the (potentially slow) library refresh, so the
        # panel cannot end up as an unmapped 1x1 window behind the card.
        self.deiconify()
        self.update_idletasks()
        self.refresh()
        self.after(60, self._post)

    def _current_tab(self) -> int:
        try:
            return int(self.notebook.index(self.notebook.select()))
        except tk.TclError:
            return 0

    def current_tab_name(self) -> str:
        idx = self._current_tab()
        for name, i in TAB_INDEX.items():
            if i == idx:
                return name
        return "overview"

    def _on_tab_changed(self, _event=None) -> None:
        tab = self._current_tab()
        if tab == 1:
            self._reload_library()
        elif tab == TAB_INDEX["help"]:
            self._refresh_help()

    def _cycle_tab(self, step: int) -> None:
        try:
            current = self.notebook.index(self.notebook.select())
        except tk.TclError:
            current = 0
        self.notebook.select((current + step) % len(TAB_INDEX))

    def _restore_geometry(self) -> None:
        """Restore last panel geometry, but never off-screen."""
        import re

        w, h = t.px(980), t.px(720)
        x, y = winutil.centre_on_screen(w, h)
        saved = (self.app.cfg.get("panel_geometry") or "").strip()
        match = re.match(r"^(\d+)x(\d+)([+-]\d+)([+-]\d+)$", saved)
        if match:
            x = int(match.group(3))
            y = int(match.group(4))
            w = max(t.px(880), int(match.group(1)))
            h = max(t.px(600), int(match.group(2)))
        left, top, right, bottom = winutil.monitor_work_area(x + w // 2, y + h // 2)
        max_w, max_h = right - left - t.px(16), bottom - top - t.px(48)
        self.minsize(min(t.px(880), max_w), min(t.px(600), max_h))
        w, h = min(w, max_w), min(h, max_h)
        x = max(left, min(x, right - w - t.px(16)))
        y = max(top, min(y, bottom - h - t.px(48)))
        self.geometry(f"{w}x{h}+{x}+{y}")

    def set_alpha(self, alpha: float) -> None:
        try:
            self.attributes("-alpha", max(0.3, min(1.0, float(alpha))))
        except tk.TclError:
            pass

    def _post(self) -> None:
        if self.state() == "withdrawn":
            return
        try:
            self.update_idletasks()
            winutil.set_dark_titlebar(self.winfo_id(), t.MODE == "dark")
        except Exception:
            pass
        self.app.log.info("panel %s", self.winfo_geometry())
        try:
            # The card may have been withdrawn before this Toplevel was mapped;
            # make sure the panel itself is definitely mapped and in front once.
            self.deiconify()
            winutil.force_foreground(self.winfo_id())
            self.lift()
            self.focus_force()
            self.attributes("-topmost", False)
        except tk.TclError:
            pass

    # ------------------------------------------------------------ build
    def _build(self) -> None:
        header = tk.Frame(self, bg=t.BG)
        header.pack(fill="x", padx=t.px(26), pady=(t.px(18), t.px(12)))
        left = tk.Frame(header, bg=t.BG)
        left.pack(side="left")
        tk.Label(left, text="QuietWords", bg=t.BG, fg=t.FG,
                 font=t.f_serif(19, "bold")).pack(anchor="w")
        tk.Label(left, text=f"{AUTHOR} · v{VERSION} · {DATE}", bg=t.BG,
                 fg=t.DIM, font=t.f_ui(8)).pack(anchor="w")

        right = tk.Frame(header, bg=t.BG)
        right.pack(side="right")
        t.Btn(right, "隐藏  Esc", self.app.hide_all, bg=t.SURFACE,
              fg=t.DIM, hover_bg=t.SURFACE_3, hover_fg=t.FG,
              font=t.f_ui(9)).pack(side="right", padx=(t.px(8), 0))
        self.round_btn = t.Btn(right, "开始一轮", self._start_round,
                               bg=t.ACCENT_SOFT, fg=t.ACCENT_FG,
                               hover_bg=t.mix(t.ACCENT_SOFT, t.ACCENT, 0.22),
                               hover_fg=t.ACCENT_FG, font=t.f_ui(9, "bold"),
                               padx=16, pady=7)
        self.round_btn.pack(side="right")
        self.book_btn = t.Btn(right, "", self._choose_book, bg=t.SURFACE_2,
                              fg=t.SOFT, hover_bg=t.SURFACE_3,
                              font=t.f_ui(9, "bold"), padx=14, pady=7)
        self.book_btn.pack(side="right", padx=t.px(10))

        t.hline(self, t.BORDER, padx=t.px(26))

        self.notebook = TabBar(self)
        self.notebook.pack(fill="both", expand=True, padx=t.px(18),
                           pady=(t.px(8), t.px(12)))
        self.tab_overview = self.notebook.add("概览")
        self.tab_library = self.notebook.add("词库")
        self.tab_settings = self.notebook.add("设置")
        self.tab_help = self.notebook.add("帮助")
        self.tab_support = self.notebook.add("支持")
        self._build_overview()
        self._build_library()
        self._build_settings()
        self._build_help()
        self._build_support()

    # ------------------------------------------------------------ overview
    def _build_overview(self) -> None:
        page = tk.Frame(self.tab_overview, bg=t.BG)
        page.pack(fill="both", expand=True, padx=t.px(10), pady=t.px(14))

        tiles = tk.Frame(page, bg=t.BG)
        tiles.pack(fill="x")
        self.tiles: dict[str, tk.Label] = {}
        specs = [
            ("total", "词库总数", t.ACCENT),
            ("learned", "已背", t.OK),
            ("new", "未背", t.GOLD),
            ("today", "今日复习", t.FG),
        ]
        for i, (key, label, color) in enumerate(specs):
            outer = tk.Frame(tiles, bg=t.SURFACE, highlightthickness=1,
                             highlightbackground=t.BORDER)
            outer.grid(row=0, column=i, sticky="nsew", padx=(0, t.px(10)))
            tiles.grid_columnconfigure(i, weight=1, uniform="tile")
            bar = tk.Frame(outer, bg=color, height=t.px(2))
            bar.pack(fill="x")
            inner = tk.Frame(outer, bg=t.SURFACE)
            inner.pack(fill="both", expand=True, padx=t.px(16), pady=t.px(10))
            value = tk.Label(inner, text="0", bg=t.SURFACE, fg=t.FG,
                             font=t.f_serif(25, "bold"), anchor="w")
            value.pack(anchor="w")
            tk.Label(inner, text=label, bg=t.SURFACE, fg=t.DIM,
                     font=t.f_ui(8)).pack(anchor="w", pady=(t.px(2), 0))
            self.tiles[key] = value

        progress = tk.Frame(page, bg=t.BG)
        progress.pack(fill="x", pady=(t.px(18), 0))
        line = tk.Frame(progress, bg=t.BG)
        line.pack(fill="x")
        self.progress_text = tk.Label(
            line, text="已背进度", bg=t.BG, fg=t.DIM, font=t.f_ui(9)
        )
        self.progress_text.pack(side="left")
        self.progress_pct = tk.Label(
            line, text="0%", bg=t.BG, fg=t.SOFT, font=t.f_ui(9, "bold")
        )
        self.progress_pct.pack(side="right")
        self.progress_canvas = tk.Canvas(
            progress, bg=t.BG, height=t.px(9), bd=0, highlightthickness=0
        )
        self.progress_canvas.pack(fill="x", pady=(t.px(7), 0))
        self.progress_canvas.bind("<Configure>", lambda _e: self._draw_progress())

        bottom = tk.Frame(page, bg=t.BG)
        bottom.pack(fill="both", expand=True, pady=(t.px(20), 0))

        chart_box = tk.Frame(bottom, bg=t.SURFACE, highlightthickness=1,
                             highlightbackground=t.BORDER)
        chart_box.pack(side="left", fill="both", expand=True, padx=(0, t.px(12)))
        chart_head = tk.Frame(chart_box, bg=t.SURFACE)
        chart_head.pack(fill="x", padx=t.px(18), pady=(t.px(14), t.px(4)))
        tk.Label(chart_head, text="近 7 天复习", bg=t.SURFACE, fg=t.FG,
                 font=t.f_ui(10, "bold")).pack(side="left")
        self.chart_accuracy = tk.Label(
            chart_head, text="", bg=t.SURFACE, fg=t.FAINT, font=t.f_ui(8)
        )
        self.chart_accuracy.pack(side="right")
        legend = tk.Frame(chart_box, bg=t.SURFACE)
        legend.pack(fill="x", padx=t.px(18))
        for color, text in ((t.OK, "记得"), (t.BAD, "模糊或忘了")):
            dot = tk.Canvas(legend, bg=t.SURFACE, width=t.px(7), height=t.px(7),
                            bd=0, highlightthickness=0)
            dot.create_oval(0, 0, t.px(6), t.px(6), fill=color, outline="")
            dot.pack(side="left", padx=(0, t.px(4)))
            tk.Label(legend, text=text, bg=t.SURFACE, fg=t.FAINT,
                     font=t.f_ui(8)).pack(side="left", padx=(0, t.px(12)))
        self.chart = tk.Canvas(
            chart_box, bg=t.SURFACE, bd=0, highlightthickness=0, height=t.px(185)
        )
        self.chart.pack(fill="both", expand=True, padx=t.px(10), pady=(t.px(4), t.px(10)))
        self.chart.bind("<Configure>", lambda _e: self._draw_chart())

        side = tk.Frame(bottom, bg=t.BG, width=t.px(270))
        side.pack(side="right", fill="y")
        side.pack_propagate(False)
        rank_box = tk.Frame(side, bg=t.SURFACE, highlightthickness=1,
                            highlightbackground=t.BORDER)
        rank_box.pack(fill="both", expand=True)
        tk.Label(rank_box, text="接下来复习", bg=t.SURFACE, fg=t.FG,
                 font=t.f_ui(10, "bold")).pack(anchor="w", padx=t.px(16),
                                               pady=(t.px(13), t.px(2)))
        self.rank_info = tk.Label(rank_box, bg=t.SURFACE, fg=t.DIM, font=t.f_ui(8))
        self.rank_info.pack(anchor="w", padx=t.px(16))
        actions = tk.Frame(rank_box, bg=t.SURFACE)
        actions.pack(side="bottom", fill="x", padx=t.px(16), pady=(0, t.px(12)))
        self.rank_frame = tk.Frame(rank_box, bg=t.SURFACE)
        self.rank_frame.pack(fill="both", expand=True, padx=t.px(16),
                             pady=(t.px(8), t.px(8)))
        self.due_btn = t.Btn(actions, "只复习到期", self._review_due,
              bg=t.ACCENT_SOFT, fg=t.ACCENT_FG,
              hover_bg=t.mix(t.ACCENT_SOFT, t.ACCENT, 0.22),
              font=t.f_ui(9, "bold"), padx=12)
        self.due_btn.pack(side="left")
        t.Btn(actions, "查看词库", lambda: self.select_tab("library"),
              bg=t.SURFACE_2, fg=t.SOFT, hover_bg=t.SURFACE_3,
              font=t.f_ui(9), padx=10).pack(side="left", padx=(t.px(6), 0))

    def _draw_progress(self) -> None:
        c = self.progress_canvas
        c.delete("all")
        w = c.winfo_width()
        h = c.winfo_height()
        if w <= 2:
            return
        stats = self.db.stats()
        c.create_rectangle(0, 0, w, h, fill=t.SURFACE_3, outline="")
        ratio = stats.learned_ratio
        if ratio > 0:
            c.create_rectangle(0, 0, max(2, w * ratio), h, fill=t.ACCENT, outline="")
        self.progress_pct.configure(text=f"{ratio * 100:.0f}%")
        self.progress_text.configure(
            text=f"已背进度   {stats.learned} / {stats.total}"
            + (f"   ·   今日新学 {stats.today_learned}" if stats.today_learned else "")
        )

    def _draw_chart(self) -> None:
        c = self.chart
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 40 or h < 40:
            return
        days = self.db.daily(7)
        pad_l, pad_r, pad_t, pad_b = t.px(8), t.px(8), t.px(22), t.px(24)
        plot_w = w - pad_l - pad_r
        plot_h = h - pad_t - pad_b
        slot = plot_w / 7
        max_v = max((d["total"] for d in days), default=0)
        if max_v == 0:
            self.chart_accuracy.configure(text="")
            c.create_text(w / 2, h / 2 - t.px(6), text="还没有复习记录",
                          fill=t.FAINT, font=t.f_ui(9))
            c.create_text(w / 2, h / 2 + t.px(12),
                          text="学几张新词，然后开始复习", fill=t.BORDER,
                          font=t.f_ui(8))
            return
        step = max_v
        for i in range(3):
            y = pad_t + plot_h * i / 2
            c.create_line(pad_l, y, w - pad_r, y, fill=t.SURFACE_3)
        for i, day in enumerate(days):
            cx = pad_l + slot * i + slot / 2
            bar_w = min(t.px(28), slot * 0.42)
            total = day["total"]
            passed = day["passed"]
            failed = day["failed"]
            if total:
                full = max(t.px(3), plot_h * total / step)
                bottom = pad_t + plot_h
                fail_h = full * failed / total
                pass_h = full * passed / total
                if failed:
                    c.create_rectangle(cx - bar_w / 2, bottom - fail_h,
                                       cx + bar_w / 2, bottom,
                                       fill=t.BAD, outline="")
                if passed:
                    c.create_rectangle(cx - bar_w / 2, bottom - fail_h - pass_h,
                                       cx + bar_w / 2, bottom - fail_h,
                                       fill=t.OK, outline="")
                c.create_text(cx, bottom - full - t.px(9), text=str(total),
                              fill=t.SOFT, font=t.f_ui(8, "bold"))
            else:
                c.create_oval(cx - 1, pad_t + plot_h - 1, cx + 1, pad_t + plot_h + 1,
                              fill=t.BORDER, outline="")
            c.create_text(cx, h - pad_b + t.px(11), text=day["label"],
                          fill=t.DIM, font=t.f_ui(8))
        stats = self.db.stats()
        if stats.today_reviews:
            acc = stats.today_passes / stats.today_reviews
            self.chart_accuracy.configure(
                text=f"今日 {stats.today_reviews} 次 · 正确率 {acc * 100:.0f}%"
            )
        else:
            self.chart_accuracy.configure(text="今日还没有复习")

    def _draw_rank(self) -> None:
        for w in self.rank_frame.winfo_children():
            w.destroy()
        rows = self.db.upcoming(4)
        due = self.db.due_count()
        self._rank_snapshot = (datetime.now().date(), due)
        self.rank_info.configure(text=f"已到期 {due} 个  ·  按时间排序")
        self.due_btn.set_enabled(due > 0 and self.app.round is None)
        if not rows:
            tk.Label(self.rank_frame, text="学完第一张卡后，这里会显示计划", bg=t.SURFACE,
                     fg=t.FAINT, font=t.f_ui(9)).pack(anchor="w", pady=t.px(6))
            return
        now = time.time()
        for row in rows:
            line = tk.Frame(self.rank_frame, bg=t.SURFACE)
            line.pack(fill="x", pady=t.px(2))
            due = row["next_due_at"]
            soon = due is None or float(due) <= now
            tk.Label(line, text=self._due_label(0 if due is None else float(due) - now),
                     bg=t.SURFACE, fg=t.GOLD if soon else t.FAINT,
                     font=t.f_ui(8)).pack(side="right")
            term = row["term"]
            word = tk.Label(line, text=term, bg=t.SURFACE, fg=t.SOFT,
                            font=t.f_serif(10), anchor="w")
            word.pack(side="left", fill="x", expand=True)
            t.Tooltip(word, term)

    def refresh_deadlines(self) -> None:
        """Update a panel left open across a deadline without raising it."""
        snapshot = (datetime.now().date(), self.db.due_count())
        if snapshot != self._rank_snapshot:
            self._draw_progress()
            self._draw_chart()
            self.tiles["today"].configure(text=str(self.db.stats().today_reviews))
            if self._current_tab() == 1 and self.filter.get() == "due":
                self._reload_library()
        self._draw_rank()

    def _review_due(self) -> None:
        if self.app.round is None and self.db.due_count():
            self.app.start_round(review_only=True)
            self.close(expand=True)

    @staticmethod
    def _due_label(seconds: float) -> str:
        if seconds <= 0:
            return "到期"
        if seconds < 3600:
            return f"{math.ceil(seconds / 60)} 分钟后"
        if seconds < 86400:
            return f"{math.ceil(seconds / 3600)} 小时后"
        return f"{math.ceil(seconds / 86400)} 天后"

    # ------------------------------------------------------------ library
    def _build_library(self) -> None:
        page = tk.Frame(self.tab_library, bg=t.BG)
        page.pack(fill="both", expand=True, padx=t.px(10), pady=t.px(14))

        bar = tk.Frame(page, bg=t.BG)
        bar.pack(fill="x")
        self.search = t.entry(bar, width=22, font=t.f_ui(9))
        self.search.pack(side="left", ipady=t.px(4))
        self._ph_active = True
        self.search.configure(fg=t.FAINT)
        self.search.insert(0, "搜索单词 / 释义")
        self.search.bind("<FocusIn>", self._search_focus_in)
        self.search.bind("<FocusOut>", self._search_focus_out)
        self.search.bind("<KeyRelease>", self._on_search)
        self.search.bind("<Escape>", lambda _e: self._clear_search())
        self.filter = t.Segmented(
            bar,
            [("all", "全部"), ("new", "未背"), ("learned", "已背"), ("due", "到期")],
            command=lambda _k: self._reload_library(),
            bg=t.BG, font=t.f_ui(9), padx=10, pady=4,
        )
        self.filter.pack(side="left", padx=t.px(10))

        t.Btn(bar, "导出", self._export, bg=t.SURFACE_2, fg=t.DIM,
              hover_bg=t.SURFACE_3, hover_fg=t.FG, font=t.f_ui(9),
              padx=10, pady=4).pack(side="right", padx=(t.px(6), 0))
        t.Btn(bar, "导入", self._open_import, bg=t.SURFACE_2, fg=t.SOFT,
              hover_bg=t.SURFACE_3, hover_fg=t.FG, font=t.f_ui(9),
              padx=10, pady=4).pack(side="right", padx=(t.px(6), 0))
        t.Btn(bar, "批量添加", self._open_bulk, bg=t.SURFACE_2, fg=t.SOFT,
              hover_bg=t.SURFACE_3, hover_fg=t.FG, font=t.f_ui(9),
              padx=10, pady=4).pack(side="right", padx=(t.px(6), 0))
        t.Btn(bar, "新增单词", lambda: self._open_edit(None), bg=t.ACCENT_SOFT,
              fg=t.ACCENT_FG, hover_bg=t.mix(t.ACCENT_SOFT, t.ACCENT, 0.22),
              hover_fg=t.ACCENT_FG, font=t.f_ui(9, "bold"), padx=12,
              pady=4).pack(side="right")

        table = tk.Frame(page, bg=t.SURFACE, highlightthickness=1,
                         highlightbackground=t.BORDER)
        cols = ("term", "phonetic", "meaning", "status", "review", "weight", "next")
        self.tree = ttk.Treeview(table, columns=cols, show="headings",
                                 selectmode="extended")
        headings = {
            "term": "单词", "phonetic": "音标", "meaning": "释义",
            "status": "状态", "review": "复习 通过/失败", "weight": "权重",
            "next": "下次复习",
        }
        widths = {"term": 144, "phonetic": 130, "meaning": 230, "status": 55,
                  "review": 98, "weight": 53, "next": 103}
        for col in cols:
            self.tree.heading(
                col, text=headings[col],
                anchor="e" if col in ("review", "weight") else "w",
                command=lambda c=col: self._sort_by(c),
            )
            anchor = "e" if col in ("review", "weight") else "w"
            self.tree.column(col, width=t.px(widths[col]), anchor=anchor,
                             stretch=col == "meaning")
        self.tree.tag_configure("new", foreground=t.DIM)
        self.tree.tag_configure("learned", foreground=t.SOFT)
        self.tree.tag_configure("hot", foreground=t.SOFT)
        bar2 = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        bar2.pack(side="right", fill="y", padx=(0, t.px(1)), pady=t.px(1))
        self.tree.pack(side="left", fill="both", expand=True, padx=(t.px(1), 0),
                       pady=t.px(1))
        self.tree.configure(yscrollcommand=bar2.set)
        self.tree.bind("<Double-1>", self._on_tree_double)
        self.tree.bind("<Button-3>", self._on_tree_menu)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._update_library_footer())

        self._menu = tk.Menu(self, tearoff=0, bg=t.SURFACE_2, fg=t.SOFT,
                             activebackground=t.SURFACE_3, activeforeground=t.FG,
                             bd=0, font=t.f_ui(9))
        self._menu.add_command(label="编辑", command=self._edit_selected)
        self._menu.add_command(label="标记为已背", command=lambda: self._mark(True))
        self._menu.add_command(label="标记为未背", command=lambda: self._mark(False))
        self._menu.add_separator()
        self._menu.add_command(label="重置该词复习进度", command=self._reset_selected_progress)
        self._menu.add_command(label="删除", command=self._delete_selected)

        footer = tk.Frame(page, bg=t.BG)
        footer.pack(side="bottom", fill="x", pady=(t.px(8), 0))
        table.pack(fill="both", expand=True, pady=(t.px(12), 0))
        self.page_back = t.Btn(footer, "上一页", lambda: self._turn_page(-1),
                               bg=t.SURFACE_2, font=t.f_ui(8), padx=8, pady=4)
        self.page_back.pack(side="left", padx=(0, t.px(5)))
        self.page_next = t.Btn(footer, "下一页", lambda: self._turn_page(1),
                               bg=t.SURFACE_2, font=t.f_ui(8), padx=8, pady=4)
        self.page_next.pack(side="left", padx=(0, t.px(10)))
        self.lib_count = tk.Label(footer, text="", bg=t.BG, fg=t.FAINT,
                                  font=t.f_ui(9))
        self.lib_count.pack(side="left")
        self.lib_status = tk.Label(footer, text="", bg=t.BG, fg=t.DIM,
                                   font=t.f_ui(9))
        self.lib_status.pack(side="left", padx=(t.px(14), 0))
        t.Btn(footer, "删除", self._delete_selected, bg=t.BAD_SOFT, fg=t.BAD,
              hover_bg=t.mix(t.BAD_SOFT, t.BAD, 0.18), hover_fg=t.BAD,
              font=t.f_ui(9), padx=12, pady=4).pack(side="right")
        t.Btn(footer, "编辑", self._edit_selected, bg=t.SURFACE_2, fg=t.SOFT,
              hover_bg=t.SURFACE_3, hover_fg=t.FG, font=t.f_ui(9),
              padx=12, pady=4).pack(side="right", padx=(0, t.px(6)))

    def _search_focus_in(self, _e=None) -> None:
        if self._ph_active:
            self.search.delete(0, "end")
            self.search.configure(fg=t.FG)
            self._ph_active = False

    def _search_focus_out(self, _e=None) -> None:
        if not self.search.get().strip():
            self._ph_active = True
            self.search.configure(fg=t.FAINT)
            self.search.delete(0, "end")
            self.search.insert(0, "搜索单词 / 释义")
            self.after(10, self._reload_library)

    def _search_text(self) -> str:
        return "" if self._ph_active else self.search.get().strip()

    def _on_search(self, _e=None) -> None:
        if self._search_job:
            self.after_cancel(self._search_job)
        self._search_job = self.after(220, self._reload_library)

    def _clear_search(self) -> None:
        self._ph_active = False
        self.search.delete(0, "end")
        self.search.configure(fg=t.FG)
        self._reload_library()

    def _sort_by(self, col: str) -> None:
        if self._sort_key == col:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_key = col
            self._sort_desc = col in ("review", "weight", "last")
        self._page = 0
        self._fill_tree()

    def _turn_page(self, delta: int) -> None:
        self._page += delta
        self._fill_tree()

    def _reload_library(self) -> None:
        self._search_job = None
        self._library_dirty = False
        selected = self.filter.get() or "all"
        query = (self.db.book, self._search_text(), selected)
        if query != getattr(self, "_library_query", None):
            self._page = 0
        self._library_query = query
        self._words = self.db.list_words(query[1], selected)
        self._fill_tree()

    def _fill_tree(self) -> None:
        key = self._sort_key
        reverse = self._sort_desc

        def sort_key(w: Word):
            if key in ("review", "weight"):
                return w.weight if key == "weight" else w.review_count
            if key == "next":
                return w.next_due_at if w.next_due_at is not None else float("inf")
            if key == "status":
                return (w.learned, w.term.lower())
            return getattr(w, key, "").lower()

        rows = sorted(self._words, key=sort_key, reverse=reverse)
        self.tree.delete(*self.tree.get_children())
        self._page = max(0, min(self._page, (len(rows) - 1) // MAX_TREE_ROWS))
        offset = self._page * MAX_TREE_ROWS
        for w in rows[offset:offset + MAX_TREE_ROWS]:
            review = f"{w.pass_count} / {w.fail_count}" if w.review_count else "—"
            tags = ("learned",) if w.learned else ("new",)
            if w.learned and w.weight >= 2.0:
                tags = ("hot",)
            self.tree.insert(
                "", "end", iid=str(w.id),
                values=(w.term, w.phonetic or "—", w.meaning, w.status_text,
                        review, f"{w.weight:.2f}", _fmt_last(w.next_due_at)),
                tags=tags,
            )
        self.tree.yview_moveto(0)
        self._update_library_footer()

    def _update_library_footer(self) -> None:
        matched = len(self._words)
        sel = len(self.tree.selection())
        pages = max(1, math.ceil(matched / MAX_TREE_ROWS))
        self.page_back.set_enabled(self._page > 0)
        self.page_next.set_enabled(self._page + 1 < pages)
        text = f"{self._page + 1} / {pages} 页  ·  共 {matched} 个"
        if sel:
            text += f" · 选中 {sel} 个"
        self.lib_count.configure(text=text)

    def _set_status(self, text: str, color: str | None = None) -> None:
        self.lib_status.configure(text=text, fg=color or t.DIM)

    def _selected_ids(self) -> list[int]:
        return [int(i) for i in self.tree.selection()]

    def _on_tree_double(self, event) -> None:
        row = self.tree.identify_row(event.y)
        if row:
            self.tree.selection_set(row)
            self._open_edit(self.db.get(int(row)))

    def _on_tree_menu(self, event) -> None:
        row = self.tree.identify_row(event.y)
        if row:
            if row not in self.tree.selection():
                self.tree.selection_set(row)
            self._menu.tk_popup(event.x_root, event.y_root)

    def _edit_selected(self) -> None:
        ids = self._selected_ids()
        if not ids:
            self._set_status("先选择一个单词", t.GOLD)
            return
        self._open_edit(self.db.get(ids[0]))

    def _delete_selected(self) -> None:
        ids = self._selected_ids()
        if not ids:
            self._set_status("先选择要删除的单词", t.GOLD)
            return
        if not messagebox.askyesno(
            "删除单词", f"确定从所有词库删除选中的 {len(ids)} 个单词吗？\n复习记录也会一并删除。",
            parent=self,
        ):
            return
        self.db.delete_words(ids)
        self.app.remove_from_round(ids)
        self._set_status(f"已删除 {len(ids)} 个单词")
        self.refresh()

    def _mark(self, learned: bool) -> None:
        selected = set(self._selected_ids())
        ids = [w.id for w in self._words if w.id in selected and
               (w.learned != learned or (not learned and w.next_due_at is not None))]
        for wid in ids:
            if learned:
                self.db.mark_learned(wid)
            else:
                self.db.mark_unlearned(wid)
        if ids:
            self.app.remove_from_round(ids)
            self._set_status(f"已标记 {len(ids)} 个单词为{'已背' if learned else '未背'}")
        self.refresh()

    def _reset_selected_progress(self) -> None:
        ids = self._selected_ids()
        if not ids:
            return
        self.db.reset_word_progress(ids)
        self.app.remove_from_round(ids)
        self._set_status(f"已重置 {len(ids)} 个单词的复习进度")
        self.refresh()

    def _open_edit(self, word: Word | None) -> None:
        WordDialog(self, self.db, word, on_saved=self._after_edit)

    def _after_edit(self, message: str) -> None:
        self._set_status(message)
        self.refresh()

    def _open_bulk(self) -> None:
        BulkDialog(self, self.db, on_done=self._after_import)

    def _open_import(self) -> None:
        path = filedialog.askopenfilename(
            parent=self, title="选择词表文件",
            filetypes=[("词表文件", "*.txt *.tsv *.csv"), ("所有文件", "*.*")],
        )
        if not path:
            return
        try:
            report = parse_file(path)
        except Exception as exc:
            self._set_status(f"读取失败：{exc}", t.BAD)
            return
        self._after_import(report, Path(path).name)

    def _after_import(self, report: ParseReport, source: str = "") -> None:
        added, dupes, failed = add_rows(self.db, report.rows)
        bits = [f"新增 {added}"]
        if dupes:
            bits.append(f"跳过重复 {dupes}")
        if failed:
            bits.append(f"无效 {failed}")
        if report.errors:
            bits.append(f"格式错误 {len(report.errors)}")
        color = t.OK if added else t.GOLD
        self._set_status(" · ".join(bits) + (f"  （{source}）" if source else ""), color)
        self.refresh()

    def _export(self) -> None:
        path = filedialog.asksaveasfilename(
            parent=self, title="导出词库", defaultextension=".csv",
            initialfile=f"quietwords_{datetime.now():%Y%m%d}.csv",
            filetypes=[("CSV", "*.csv")],
        )
        if not path:
            return
        rows = self.db.export_rows()
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(["单词", "音标", "释义", "例句", "标签", "状态",
                                 "通过", "失败", "权重", "出现次数", "已背时间"])
                writer.writerows(rows)
            self._set_status(f"已导出 {len(rows)} 个单词", t.OK)
        except OSError as exc:
            self._set_status(f"导出失败：{exc}", t.BAD)

    def _start_round(self) -> None:
        self.app.start_round()
        self.close(expand=True)

    def _end_round(self) -> None:
        self.app.end_round()
        self.close()

    # ------------------------------------------------------------ settings
    def _build_settings(self) -> None:
        # The page is taller than the panel at 125%+ scaling; without a scroll
        # area pack silently drops the last rows (pack gives them no space).
        canvas = tk.Canvas(self.tab_settings, bg=t.BG, bd=0,
                           highlightthickness=0)
        bar = ttk.Scrollbar(self.tab_settings, orient="vertical",
                            command=canvas.yview)
        canvas.configure(yscrollcommand=bar.set)
        canvas.pack(side="left", fill="both", expand=True,
                    padx=t.px(12), pady=t.px(14))
        page = tk.Frame(canvas, bg=t.BG)
        window = canvas.create_window((0, 0), window=page, anchor="nw")

        def refit(_event=None) -> None:
            canvas.configure(scrollregion=canvas.bbox("all"))
            overflow = page.winfo_reqheight() > canvas.winfo_height()
            if overflow and not bar.winfo_ismapped():
                bar.pack(side="right", fill="y", pady=t.px(14), before=canvas)
            elif not overflow and bar.winfo_ismapped():
                bar.pack_forget()

        def on_canvas(event) -> None:
            canvas.itemconfigure(window, width=event.width)
            refit()

        def on_wheel(event) -> None:
            try:
                if not canvas.winfo_ismapped():
                    return
                px, py = self.winfo_pointerxy()
                x0, y0 = canvas.winfo_rootx(), canvas.winfo_rooty()
                if not (x0 <= px < x0 + canvas.winfo_width()
                        and y0 <= py < y0 + canvas.winfo_height()):
                    return
                canvas.yview_scroll(int(-event.delta / 120), "units")
            except tk.TclError:
                pass

        page.bind("<Configure>", refit)
        canvas.bind("<Configure>", on_canvas)
        self.bind("<MouseWheel>", on_wheel, add="+")

        left = tk.Frame(page, bg=t.BG)
        left.pack(side="left", fill="both", expand=True, padx=(0, t.px(20)))
        right = tk.Frame(page, bg=t.BG)
        right.pack(side="right", fill="both", expand=True)

        def group(parent, title: str) -> tk.Frame:
            tk.Label(parent, text=title, bg=t.BG, fg=t.FAINT,
                     font=t.f_ui(8, "bold")).pack(anchor="w", pady=(t.px(4), t.px(6)))
            box = tk.Frame(parent, bg=t.SURFACE, highlightthickness=1,
                           highlightbackground=t.BORDER)
            box.pack(fill="x", pady=(0, t.px(14)))
            return box

        def row(parent, label: str, hint: str = "") -> tk.Frame:
            r = tk.Frame(parent, bg=t.SURFACE)
            r.pack(fill="x", padx=t.px(16), pady=t.px(9))
            text = tk.Frame(r, bg=t.SURFACE)
            text.pack(side="left")
            tk.Label(text, text=label, bg=t.SURFACE, fg=t.SOFT,
                     font=t.f_ui(9)).pack(anchor="w")
            if hint:
                tk.Label(text, text=hint, bg=t.SURFACE, fg=t.FAINT,
                         font=t.f_ui(8)).pack(anchor="w")
            holder = tk.Frame(r, bg=t.SURFACE)
            holder.pack(side="right")
            return holder

        box = group(left, "本轮")
        holder = row(box, "每轮新增", "建议张数 = 到期复习 + 这个数")
        self.round_seg = t.Segmented(
            holder, [(5, "5"), (10, "10"), (20, "20"), (30, "30")],
            command=self._on_round_size, bg=t.SURFACE, font=t.f_ui(8),
            padx=8, pady=3,
        )
        self.round_seg.pack()

        holder = row(box, "每日新词上限", "到顶后只出复习；不限 = 0")
        self.daily_seg = t.Segmented(
            holder, [(0, "不限"), (20, "20"), (40, "40"), (80, "80")],
            command=self._on_daily_new, bg=t.SURFACE, font=t.f_ui(8),
            padx=8, pady=3,
        )
        self.daily_seg.pack()

        box = group(left, "外观")
        holder = row(box, "主题", "亮色适合白天，暗色更不显眼")
        self.theme_seg = t.Segmented(
            holder, [("dark", "暗色"), ("light", "亮色")],
            command=self._on_theme, bg=t.SURFACE, font=t.f_ui(8),
            padx=8, pady=3,
        )
        self.theme_seg.pack()

        holder = row(box, "窗口透明度", "最低 30%，让卡片更融进桌面")
        self.alpha_seg = t.Segmented(
            holder,
            [(0.3, "30%"), (0.5, "50%"), (0.7, "70%"),
             (0.8, "80%"), (0.9, "90%"), (1.0, "100%")],
            command=self._on_alpha, bg=t.SURFACE, font=t.f_ui(8),
            padx=7, pady=3,
        )
        self.alpha_seg.pack()

        holder = row(box, "卡片缩放", "最低 80%，保证排版完整；只缩放卡片")
        self.card_scale_seg = t.Segmented(
            holder,
            [(0.8, "80%"), (0.9, "90%"), (1.0, "100%"),
             (1.1, "110%"), (1.2, "120%")],
            command=self._on_card_scale, bg=t.SURFACE, font=t.f_ui(8),
            padx=7, pady=3,
        )
        self.card_scale_seg.pack()

        holder = row(box, "自动隐藏", "闲置一段时间后收起卡片")
        self.hide_seg = t.Segmented(
            holder,
            [(0, "关闭"), (30, "30 秒"), (60, "1 分钟"), (180, "3 分钟")],
            command=self._on_auto_hide, bg=t.SURFACE, font=t.f_ui(8),
            padx=8, pady=3,
        )
        self.hide_seg.pack()

        self.top_toggle = self._toggle_row(
            box, "始终置顶", "不被其他窗口盖住",
            bool(self.app.cfg.get("topmost")), self._on_topmost,
        )
        self.gloss_toggle = self._toggle_row(
            box, "音标后显示谐音", "按音节近似读音，点击谐音可修改",
            bool(self.app.show_gloss), self._on_gloss,
        )
        self.brief_toggle = self._toggle_row(
            box, "简报模式", "不靠边时收成一行单词，鼠标移上去展开卡片",
            bool(self.app.brief), self._on_brief,
        )

        holder = row(box, "靠边隐藏", "拖到屏幕边缘自动收起，悬停展开")
        self.dock_label = tk.Label(holder, text="未启用", bg=t.SURFACE,
                                   fg=t.DIM, font=t.f_ui(8))
        self.dock_label.pack(side="left", padx=(0, t.px(8)))
        self.undock_btn = t.Btn(
            holder, "取消靠边", self._undock, bg=t.SURFACE_2, fg=t.DIM,
            hover_bg=t.SURFACE_3, hover_fg=t.FG, font=t.f_ui(8),
            padx=10, pady=3,
        )
        self.undock_btn.pack(side="right")
        self.dock_btn = t.Btn(
            holder, "靠边", self._dock_now, bg=t.ACCENT_SOFT, fg=t.ACCENT_FG,
            hover_bg=t.mix(t.ACCENT_SOFT, t.ACCENT, 0.22), font=t.f_ui(8),
            padx=10, pady=3,
        )
        self.dock_btn.pack(side="right", padx=(0, t.px(6)))

        box = group(right, "全局热键")
        self.preset_seg = t.Segmented(
            box,
            [(k, PRESET_LABELS[k]) for k in ("off", "default", "safe")],
            command=self._on_preset, bg=t.SURFACE, font=t.f_ui(8),
            padx=8, pady=3,
        )
        self.preset_seg.pack(anchor="w", padx=t.px(16), pady=(t.px(10), t.px(6)))
        self.hotkey_frame = tk.Frame(box, bg=t.SURFACE)
        self.hotkey_frame.pack(fill="x", padx=t.px(16), pady=(0, t.px(10)))
        tk.Label(box, text="选择组合即可开启。与其他软件冲突时可切换到「避让组合」。",
                 bg=t.SURFACE, fg=t.FAINT, font=t.f_ui(8),
                 wraplength=t.px(360), justify="left").pack(
            anchor="w", padx=t.px(16), pady=(0, t.px(12)))

        box = group(right, "启动与数据")
        self.auto_toggle = self._toggle_row(
            box, "开机自动启动", "以无窗口方式静默运行",
            winutil.get_autostart(), self._on_autostart,
        )
        holder = row(box, "数据目录", "")
        t.Btn(holder, "打开", self._open_data_dir, bg=t.SURFACE_2, fg=t.DIM,
              hover_bg=t.SURFACE_3, hover_fg=t.FG, font=t.f_ui(8),
              padx=10, pady=3).pack(side="right")
        holder = row(box, "内置词库", "切换学习范围，补回删掉的词")
        t.Btn(holder, "选择词库", self._choose_book, bg=t.SURFACE_2, fg=t.DIM,
              hover_bg=t.SURFACE_3, hover_fg=t.FG, font=t.f_ui(8),
              padx=10, pady=3).pack(side="right")
        holder = row(box, "清空复习进度", "保留单词，重置所有统计")
        t.Btn(holder, "重置", self._reset_all, bg=t.BAD_SOFT, fg=t.BAD,
              hover_bg=t.mix(t.BAD_SOFT, t.BAD, 0.18), font=t.f_ui(8),
              padx=10, pady=3).pack(side="right")
        holder = row(box, "重头来过", "记录与自建词全清，先自动备份")
        t.Btn(holder, "重置", self._factory_reset, bg=t.BAD_SOFT, fg=t.BAD,
              hover_bg=t.mix(t.BAD_SOFT, t.BAD, 0.18), font=t.f_ui(8),
              padx=10, pady=3).pack(side="right")
        holder = row(box, "恢复本地备份", "用快照覆盖当前进度与设置")
        self.restore_btn = t.Btn(
            holder, "选择备份", self._restore_backup, bg=t.SURFACE_2, fg=t.DIM,
            hover_bg=t.SURFACE_3, hover_fg=t.FG, font=t.f_ui(8),
            padx=10, pady=3, tooltip="需要先有一份备份",
        )
        self.restore_btn.pack(side="right")
        holder = row(box, "退出程序", "学习记录会自动保存")
        t.Btn(holder, "退出", self._quit, bg=t.SURFACE_2, fg=t.DIM,
              hover_bg=t.SURFACE_3, hover_fg=t.FG, font=t.f_ui(8),
              padx=10, pady=3).pack(side="right")

        tk.Label(left, text="所有数据仅保存在本机 data 目录，不联网。",
                 bg=t.BG, fg=t.FAINT, font=t.f_ui(8)).pack(anchor="w", pady=(0, t.px(6)))

    def _toggle_row(self, box: tk.Frame, label: str, hint: str,
                    value: bool, command) -> t.Toggle:
        r = tk.Frame(box, bg=t.SURFACE)
        r.pack(fill="x", padx=t.px(16), pady=t.px(9))
        text = tk.Frame(r, bg=t.SURFACE)
        text.pack(side="left")
        tk.Label(text, text=label, bg=t.SURFACE, fg=t.SOFT,
                 font=t.f_ui(9)).pack(anchor="w")
        if hint:
            tk.Label(text, text=hint, bg=t.SURFACE, fg=t.FAINT,
                     font=t.f_ui(8)).pack(anchor="w")
        toggle = t.Toggle(r, value, command=command, bg=t.SURFACE)
        toggle.pack(side="right")
        return toggle

    def _refresh_hotkeys(self) -> None:
        for w in self.hotkey_frame.winfo_children():
            w.destroy()
        preset = self.app.cfg.get("hotkey_preset") or "off"
        bindings = PRESETS.get(preset, {})
        status = self.app.hotkey_status()
        if not bindings:
            tk.Label(self.hotkey_frame, text="已关闭。隐藏后点击托盘图标即可唤回。",
                     bg=t.SURFACE, fg=t.FAINT, font=t.f_ui(8)).pack(anchor="w")
            return
        for action, combo in bindings.items():
            line = tk.Frame(self.hotkey_frame, bg=t.SURFACE)
            line.pack(fill="x", pady=t.px(2))
            ok = status.get(action, False)
            dot = tk.Canvas(line, bg=t.SURFACE, width=t.px(7), height=t.px(7),
                            bd=0, highlightthickness=0)
            dot.create_oval(0, 0, t.px(6), t.px(6),
                            fill=t.OK if ok else t.BAD, outline="")
            dot.pack(side="left", padx=(0, t.px(7)))
            tk.Label(line, text=ACTION_LABELS.get(action, action), bg=t.SURFACE,
                     fg=t.DIM, font=t.f_ui(8)).pack(side="left")
            tk.Label(line, text=combo, bg=t.SURFACE,
                     fg=t.SOFT if ok else t.BAD,
                     font=t.f_mono(8)).pack(side="right")

    def _on_theme(self, value) -> None:
        # Switching rebuilds this panel, so let the app loop do it.
        self.app.root.after(10, lambda: self.app.set_theme(value))

    def _on_round_size(self, value) -> None:
        self.app.cfg.set("round_size", int(value))

    def _on_daily_new(self, value) -> None:
        self.app.cfg.set("daily_new", int(value))

    def _on_alpha(self, value) -> None:
        self.app.set_alpha(float(value))

    def _on_card_scale(self, value) -> None:
        self.app.set_card_scale(float(value))

    def _on_auto_hide(self, value) -> None:
        self.app.cfg.set("auto_hide", int(value))

    def _on_topmost(self, value: bool) -> None:
        self.app.set_topmost(value)

    def _on_gloss(self, value: bool) -> None:
        self.app.set_gloss(bool(value))

    def _on_brief(self, value: bool) -> None:
        self.app.toggle_brief(force=bool(value))

    def _on_preset(self, value) -> None:
        self.app.apply_hotkey_preset(value)
        self._refresh_hotkeys()
        self._refresh_help()

    def _on_autostart(self, value: bool) -> None:
        ok = self.app.set_autostart(bool(value))
        if not ok:
            self.auto_toggle.set(not value)
            messagebox.showerror("设置失败", "无法写入开机启动项。", parent=self)

    def _open_data_dir(self) -> None:
        winutil.open_folder(self.app.data_dir)

    def _undock(self) -> None:
        self.app.undock(show_card=False)
        self.refresh()

    def _dock_now(self) -> None:
        if self.app.dock_to_nearest():
            self.close()

    def _choose_book(self) -> None:
        BookDialog(self)
    def _quit(self) -> None:
        if messagebox.askyesno(
            "退出 QuietWords",
            "退出程序？\n学习记录和设置会自动保存。",
            parent=self,
        ):
            self.app.quit_app()

    def _reset_all(self) -> None:
        if not messagebox.askyesno(
            "重置复习进度",
            "将清空所有复习记录、已背状态和抽取权重，单词本身保留。\n确定继续吗？",
            parent=self,
        ):
            return
        self.db.reset_progress()
        self.app.discard_round()
        self.refresh()

    def _factory_reset(self) -> None:
        if not messagebox.askyesno(
            "重头来过",
            "会把所有学习记录、自建单词、谐音修改和设置全部恢复默认。\n"
            "（会先自动备份一份，之后可以在「恢复本地备份」里找回）\n\n"
            "确定继续吗？",
            parent=self,
        ):
            return
        if not messagebox.askyesno(
            "再确认一次",
            "真的要清空全部进度吗？\n"
            "这一步不可撤销 —— 只有刚才那份自动备份能救回来。",
            parent=self,
        ):
            return
        if self.app.factory_reset():
            messagebox.showinfo(
                "已重头来过",
                "词库已重新导入，设置已恢复默认。\n备份在 data\\backups 里。",
                parent=self.app.root,
            )
            self.app.open_panel("settings")
        else:
            messagebox.showerror(
                "重置失败", "备份没有写成，已放弃重置。", parent=self
            )

    def _restore_backup(self) -> None:
        backups = self.app.list_backups()
        if not backups:
            messagebox.showwarning(
                "没有备份",
                "data\\backups 里还没有可恢复的快照。",
                parent=self,
            )
            return
        path = self._pick_backup(backups)
        if path is None:
            return
        if not messagebox.askyesno(
            "恢复备份",
            f"会用这份快照覆盖当前的单词记录和设置：\n{path.name}\n\n继续吗？",
            parent=self,
        ):
            return
        if not messagebox.askyesno(
            "再确认一次",
            "恢复前会自动备份当前数据，确定继续？",
            parent=self,
        ):
            return
        if self.app.restore_backup(path):
            messagebox.showinfo("已恢复", "数据已恢复到所选备份。", parent=self.app.root)
        else:
            messagebox.showerror(
                "恢复失败", "备份文件可能已损坏，当前数据未变动。", parent=self
            )

    def _pick_backup(self, backups):
        """Ask which snapshot to restore; returns a path or None."""
        if len(backups) == 1:
            return backups[0][0]
        dlg = tk.Toplevel(self)
        dlg.title("选择备份")
        dlg.configure(bg=t.BG)
        dlg.transient(self)
        dlg.grab_set()
        tk.Label(dlg, text="最新的在最上面", bg=t.BG, fg=t.DIM,
                 font=t.f_ui(9)).pack(anchor="w", padx=t.px(16),
                                       pady=(t.px(12), t.px(6)))
        box = tk.Listbox(
            dlg, width=46, height=min(10, len(backups)), bg=t.SURFACE_2,
            fg=t.SOFT, bd=0, highlightthickness=1, highlightbackground=t.BORDER,
            selectbackground=t.ACCENT_SOFT, selectforeground=t.FG,
            font=t.f_ui(9), activestyle="none",
        )
        box.pack(padx=t.px(16), fill="both", expand=True)
        for _path, label, size in backups:
            box.insert("end", f"{label}    {size // 1024} KB")
        box.selection_set(0)
        chosen: dict[str, object] = {"path": None}

        def ok(_event=None) -> None:
            sel = box.curselection()
            if sel:
                chosen["path"] = backups[sel[0]][0]
            dlg.destroy()

        bar = tk.Frame(dlg, bg=t.BG)
        bar.pack(fill="x", padx=t.px(16), pady=t.px(12))
        t.Btn(bar, "恢复", ok, bg=t.BAD_SOFT, fg=t.BAD,
              hover_bg=t.mix(t.BAD_SOFT, t.BAD, 0.18), font=t.f_ui(9),
              padx=12, pady=4).pack(side="right")
        t.Btn(bar, "取消", dlg.destroy, bg=t.SURFACE_2, fg=t.DIM,
              hover_bg=t.SURFACE_3, hover_fg=t.FG, font=t.f_ui(9),
              padx=12, pady=4).pack(side="right", padx=(0, t.px(6)))
        box.bind("<Double-1>", ok)
        dlg.wait_window()
        return chosen["path"]

    # ------------------------------------------------------------ support
    def _build_support(self) -> None:
        page = tk.Frame(self.tab_support, bg=t.BG)
        page.pack(fill="both", expand=True, padx=t.px(12), pady=t.px(14))

        specs = (("微信支付", "推荐", "wechat.png"),
                 ("支付宝", "打开支付宝扫一扫", "alipay.png"))
        images = [(title, hint, image) for title, hint, name in specs
                  if (image := self._load_qr(name)) is not None]
        title = "好用就打赏一下" if images else "QuietWords"
        message = ("如果它确实帮到了你，可以扫码请我喝杯咖啡。" if images else
                   "欢迎在 GitHub 的 fovell2022/QuietWords 仓库反馈问题或贡献代码。")
        tk.Label(page, text=title, bg=t.BG, fg=t.FG,
                 font=t.f_serif(16, "bold")).pack(anchor="center")
        tk.Label(
            page,
            text="QuietWords 可离线使用，无需账号，学习记录只保存在本机。\n" + message,
            bg=t.BG, fg=t.FAINT, font=t.f_ui(9), justify="center",
        ).pack(anchor="center", pady=(t.px(6), 0))

        cards = tk.Frame(page, bg=t.BG)
        cards.pack(anchor="center", pady=(t.px(16), 0))
        for title, hint, image in images:
            card = tk.Frame(cards, bg=t.SURFACE, highlightthickness=1,
                            highlightbackground=t.BORDER)
            card.pack(side="left", padx=(0, t.px(16)))
            inner = tk.Frame(card, bg=t.SURFACE)
            inner.pack(padx=t.px(14), pady=t.px(14))
            tk.Label(inner, image=image, bg=t.SURFACE, bd=0).pack()
            tk.Label(inner, text=title, bg=t.SURFACE, fg=t.FG,
                     font=t.f_ui(9, "bold")).pack(pady=(t.px(8), 0))
            tk.Label(inner, text=hint, bg=t.SURFACE, fg=t.FAINT,
                     font=t.f_ui(8)).pack()

        tk.Label(
            page,
            text=f"作者：{AUTHOR}　·　版本 v{VERSION}　·　{DATE}",
            bg=t.BG, fg=t.DIM, font=t.f_ui(8),
        ).pack(anchor="center", pady=(t.px(16), 0))
        if images:
            tk.Label(page, text="扫码前请核对收款方。", bg=t.BG, fg=t.FAINT,
                     font=t.f_ui(8)).pack(anchor="center", pady=(t.px(4), 0))
        self._support_cards = cards

    def _load_qr(self, name: str) -> tk.PhotoImage | None:
        path = self.app.base_dir / "assets" / name
        if not path.exists():
            return None
        try:
            image = tk.PhotoImage(file=str(path))
        except tk.TclError:
            return None
        # Tk can only scale by whole factors; 480px originals divide cleanly.
        factor = max(1, round(image.width() / t.px(190)))
        if factor > 1:
            image = image.subsample(factor, factor)
        self._qr_images.append(image)   # Tk drops images without a reference
        return image

    # ------------------------------------------------------------ help
    def _build_help(self) -> None:
        outer = tk.Frame(self.tab_help, bg=t.BG)
        outer.pack(fill="both", expand=True, padx=t.px(12), pady=t.px(14))
        canvas = tk.Canvas(outer, bg=t.BG, bd=0, highlightthickness=0)
        bar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=bar.set)
        canvas.pack(side="left", fill="both", expand=True)
        page = tk.Frame(canvas, bg=t.BG)
        window = canvas.create_window((0, 0), window=page, anchor="nw")

        def refit(_event=None) -> None:
            canvas.configure(scrollregion=canvas.bbox("all"))
            overflow = page.winfo_reqheight() > canvas.winfo_height()
            if overflow and not bar.winfo_ismapped():
                bar.pack(side="right", fill="y", before=canvas)
            elif not overflow and bar.winfo_ismapped():
                bar.pack_forget()

        def on_canvas(event) -> None:
            canvas.itemconfigure(window, width=event.width)
            refit()

        def on_wheel(event) -> None:
            try:
                if not canvas.winfo_ismapped():
                    return
                px, py = self.winfo_pointerxy()
                x0, y0 = canvas.winfo_rootx(), canvas.winfo_rooty()
                if not (x0 <= px < x0 + canvas.winfo_width()
                        and y0 <= py < y0 + canvas.winfo_height()):
                    return
                canvas.yview_scroll(int(-event.delta / 120), "units")
            except tk.TclError:
                pass

        page.bind("<Configure>", refit)
        canvas.bind("<Configure>", on_canvas)
        self.bind("<MouseWheel>", on_wheel, add="+")

        head = tk.Frame(page, bg=t.BG)
        head.pack(fill="x", pady=(0, t.px(12)))
        tk.Label(head, text="QuietWords 使用说明", bg=t.BG, fg=t.FG,
                 font=t.f_serif(16, "bold")).pack(anchor="w")
        tk.Label(head, text="GitHub Issues   github.com/fovell2022/QuietWords/issues",
                 bg=t.BG, fg=t.ACCENT_FG, font=t.f_ui(9)).pack(
            anchor="w", pady=(t.px(4), 0))

        cols = tk.Frame(page, bg=t.BG)
        cols.pack(fill="both", expand=True)
        left = tk.Frame(cols, bg=t.BG)
        left.pack(side="left", fill="both", expand=True, padx=(0, t.px(16)))
        right = tk.Frame(cols, bg=t.BG)
        right.pack(side="right", fill="both", expand=True)

        wrap = t.px(360)

        def section(parent, title: str) -> tk.Frame:
            tk.Label(parent, text=title, bg=t.BG, fg=t.FAINT,
                     font=t.f_ui(8, "bold")).pack(anchor="w",
                                                   pady=(t.px(4), t.px(6)))
            box = tk.Frame(parent, bg=t.SURFACE, highlightthickness=1,
                           highlightbackground=t.BORDER)
            box.pack(fill="x", pady=(0, t.px(14)))
            inner = tk.Frame(box, bg=t.SURFACE)
            inner.pack(fill="x", padx=t.px(16), pady=t.px(11))
            return inner

        def item(parent, text: str, *, muted: bool = False) -> None:
            tk.Label(parent, text=text, bg=t.SURFACE,
                     fg=t.FAINT if muted else t.SOFT,
                     font=t.f_ui(8 if muted else 9), anchor="w",
                     justify="left", wraplength=wrap).pack(
                anchor="w", pady=t.px(3))

        def sample(parent, text: str) -> None:
            tk.Label(parent, text=text, bg=t.SURFACE_2, fg=t.SOFT,
                     font=t.f_mono(8), anchor="w", justify="left",
                     padx=t.px(8), pady=t.px(5),
                     wraplength=wrap - t.px(16)).pack(fill="x", pady=t.px(3))

        box = section(left, "快速上手")
        item(box, "· 卡片默认只显示单词和音标，释义是遮住的。点卡片或按空格翻开释义，"
                  "再选「认识 / 模糊 / 不认识」评分并进入下一张。")
        item(box, "· 新词第一次出现时中间一项写作「不确定」。")
        item(box, "· 释义翻开后会一直保留，直到评分进入下一张。")
        item(box, "· 谐音是近似读音，短语用「·」分词。点击可修改，Enter 保存，Esc 取消。清空后保存恢复自动提示。")
        item(box, "· 左上角进度标签点击打开面板；顶部「♡ 支持作者」打开支持页；"
                  "右上角 × 隐藏、⋯ 打开词库、? 打开本页。")

        box = section(left, "主动复习")
        item(box, "· 鼠标移到右上角「已背」上会弹出小窗，显示今日已背 / 全部已背的数量，"
                  "点对应的「复习」即可随机抽词。")
        item(box, "· 复习时先看单词，点击卡片才显示释义和「认识 / 模糊 / 忘了」；"
                  "认识、模糊不改变任何进度，忘了确认后会重新加入未背。")
        item(box, "· 点左上角「退出复习」回到主卡片。")

        box = section(left, "简报模式与靠边")
        item(box, "· 简报模式默认开启：不靠边时，卡片平时收成一行单词小条；"
                  "鼠标移到上面会自动展开完整卡片，移开又收回。")
        item(box, "· 想一直显示完整卡片：到「设置 → 外观」关闭「简报模式」。")
        item(box, "· 靠边隐藏：把卡片拖到屏幕左 / 右边缘或顶部，松手后吸附成一条细条；"
                  "鼠标移上去展开，移开收起。")
        item(box, "· 懒得拖也可以用「设置 → 外观 → 靠边」吸到最近的边缘，"
                  "或点「取消靠边」恢复普通卡片。")
        item(box, "· 卡片可按住空白处拖动，位置会记住；自动隐藏可在「设置 → 外观」开启。")

        box = section(left, "词库与导入")
        item(box, "· 在面板顶部点「切换词库」，选择四级、六级、雅思、托福或专业词库。"
                  "新词、到期复习、主动复习和统计都跟随选择。")
        item(box, "· 相同拼写共享进度。专业词可有独立释义。新增或导入的词也在「我的单词」里。")
        item(box, "· 批量添加：一行一个单词，用 TAB、| 或逗号分隔。")
        sample(box, "abandon | /əˈbændən/ | 放弃；抛弃 | They abandoned the plan.")
        sample(box, "benefit, 益处, 使受益")
        item(box, "· 支持导入 .txt / .tsv / .csv，表头会自动跳过；重复单词会跳过，"
                  "修改请双击词库里的行。")
        item(box, "· 选中内置词库后，可点选词窗口底部的「补全当前词库」恢复已删除词条。")
        box = section(right, "快捷键")
        item(box, "· 窗口内：空格 看释义 / 跳过 · 1 认识 · 2 模糊 · 3 不认识")
        item(box, "· → 或 N 跳过当前 · Esc 收起 · 谐音编辑 Enter 保存 / Esc 取消")
        tk.Label(box, text="全局热键（默认关闭）", bg=t.SURFACE,
                 fg=t.SOFT, font=t.f_ui(9), anchor="w").pack(
            anchor="w", pady=(t.px(6), t.px(3)))
        self._help_hotkeys = tk.Frame(box, bg=t.SURFACE)
        self._help_hotkeys.pack(fill="x")
        item(box, "在「设置 → 全局热键」选择组合即可开启。关闭后，卡片内的按键仍可用。",
             muted=True)

        box = section(right, "一轮怎么走")
        item(box, "· 每轮优先安排今天到期的旧词，再补充新词；开始时可以选建议张数、"
                  "少一点、只复习，或点「自定义」填这一轮的总张数。")
        item(box, "· 认识的生词会在 1 天后复习。经过本轮练习才学会的词，先在 4 小时后巩固。"
                  "多次模糊或不认识的词保留为「在学」，约 30 或 10 分钟后再考。")
        item(box, "· 到期答对会根据上次间隔、实际经过时间和以往错题调整下次时间。"
                  "忘记后本轮重考，想起来也先隔 1 小时再确认。概览只统计到期首答。")
        item(box, "· 一轮结束会显示正确率和最容易忘的几个词；中途也可以在面板点"
                  "「结束本轮」提前收尾，没学完的新词会留在词库。")
        item(box, "· 同一天关掉软件重新打开会接着当前这一轮；换了一天会重新选一轮。")
        item(box, "· 今天新词太多时卡片会提醒你休息，但不会拦你。")

        box = section(right, "数据与备份")
        item(box, f"数据目录：{self.app.data_dir}")
        item(box, "· 所有数据只保存在本机，不联网、不收集信息；words.db 是单词与记录，"
                  "config.json 是设置，备份在 data\\backups。")
        item(box, "· 设置里的「重头来过」会清空记录和设置并先自动备份；"
                  "「恢复本地备份」可以选快照恢复，最多保留最近 10 份。")
        item(box, "· 设置 → 启动与数据 可以打开数据目录、开启开机自动启动或退出程序。")

        page.update_idletasks()
        refit()
        self._refresh_help()

    def _refresh_help(self) -> None:
        frame = getattr(self, "_help_hotkeys", None)
        if frame is not None and frame.winfo_exists():
            for w in frame.winfo_children():
                w.destroy()
            preset = self.app.cfg.get("hotkey_preset") or "off"
            bindings = PRESETS.get(preset, {})
            if not bindings:
                tk.Label(
                    frame, text="当前已关闭。隐藏窗口后，点击托盘图标即可唤回。",
                    bg=t.SURFACE, fg=t.FAINT, font=t.f_ui(8), anchor="w",
                    justify="left", wraplength=t.px(340),
                ).pack(anchor="w")
            else:
                status = self.app.hotkey_status()
                for action, combo in bindings.items():
                    line = tk.Frame(frame, bg=t.SURFACE)
                    line.pack(fill="x", pady=t.px(1))
                    ok = status.get(action, False)
                    dot = tk.Canvas(line, bg=t.SURFACE, width=t.px(7),
                                    height=t.px(7), bd=0, highlightthickness=0)
                    dot.create_oval(0, 0, t.px(6), t.px(6),
                                    fill=t.OK if ok else t.BAD, outline="")
                    dot.pack(side="left", padx=(0, t.px(6)))
                    tk.Label(line, text=ACTION_LABELS.get(action, action),
                             bg=t.SURFACE, fg=t.DIM,
                             font=t.f_ui(8)).pack(side="left")
                    tk.Label(line, text=combo, bg=t.SURFACE,
                             fg=t.SOFT if ok else t.BAD,
                             font=t.f_mono(8)).pack(side="right")
    # ------------------------------------------------------------ refresh
    def refresh(self) -> None:
        self.book_btn.set_text(f"切换词库   ·   {books.TITLES.get(self.db.book, '全部')}  ▾")
        stats = self.db.stats()
        self.tiles["total"].configure(text=str(stats.total))
        self.tiles["learned"].configure(text=str(stats.learned))
        self.tiles["new"].configure(text=str(stats.new))
        self.tiles["today"].configure(text=str(stats.today_reviews))
        self._draw_progress()
        self._draw_chart()
        self._draw_rank()
        if self._current_tab() == 1:
            self._reload_library()
        else:
            self._library_dirty = True
        self._refresh_settings_state()
        self._refresh_hotkeys()
        self._refresh_help()
        if self.app.round is not None:
            self.round_btn.set_text("结束本轮")
            self.round_btn.set_command(self._end_round)
        else:
            self.round_btn.set_text("开始一轮")
            self.round_btn.set_command(self._start_round)

    def _refresh_settings_state(self) -> None:
        cfg = self.app.cfg
        self.round_seg.select(int(cfg.get("round_size") or 20))
        self.daily_seg.select(int(cfg.get("daily_new") or 0))
        self.theme_seg.select(cfg.get("theme") or "dark")
        alpha = float(cfg.get("alpha", 0.9))
        alpha_options = [0.3, 0.5, 0.7, 0.8, 0.9, 1.0]
        self.alpha_seg.select(min(alpha_options, key=lambda v: abs(v - alpha)))
        scale = t.clamp_card_scale(cfg.get("card_scale", 0.8))
        scale_options = [0.8, 0.9, 1.0, 1.1, 1.2]
        self.card_scale_seg.select(
            min(scale_options, key=lambda v: abs(v - scale))
        )
        has_backup = bool(self.app.list_backups())
        self.restore_btn.set_enabled(has_backup)
        hide = int(cfg.get("auto_hide") or 0)
        options = [0, 30, 60, 180]
        nearest = min(options, key=lambda v: abs(v - hide))
        self.hide_seg.select(nearest)
        self.top_toggle.set(bool(cfg.get("topmost")))
        self.gloss_toggle.set(bool(self.app.show_gloss))
        self.brief_toggle.set(bool(self.app.brief))
        self.auto_toggle.set(winutil.get_autostart())
        self.preset_seg.select(cfg.get("hotkey_preset") or "off")
        dock_labels = {"left": "左侧", "right": "右侧",
                       "top": "顶部", "bottom": "底部"}
        self.dock_label.configure(text=dock_labels.get(self.app.dock, "未启用"))
        self.undock_btn.set_enabled(bool(self.app.dock))
        self.dock_btn.set_enabled(not bool(self.app.dock))

    def select_tab(self, name: str) -> None:
        idx = TAB_INDEX.get(name)
        if idx is not None:
            self.notebook.select(idx)

    def close(self, *, expand: bool = False) -> None:
        try:
            self.app.cfg.set("panel_geometry", self.geometry())
        except tk.TclError:
            pass
        self.app.on_panel_closed(expand=expand)
        self.destroy()


# ---------------------------------------------------------------- dialogs
class _Dialog(tk.Toplevel):
    def __init__(self, parent: tk.Toplevel, title: str, width: int, height: int):
        super().__init__(parent)
        self.parent = parent
        self.title(title)
        self.configure(bg=t.BG)
        self.resizable(False, False)
        self.transient(parent)
        self.geometry(
            f"{t.px(width)}x{t.px(height)}+"
            f"{parent.winfo_rootx() + (parent.winfo_width() - t.px(width)) // 2}+"
            f"{parent.winfo_rooty() + (parent.winfo_height() - t.px(height)) // 3}"
        )
        self.grab_set()
        self.bind("<Escape>", lambda _e: self.destroy())
        self.after(50, self._post)

    def _post(self) -> None:
        try:
            winutil.set_dark_titlebar(self.winfo_id(), t.MODE == "dark")
            self.focus_force()
        except tk.TclError:
            pass


class BookDialog(_Dialog):
    """Choose a study scope. No download or separate import step is needed."""

    def __init__(self, parent: Panel):
        super().__init__(parent, "切换学习词库", 668, 544)
        self.directory = parent.app.base_dir / "data"
        self.db = parent.db
        self.counts = self.db.book_counts()
        body = tk.Frame(self, bg=t.BG)
        body.pack(fill="both", expand=True, padx=t.px(24), pady=t.px(18))
        tk.Label(body, text="选择学习词库", bg=t.BG, fg=t.FG,
                 font=t.f_ui(14, "bold")).pack(anchor="w")
        tk.Label(body, text="点击即可切换。新词和复习跟随所选词库，同一单词的进度会保留。",
                 bg=t.BG, fg=t.DIM, font=t.f_ui(9)).pack(anchor="w", pady=(0, t.px(4)))
        footer = tk.Frame(body, bg=t.BG)
        footer.pack(side="bottom", fill="x")
        if self.db.book in books.BOOKS:
            t.Btn(footer, "补全当前词库", self._refill, bg=t.SURFACE_2,
                  fg=t.SOFT, font=t.f_ui(9)).pack(side="left")
        tk.Label(footer, text="内置词表均可离线使用", bg=t.BG,
                 fg=t.DIM, font=t.f_ui(8)).pack(side="right")
        self._group(body, "学习范围", ["all", "mine"], 2)
        self._group(body, "考试词汇", list(books.EXAMS), 2)
        self._group(body, "专业与职场", list(books.FIELDS), 3)

    def _group(self, parent, title, keys, columns):
        tk.Label(parent, text=title, bg=t.BG, fg=t.DIM, font=t.f_ui(9, "bold")
                 ).pack(anchor="w", pady=(t.px(9), t.px(3)))
        grid = tk.Frame(parent, bg=t.BG)
        grid.pack(fill="x")
        for col in range(columns):
            grid.columnconfigure(col, weight=1, uniform="books")
        for index, key in enumerate(keys):
            selected = key == self.db.book
            total, learned = self.counts.get(key, (0, 0))
            if key in books.BOOKS and not self.db.meta_get("installed:" + key):
                try:
                    lines = (self.directory / f"{key}.tsv").read_bytes().splitlines()
                    count = sum(bool(line.strip()) and not line.startswith(b"#") for line in lines)
                    note = f"{count:,} 词  ·  点击载入"
                except OSError:
                    note = "缺少词表文件"
            else:
                note = f"已背 {learned:,} / {total:,}"
            bg = t.ACCENT_SOFT if selected else t.SURFACE
            color = t.ACCENT_FG if selected else t.FG
            tile = tk.Frame(grid, bg=bg, cursor="hand2", highlightthickness=1,
                            highlightbackground=t.ACCENT if selected else t.BORDER,
                            takefocus=True)
            tile.grid(row=index // columns, column=index % columns, sticky="nsew",
                      padx=(0, t.px(7)), pady=t.px(2))
            label = books.TITLES[key] + ("    ✓" if selected else "")
            for text, fg, font, pad in ((label, color, t.f_ui(10, "bold"), (3, 0)),
                                       (note, t.DIM, t.f_ui(8), (0, 3))):
                tk.Label(tile, text=text, font=font, fg=fg, bg=bg, anchor="w",
                         padx=t.px(12)).pack(fill="x", pady=tuple(map(t.px, pad)))
            for widget in [tile, *tile.winfo_children()]:
                widget.bind("<Button-1>", lambda _e, k=key: self._select(k))
            tile.bind("<Return>", lambda _e, k=key: self._select(k))
            tile.bind("<Enter>", lambda _e, w=tile: w.configure(highlightbackground=t.ACCENT))
            tile.bind("<Leave>", lambda _e, w=tile, active=selected:
                      w.configure(highlightbackground=t.ACCENT if active else t.BORDER))

    def _select(self, key: str) -> None:
        if key == self.db.book:
            self.destroy()
            return
        if self.parent.app.round and not messagebox.askyesno(
            "切换词库", "切换将结束当前一轮。已答的记录和下次复习时间都会保留。继续吗？",
            parent=self,
        ):
            return
        try:
            self.parent.app.select_book(key)
        except Exception as exc:
            messagebox.showerror("载入失败", str(exc), parent=self)
            return
        self.parent.search.delete(0, "end")
        self.parent._ph_active = True
        self.parent.search.configure(fg=t.FAINT)
        self.parent.search.insert(0, "搜索单词 / 释义")
        self.parent.filter.select("all")
        self.parent._set_status("")
        self.parent.refresh()
        self.destroy()

    def _refill(self) -> None:
        key = self.db.book
        try:
            added = books.install(self.db, self.directory, key, refill=True)
        except Exception as exc:
            messagebox.showerror("补全失败", str(exc), parent=self)
            return
        self.parent.refresh()
        messagebox.showinfo("已补全", f"{books.TITLES[key]} 已补入 {added} 个单词。", parent=self)
        self.destroy()


class WordDialog(_Dialog):
    def __init__(self, parent: Panel, db: Database, word: Word | None, on_saved):
        self.db = db
        self.word = word
        self.on_saved = on_saved
        super().__init__(parent, "编辑单词" if word else "新增单词", 540, 505)
        self._build()

    def _build(self) -> None:
        wrap = tk.Frame(self, bg=t.BG)
        wrap.pack(fill="both", expand=True, padx=t.px(24), pady=t.px(20))
        tk.Label(wrap, text="编辑单词" if self.word else "新增单词", bg=t.BG,
                 fg=t.FG, font=t.f_ui(14, "bold")).pack(anchor="w")
        tk.Label(wrap, text="单词和释义必填。修改拼写或谐音会同步到其他词库。", bg=t.BG,
                 fg=t.FAINT, font=t.f_ui(8)).pack(anchor="w", pady=(t.px(2), t.px(14)))

        form = tk.Frame(wrap, bg=t.BG)
        form.pack(fill="x")
        self.term = self._field(form, "单词", 0, big=True)
        self.phonetic = self._field(form, "音标", 1)
        self.homophone = self._field(form, "谐音", 2)
        self.meaning = self._field(form, "释义", 3, text_height=2)
        self.example = self._field(form, "例句", 4, text_height=2)
        self.tag = self._field(form, "标签", 5)

        self.error = tk.Label(wrap, text="", bg=t.BG, fg=t.BAD, font=t.f_ui(9))
        self.error.pack(anchor="w", pady=(t.px(8), 0))

        actions = tk.Frame(wrap, bg=t.BG)
        actions.pack(side="bottom", fill="x", pady=(t.px(10), 0))
        t.Btn(actions, "保存", self._save, bg=t.ACCENT_SOFT, fg=t.ACCENT_FG,
              hover_bg=t.mix(t.ACCENT_SOFT, t.ACCENT, 0.22),
              font=t.f_ui(10, "bold"), padx=22, pady=7).pack(side="right")
        t.Btn(actions, "取消", self.destroy, bg=t.SURFACE_2, fg=t.DIM,
              hover_bg=t.SURFACE_3, hover_fg=t.FG, font=t.f_ui(9),
              padx=16, pady=7).pack(side="right", padx=(0, t.px(8)))

        if self.word:
            self.term.insert(0, self.word.term)
            self.phonetic.insert(0, self.word.phonetic)
            self.homophone.insert(0, self.word.homophone)
            self.meaning.insert("1.0", self.word.meaning)
            self.example.insert("1.0", self.word.example)
            self.tag.insert(0, self.word.tag)
        self.term.focus_set()
        self.bind("<Control-Return>", lambda _e: self._save())

    def _field(self, parent, label: str, row: int, *, big: bool = False,
               text_height: int = 2):
        tk.Label(parent, text=label, bg=t.BG, fg=t.DIM, font=t.f_ui(9)).grid(
            row=row, column=0, sticky="nw", pady=t.px(6)
        )
        if big:
            widget = t.entry(parent, width=40, font=t.f_serif(15, "bold"))
            widget.grid(row=row, column=1, sticky="we", pady=t.px(6), ipady=t.px(4))
        elif label == "释义" or label == "例句":
            widget = t.textbox(parent, height=text_height, font=t.f_ui(9))
            widget.grid(row=row, column=1, sticky="we", pady=t.px(6), ipady=t.px(2))
        else:
            widget = t.entry(parent, width=40, font=t.f_ui(9))
            widget.grid(row=row, column=1, sticky="we", pady=t.px(6), ipady=t.px(4))
        if label == "释义":
            widget.configure(height=2)
        parent.grid_columnconfigure(1, weight=1)
        return widget

    def _value(self, widget) -> str:
        if isinstance(widget, tk.Text):
            return widget.get("1.0", "end").strip()
        return widget.get().strip()

    def _save(self) -> None:
        term = self._value(self.term)
        meaning = self._value(self.meaning)
        if not term:
            self.error.configure(text="请输入单词")
            return
        if not meaning:
            self.error.configure(text="请输入释义")
            return
        phonetic = self._value(self.phonetic)
        example = self._value(self.example)
        tag = self._value(self.tag)
        homophone = self._value(self.homophone)
        try:
            if self.word:
                if term != self.word.term and not messagebox.askyesno(
                    "修改拼写", "此操作会在所有词库中修改这个词的拼写，继续吗？", parent=self
                ):
                    return
                self.db.update_word(self.word.id, term=term, meaning=meaning,
                                    phonetic=phonetic, example=example, tag=tag,
                                    homophone=homophone)
                msg = f"已保存「{term}」"
            else:
                self.db.add_word(term, meaning, phonetic, example, tag,
                                 homophone=homophone)
                msg = f"已添加「{term}」"
        except DuplicateWord as exc:
            self.error.configure(text=str(exc))
            return
        except ValueError as exc:
            self.error.configure(text=str(exc))
            return
        self.on_saved(msg)
        self.destroy()


class BulkDialog(_Dialog):
    SAMPLE = (
        "abandon | /əˈbændən/ | 放弃；抛弃 | They abandoned the plan.\n"
        "accurate | /ˈækjərət/ | 准确的；精确的\n"
        "agenda\t/əˈdʒendə/\t议程；待办事项\n"
        "benefit, 益处, 使受益"
    )

    def __init__(self, parent: Panel, db: Database, on_done):
        self.db = db
        self.on_done = on_done
        super().__init__(parent, "批量添加", 700, 560)
        self._build()

    def _build(self) -> None:
        wrap = tk.Frame(self, bg=t.BG)
        wrap.pack(fill="both", expand=True, padx=t.px(24), pady=t.px(20))
        head = tk.Frame(wrap, bg=t.BG)
        head.pack(fill="x")
        tk.Label(head, text="批量添加单词", bg=t.BG, fg=t.FG,
                 font=t.f_ui(14, "bold")).pack(anchor="w")
        tk.Label(head, text="一行一个，用 TAB 或 | 分隔：单词 | 音标 | 释义 | 例句",
                 bg=t.BG, fg=t.FAINT, font=t.f_ui(8)).pack(anchor="w",
                                                          pady=(t.px(2), 0))

        self.text = t.textbox(wrap, height=13, font=t.f_mono(9))
        self.text.pack(fill="both", expand=True, pady=(t.px(12), 0))
        self.text.insert("1.0", "")
        self.text.bind("<KeyRelease>", self._schedule_preview)

        info = tk.Frame(wrap, bg=t.BG)
        info.pack(fill="x", pady=(t.px(8), 0))
        self.preview = tk.Label(info, text="等待输入", bg=t.BG, fg=t.FAINT,
                                font=t.f_ui(8))
        self.preview.pack(side="left")
        self.error_label = tk.Label(info, text="", bg=t.BG, fg=t.BAD,
                                    font=t.f_ui(8))
        self.error_label.pack(side="right")

        actions = tk.Frame(wrap, bg=t.BG)
        actions.pack(fill="x", pady=(t.px(12), 0))
        t.Btn(actions, "从文件导入…", self._from_file, bg=t.SURFACE_2, fg=t.DIM,
              hover_bg=t.SURFACE_3, hover_fg=t.FG, font=t.f_ui(9),
              padx=14, pady=7).pack(side="left")
        t.Btn(actions, "取消", self.destroy, bg=t.SURFACE_2, fg=t.DIM,
              hover_bg=t.SURFACE_3, hover_fg=t.FG, font=t.f_ui(9),
              padx=16, pady=7).pack(side="right")
        t.Btn(actions, "导入", self._import, bg=t.ACCENT_SOFT, fg=t.ACCENT_FG,
              hover_bg=t.mix(t.ACCENT_SOFT, t.ACCENT, 0.22),
              font=t.f_ui(10, "bold"), padx=22, pady=7).pack(
            side="right", padx=(0, t.px(8)))
        self.text.focus_set()

    def _schedule_preview(self, _e=None) -> None:
        if self._preview_job:
            self.after_cancel(self._preview_job)
        self._preview_job = self.after(260, self._preview)

    def _preview(self) -> None:
        report = parse_text(self.text.get("1.0", "end"))
        bits = [f"识别 {report.ok} 条"]
        if report.errors:
            bits.append(f"忽略 {len(report.errors)} 行")
        self.preview.configure(text=" · ".join(bits), fg=t.DIM if report.ok else t.FAINT)
        if report.errors:
            lineno, raw, reason = report.errors[0]
            snippet = raw if len(raw) < 36 else raw[:33] + "…"
            self.error_label.configure(text=f"第 {lineno} 行：{reason}（{snippet}）")
        else:
            self.error_label.configure(text="")

    def _from_file(self) -> None:
        path = filedialog.askopenfilename(
            parent=self, title="选择词表文件",
            filetypes=[("词表文件", "*.txt *.tsv *.csv"), ("所有文件", "*.*")],
        )
        if not path:
            return
        try:
            from .importer import read_file

            content = read_file(path)
        except Exception as exc:
            self.error_label.configure(text=f"读取失败：{exc}")
            return
        self.text.delete("1.0", "end")
        self.text.insert("1.0", content)
        self._preview()

    def _import(self) -> None:
        report = parse_text(self.text.get("1.0", "end"))
        if not report.rows:
            self.error_label.configure(text="没有可导入的内容")
            return
        self.on_done(report)
        self.destroy()
