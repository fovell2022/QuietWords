"""Offline regression tests for book migration, timed practice and scheduling."""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from qw import books, engine
from qw.db import Database
from qw.engine import DAY, HOUR, MINUTE
from qw.importer import parse_file, parse_text

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"


class BooksTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)

    def test_bundled_data_and_switching(self):
        db = self.db
        books.initialize(db, DATA)
        self.assertEqual(set(db.book_counts()), {"all", "ielts"})
        for book in books.BOOKS:
            with self.subTest(book=book):
                books.install(db, DATA, book)
                db.select_book(book)
                rows = books.read_rows(DATA / f"{book}.tsv")
                self.assertEqual(db.count(), len(rows))
                self.assertGreater(len(rows), 3000 if book in books.EXAMS else 100)
                self.assertTrue(all(phonetic and meaning for _, phonetic, meaning, _ in rows))
                if book in books.FIELDS:
                    self.assertTrue(all(example for _, _, _, example in rows))
                self.assertEqual(db.new_count(), len(rows))
                self.assertEqual(db.stats().total, len(rows))
                self.assertEqual(db.due_count(), 0)
        self.assertEqual(db.conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_migration_updates_only_exact_old_fields(self):
        db = self.db
        old = books.read_rows(DATA / "ielts_previous.tsv")
        current = {term: meaning for term, _, meaning, _ in books.read_rows(DATA / "ielts.tsv")}
        db.bulk_add(old, tag="ielts")
        db.meta_set("ielts_imported", "1")
        db.meta_set("round_state", "v1 data")
        word = db.get_by_term(old[0][0])
        db.mark_learned(word.id, ts=1000)
        db.record_review(word.id, False, 1.8, ts=2000, step=2, next_due_at=5000)
        db.update_word(word.id, meaning="我的释义", homophone="自定义谐音")
        deleted = db.get_by_term(old[1][0])
        db.delete_words([deleted.id])
        books.initialize(db, DATA)
        self.assertEqual(db.meta_get("round_state"), "v1 data")
        db.select_book("ielts")
        self.assertEqual(db.count(), len(old) - 1)
        self.assertIsNone(db.get(deleted.id))
        saved = db.get(word.id)
        self.assertEqual((saved.meaning, saved.homophone), ("我的释义", "自定义谐音"))
        self.assertEqual((saved.step, saved.next_due_at, saved.fail_count), (2, 5000, 1))
        for term, _, _, _ in old[2:]:
            self.assertEqual(db.get_by_term(term).meaning, current[term], term)
        books.initialize(db, DATA)
        self.assertIsNone(db.get(deleted.id))
        books.install(db, DATA, "ielts", refill=True)
        self.assertIsNotNone(db.get_by_term(deleted.term))
        self.assertEqual(db.get(word.id), saved)

    def test_shared_progress_and_separate_meanings(self):
        db = self.db
        db.install_book("one", [("class", "/klæs/", "班级", ""), ("school", "", "学校", "")])
        db.install_book("two", [("Class", "/klæs/", "类", "A class."), ("code", "", "代码", "")])
        db.select_book("one")
        cid = db.get_by_term("class").id
        now = time.time()
        for wid in db.new_ids():
            db.mark_learned(wid, ts=now, next_due_at=now)
            db.record_review(wid, True, 0.55)
        db.select_book("two")
        self.assertEqual(db.get(cid).meaning, "类")
        self.assertEqual(db.due_ids(), [cid])
        self.assertEqual(db.learned_ids(today=True), [cid])
        self.assertEqual(db.stats().today_reviews, 1)
        self.assertEqual(db.daily(1)[0]["total"], 1)
        self.assertEqual([r.term for r in db.list_words(status="due")], ["class"])
        self.assertEqual(db.pick_new_ids(4), [db.get_by_term("code").id])
        db.update_word(cid, meaning="面向对象的类")
        db.install_book("two", [("class", "", "覆盖", "")])
        self.assertEqual(db.get(cid).meaning, "面向对象的类")
        db.select_book("mine")
        self.assertEqual(db.bulk_add([("class", "", "我的义项", "")]), (1, 0, 0))
        self.assertEqual(db.get(cid).meaning, "我的义项")
        db.select_book("all")
        self.assertEqual(db.count(), 3)
        self.assertEqual(db.get(cid).meaning, "班级")

    def test_interrupted_learning_has_a_real_deadline(self):
        db = self.db
        wid = db.add_word("term", "术语")
        db.start_learning(wid, 1.8, 0, 600)
        self.assertFalse(db.get(wid).learned)
        self.assertEqual(db.new_count(), 0)
        self.assertEqual(db.pick_new_ids(5), [])
        self.assertEqual(db.due_count(599), 0)
        self.assertEqual(db.due_ids(600), [wid])
        db.record_review(wid, False, 2.5, 600, next_due_at=1200)
        db.record_review(wid, True, 1.5, 610, step=1, next_due_at=4210, practice=True)
        self.assertTrue(db.get(wid).learned)
        self.assertEqual(db.get(wid).review_count, 1)
        self.assertEqual(db.get(wid).pass_count, 0)
        self.assertEqual(db.due_ids(4209), [])
        self.assertEqual(db.due_ids(4210), [wid])

    def test_csv_reimport_keeps_stats_out_of_examples(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "study.csv"
            path.write_text("单词,音标,释义,例句,标签,状态,通过,失败\n"
                            'class,,类,"One class, two methods.",cs,已背,4,1\n',
                            encoding="utf-8-sig")
            row = parse_file(path).rows[0]
            self.assertEqual((row.meaning, row.example), ("类", "One class, two methods."))

    def test_first_term_is_not_always_a_header(self):
        self.assertEqual(parse_text("term\t/tɝm/\t术语").rows[0].term, "term")


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        db = Database(":memory:")
        self.addCleanup(db.close)
        self.w = db.get(db.add_word("recall", "回忆"))

    def test_new_deadlines(self):
        for action, delay in {"learned_fast": DAY, "learned": 4 * HOUR,
                              "new_retry": 10 * MINUTE, "learned_fuzzy": 30 * MINUTE,
                              "deferred": 10 * MINUTE}.items():
            self.assertEqual(engine.schedule(self.w, action, 123).delay, delay)

    def test_recall_depends_on_elapsed_time_and_history(self):
        easy = replace(self.w, learned_at=0, step=3, next_due_at=7 * DAY,
                       weight=0.2, pass_count=6)
        hard = replace(easy, weight=4, fail_count=6)
        result = engine.schedule(easy, "due_ok", 7 * DAY)
        self.assertGreater(result.delay, engine.schedule(hard, "due_ok", 7 * DAY).delay)
        self.assertLess(result.delay, engine.schedule(easy, "due_ok", 21 * DAY).delay)
        mature = replace(easy, next_due_at=120 * DAY, step=6)
        self.assertEqual(engine.schedule(mature, "due_ok", 120 * DAY).delay, 180 * DAY)
        self.assertLessEqual(engine.schedule(mature, "due_fuzzy", 120 * DAY).delay, 2 * DAY)
        self.assertEqual(engine.schedule(mature, "due_fail", 120 * DAY).delay, 10 * MINUTE)
        self.assertEqual(engine.schedule(mature, "relearn_ok", 120 * DAY).delay, HOUR)

    def test_exhausted_cap_and_unlimited_are_distinct(self):
        quota = engine.remaining_quota(20, 20)
        self.assertEqual(engine.plan_round(30, 4, 99, quota), (4, 0))
        self.assertEqual(engine.suggest_round(4, 20, 99, quota), 4)
        self.assertEqual(engine.plan_round(30, 4, 99, engine.remaining_quota(0, 20)), (4, 26))

    def test_reset_old_word_does_not_immediately_jump_to_six_months(self):
        reset = replace(self.w, learned_at=0, step=1, next_due_at=300 * DAY)
        self.assertLessEqual(engine.schedule(reset, "due_ok", 300 * DAY).delay, 3 * DAY)

    def test_lone_word_is_not_repeated_immediately(self):
        r = engine.Round(new_ids=[5], due_ids=[])
        r.next_word()
        r.grade(5, "unknown")
        self.assertTrue(r.defer_if_alone(5))
        self.assertTrue(r.finished)
        self.assertIsNone(r.next_word())


@unittest.skipUnless(sys.platform == "win32", "Windows desktop controller")
class ControllerTests(unittest.TestCase):
    def setUp(self):
        from app import QuietWords
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        with patch("app.setup_logging", return_value=Mock()):
            self.app = QuietWords(ROOT, Path(temp.name))
        self.addCleanup(self.app.root.destroy)
        self.addCleanup(self.app.db.close)
        # Flush ttk's queued ThemeChanged before destroying each interpreter.
        self.addCleanup(self.app.root.update_idletasks)
        self.app.brief = self.app.brief_collapsed = False
        self.app.card._motion_enabled = False

    def _offscreen_card(self):
        app = self.app
        bounds = patch("app.winutil.monitor_work_area",
                       return_value=(-10000, -10000, -8000, -8000))
        bounds.start()
        self.addCleanup(bounds.stop)
        app.cfg.set("topmost", False)
        app.card.set_topmost(False)
        app.card.set_opacity(0)
        app._x = app._y = -9100
        app.dock_x = app.dock_y = -9100
        return app

    def test_close_panel_tucks_previously_expanded_dock(self):
        app = self._offscreen_card()
        app.start_round(1)
        app.peek()
        wid = app.current.id
        for edge in ("left", "right", "top", "bottom"):
            with self.subTest(edge=edge):
                app.dock = edge
                app.show(expand=True)
                app.root.update()
                self.assertTrue(app.card.main.winfo_viewable())
                app._park_card()
                x, y, w, h = app._tab_rect()
                with patch.object(app.root, "winfo_pointerxy",
                                  return_value=(x + w // 2, y + h // 2)):
                    app.on_panel_closed()
                    app.root.update()
                    app.on_card_enter()  # The window appeared under the pointer.
                    self.assertTrue(app.dock_collapsed)
                    self.assertTrue(app.card.dock_frame.winfo_viewable())
                    self.assertFalse(app.card.main.winfo_viewable())
                    app.pointer_left()
                    app.on_card_enter()
                    app.root.update()
                    self.assertFalse(app.dock_collapsed)
                    self.assertTrue(app.card.main.winfo_viewable())
                self.assertEqual(app.current.id, wid)
                self.assertTrue(app.revealed)

    def test_fast_panel_close_respects_brief_and_full_modes(self):
        app = self._offscreen_card()
        app.start_round(1)
        for brief in (True, False):
            app.toggle_brief(brief)
            app.show(expand=True)
            app.root.update()
            app.panel = Mock()
            with patch.object(app.root, "after") as schedule:
                app._withdraw_card_for_panel()
                delayed_park = schedule.call_args.args[1]
            app.on_panel_closed()
            delayed_park()
            app.root.update()
            self.assertEqual(app.brief_collapsed, brief)
            self.assertEqual(app.card.brief.winfo_viewable(), brief)
            self.assertEqual(app.card.main.winfo_viewable(), not brief)
            self.assertEqual(app.cfg.get("brief"), brief)

    def test_close_panel_preserves_active_review_but_tucks_it(self):
        app = self._offscreen_card()
        app.dock = "right"
        wid = app.db.new_ids()[0]
        app.db.mark_learned(wid)
        app.start_review("all")
        app.peek()
        app.review_rate("forgot")
        app._park_card()
        app.on_panel_closed()
        app.root.update()
        self.assertTrue(app.dock_collapsed)
        self.assertTrue(app.card.dock_frame.winfo_viewable())
        self.assertTrue(app.revealed)
        self.assertEqual(app._review_scope, "all")
        self.assertEqual(app.current.id, wid)
        app.on_card_enter()
        app.root.update()
        self.assertTrue(app.card.confirm_frame.winfo_viewable())
        app.cancel_review_forgot()
        self.assertFalse(app.busy)
        self.assertTrue(app.db.get(wid).learned)

    def test_explicit_panel_actions_open_the_full_card(self):
        from qw.panel import Panel
        app = self._offscreen_card()
        app.toggle_brief(True)
        panel = Mock(app=app, db=app.db)
        panel.geometry.return_value = "850x620+20+40"
        panel.close.side_effect = lambda **kw: Panel.close(panel, **kw)
        app.panel = panel
        Panel._start_round(panel)
        app.root.update()
        self.assertTrue(app.card.main.winfo_viewable())
        self.assertFalse(app.brief_collapsed)
        app.discard_round()
        app.db.mark_learned(app.db.new_ids()[0], next_due_at=time.time() - 1)
        app.dock = "left"
        app._park_card()
        app.panel = panel
        Panel._review_due(panel)
        app.root.update()
        self.assertTrue(app.card.main.winfo_viewable())
        self.assertFalse(app.dock_collapsed)
        self.assertIsNotNone(app.round)

    def test_docking_from_brief_mode_does_not_block_peek(self):
        app = self.app
        app.start_round(1)
        app.toggle_brief(True)
        self.assertTrue(app.brief_collapsed)
        app.dock_to_nearest()
        self.assertTrue(app.dock_collapsed)
        self.assertFalse(app.brief_collapsed)
        with patch.object(app.card, "arrange"):
            app.expand_dock(force=True)
        app.peek()
        self.assertTrue(app.revealed)

    def test_quota_survives_switch_and_allows_timed_check(self):
        app = self.app
        app.cfg.set("daily_new", 1)
        app.start_round(10)
        wid = app.current.id
        app.peek()
        self.assertTrue(json.loads(app.db.meta_get("round_state"))["revealed"])
        app.grade("unknown")
        app._cancel_advance()
        app.load_next()
        self.assertIsNone(app.round)
        self.assertEqual(app.db.get(wid).status_text, "在学")
        app.select_book("cs")
        app.start_round(10)
        self.assertIsNone(app.round)
        app.select_book("all")
        with patch("time.time", return_value=time.time() + 601):
            app.start_round(20)
            self.assertEqual(app.current.id, wid)
            self.assertEqual(app.round.new_total, 0)
            app.peek()
            app.grade("know")
            self.assertTrue(app.db.get(wid).learned)
            self.assertEqual(app.db.stats().today_reviews, 1)
        self.assertEqual(app._daily_used(), 1)
        app._cancel_advance()

    def test_restore_validates_snapshot_and_recovers_book_and_round(self):
        app = self.app
        app.select_book("finance")
        app.start_round(3)
        app.peek()
        wid = app.current.id
        backup = app.backup_now()
        app.select_book("business")
        bad = app.data_dir / "corrupt.db"
        for contents in (b"", b"corrupt"):
            bad.write_bytes(contents)
            self.assertFalse(app.restore_backup(bad))
            self.assertEqual(app.db.book, "business")
            self.assertGreater(app.db.count(), 0)
        with patch.object(app, "show"):
            self.assertTrue(app.restore_backup(backup))
        self.assertEqual(app.db.book, "finance")
        self.assertEqual(app.current.id, wid)
        self.assertTrue(app.revealed)

    def test_hidden_card_never_grades_from_hotkeys(self):
        app = self.app
        app.start_round(1)
        app._handle_hotkey("pass")
        app._handle_hotkey("pass")
        self.assertFalse(app.revealed)
        self.assertEqual(app.round.graded, 0)
