"""Core logic tests - run with:  python -m unittest discover -s tests -v"""
from __future__ import annotations

import math
import random
import shutil
import sqlite3
import time
import unittest
import uuid
from pathlib import Path

from qw import engine, homophone, theme
from qw.db import Database, DuplicateWord
from qw.importer import parse_file, parse_text


class WeightTests(unittest.TestCase):
    def test_know_lowers_weight(self):
        self.assertAlmostEqual(
            engine.adjust_weight(1.0, engine.RATING_KNOW), engine.WEIGHT_DOWN
        )

    def test_fuzzy_raises_weight_gently(self):
        self.assertAlmostEqual(
            engine.adjust_weight(1.0, engine.RATING_FUZZY), engine.WEIGHT_FUZZY
        )

    def test_unknown_raises_weight(self):
        self.assertAlmostEqual(
            engine.adjust_weight(1.0, engine.RATING_UNKNOWN), engine.WEIGHT_UP
        )

    def test_weights_are_clamped(self):
        w = 1.0
        for _ in range(20):
            w = engine.adjust_weight(w, engine.RATING_UNKNOWN)
        self.assertEqual(w, engine.WEIGHT_MAX)
        for _ in range(40):
            w = engine.adjust_weight(w, engine.RATING_KNOW)
        self.assertEqual(w, engine.WEIGHT_MIN)

    def test_interval_ladder(self):
        self.assertEqual(engine.interval_days(1), 1)
        self.assertEqual(engine.interval_days(3), 7)
        self.assertEqual(engine.interval_days(99), engine.LADDER_DAYS[-1])


class RoundTests(unittest.TestCase):
    def _round(self, new=(1, 2), due=(9,), first_sight=None):
        if first_sight is None:
            first_sight = set(new)
        return engine.Round(new_ids=list(new), due_ids=list(due),
                            first_sight=set(first_sight))

    def test_new_word_know_graduates_immediately(self):
        r = self._round(new=(1,), due=())
        self.assertEqual(r.next_word(), (1, "new"))
        self.assertEqual(r.grade(1, engine.RATING_KNOW), "learned_fast")
        self.assertEqual(r.new_done, 1)
        self.assertTrue(r.finished)
        self.assertIsNone(r.next_word())

    def test_previously_seen_new_word_needs_two_knows(self):
        r = self._round(new=(1,), due=(), first_sight=set())
        self.assertEqual(r.next_word(), (1, "new"))
        self.assertEqual(r.grade(1, engine.RATING_KNOW), "confirm_again")
        self.assertEqual(r.new_done, 0)
        self.assertEqual(r.passes[1], 1)
        self.assertEqual(r.next_word(), (1, "recheck"))
        self.assertEqual(r.grade(1, engine.RATING_KNOW), "learned")
        self.assertEqual(r.new_done, 1)
        self.assertTrue(r.finished)

    def test_new_word_fuzzy_comes_back_then_learns(self):
        r = self._round(new=(1,), due=())
        self.assertEqual(r.next_word(), (1, "new"))
        self.assertEqual(r.grade(1, engine.RATING_FUZZY), "new_fuzzy")
        self.assertEqual(r.passes[1], 0)
        self.assertEqual(r.new_done, 0)
        self.assertEqual(r.next_word(), (1, "recheck"))
        self.assertEqual(r.grade(1, engine.RATING_KNOW), "confirm_again")
        self.assertEqual(r.new_done, 0)
        self.assertEqual(r.next_word(), (1, "recheck"))
        self.assertEqual(r.grade(1, engine.RATING_KNOW), "learned")
        self.assertEqual(r.new_done, 1)
        self.assertTrue(r.finished)

    def test_new_word_unknown_restarts(self):
        r = self._round(new=(1,), due=())
        self.assertEqual(r.next_word(), (1, "new"))
        self.assertEqual(r.grade(1, engine.RATING_UNKNOWN), "new_retry")
        self.assertEqual(r.passes[1], 0)
        self.assertEqual(r.new_done, 0)
        self.assertEqual(r.next_word(), (1, "recheck"))
        self.assertEqual(r.grade(1, engine.RATING_KNOW), "confirm_again")
        self.assertEqual(r.new_done, 0)
        self.assertEqual(r.next_word(), (1, "recheck"))
        self.assertEqual(r.grade(1, engine.RATING_KNOW), "learned")
        self.assertEqual(r.new_done, 1)

    def test_fuzzy_resets_confirmation(self):
        r = self._round(new=(1,), due=(), first_sight=set())
        r.next_word()
        self.assertEqual(r.grade(1, engine.RATING_KNOW), "confirm_again")
        self.assertEqual(r.passes[1], 1)
        r.next_word()
        self.assertEqual(r.grade(1, engine.RATING_FUZZY), "fuzzy_again")
        self.assertEqual(r.passes[1], 0)
        r.next_word()
        self.assertEqual(r.grade(1, engine.RATING_KNOW), "confirm_again")
        self.assertEqual(r.passes[1], 1)

    def test_repeated_fuzzy_settles_for_tomorrow(self):
        r = self._round(new=(1,), due=())
        r.next_word()
        r.grade(1, engine.RATING_FUZZY)
        self.assertEqual(r.next_word(), (1, "recheck"))
        self.assertEqual(r.grade(1, engine.RATING_FUZZY), "fuzzy_again")
        self.assertEqual(r.new_done, 0)
        self.assertEqual(r.next_word(), (1, "recheck"))
        self.assertEqual(r.grade(1, engine.RATING_FUZZY), "learned_fuzzy")
        self.assertEqual(r.new_done, 1)
        self.assertTrue(r.finished)

    def test_failed_new_word_does_not_repeat_at_once(self):
        # A round of three: failing one card must move on to another word.
        r = self._round(new=(1, 2, 3), due=())
        first, _ = r.next_word()
        self.assertEqual(r.grade(first, engine.RATING_UNKNOWN), "new_retry")
        second, _ = r.next_word()
        self.assertNotEqual(second, first)
        third, _ = r.next_word()
        self.assertNotIn(third, (first, second))
        # and the failed word is back once the others were seen
        self.assertEqual(r.pending[first], 1)
        fourth, _ = r.next_word()
        self.assertEqual(fourth, first)

    def test_struggling_words_do_not_starve_new_words(self):
        # Three words that keep coming back unknown must not lock the round:
        # fresh new words still get drawn instead of cycling the same three.
        r = self._round(new=(1, 2, 3, 4, 5), due=())
        seen = set()
        for _ in range(10):
            picked = r.next_word(random.Random(1))
            self.assertIsNotNone(picked)
            wid, _kind = picked
            seen.add(wid)
            r.grade(wid, engine.RATING_UNKNOWN)
        self.assertEqual(seen, {1, 2, 3, 4, 5})

    def test_pending_does_not_starve_due_reviews(self):
        r = self._round(new=(1, 2, 3), due=(9,))
        first, _ = r.next_word()
        self.assertEqual(first, 9)   # reviews still come first
        self.assertEqual(r.grade(9, engine.RATING_UNKNOWN), "due_fail_again")
        # Keep failing everything that comes back; the other words still show.
        seen = {9}
        for _ in range(12):
            picked = r.next_word(random.Random(1))
            if picked is None:
                break
            wid, _kind = picked
            seen.add(wid)
            r.grade(wid, engine.RATING_UNKNOWN)
        self.assertEqual(seen, {1, 2, 3, 9})

    def test_new_word_window_caps_active_words(self):
        # A timed retry now frees a slot, but the simultaneous limit remains.
        r = self._round(new=tuple(range(1, 21)), due=())
        seen = set()
        for _ in range(60):
            picked = r.next_word(random.Random(1))
            self.assertIsNotNone(picked)
            wid, _kind = picked
            seen.add(wid)
            self.assertLessEqual(len(seen) - r.new_done, engine.NEW_ACTIVE_LIMIT)
            r.grade(wid, engine.RATING_UNKNOWN)
        self.assertEqual(len(seen), 20)
        self.assertTrue(r.finished)
        self.assertIsNone(r.next_word())

    def test_know_frees_a_slot_for_the_next_new_word(self):
        r = self._round(new=tuple(range(1, 21)), due=())
        seen = set()
        for _ in range(30):
            picked = r.next_word(random.Random(1))
            wid, _kind = picked
            seen.add(wid)
            r.grade(wid, engine.RATING_UNKNOWN)
            if len(seen) == engine.NEW_ACTIVE_LIMIT:
                break
        self.assertEqual(len(seen), engine.NEW_ACTIVE_LIMIT)
        target = None
        freed = False
        for _ in range(40):
            picked = r.next_word(random.Random(1))
            self.assertIsNotNone(picked)
            wid, kind = picked
            if kind != "recheck":
                r.grade(wid, engine.RATING_UNKNOWN)
                continue
            if target is None:
                target = wid
            if wid != target:
                r.grade(wid, engine.RATING_UNKNOWN)
                continue
            action = r.grade(wid, engine.RATING_KNOW)
            if action == "learned":
                freed = True
                break
            self.assertEqual(action, "confirm_again")
        self.assertTrue(freed)
        fresh_seen = False
        for _ in range(20):
            picked = r.next_word(random.Random(1))
            self.assertIsNotNone(picked)
            wid, kind = picked
            if kind == "new":
                self.assertNotIn(wid, seen)
                fresh_seen = True
                break
            r.grade(wid, engine.RATING_UNKNOWN)
        self.assertTrue(fresh_seen)

    def test_repeated_unknown_lengthens_recheck_gap(self):
        r = self._round(new=(1,), due=())
        self.assertEqual(r.next_word(), (1, "new"))
        self.assertEqual(r.grade(1, engine.RATING_UNKNOWN), "new_retry")
        self.assertEqual(r.pending[1], engine.CHECK_GAP)
        self.assertEqual(r.next_word(), (1, "recheck"))
        self.assertEqual(r.grade(1, engine.RATING_UNKNOWN), "new_retry")
        self.assertEqual(r.pending[1], engine.CHECK_GAP_LONG)
        self.assertEqual(r.next_word(), (1, "recheck"))
        self.assertEqual(r.grade(1, engine.RATING_UNKNOWN), "deferred")
        self.assertNotIn(1, r.pending)

    def test_due_word_passes_advance_one_step(self):
        r = self._round(new=(), due=(9, 8))
        self.assertEqual(r.next_word(), (9, "due"))
        self.assertEqual(r.grade(9, engine.RATING_KNOW), "due_ok")
        self.assertEqual(r.next_word(), (8, "due"))
        self.assertEqual(r.due_done, 1)

    def test_due_word_fuzzy_finishes_without_relearn(self):
        r = self._round(new=(), due=(9,))
        r.next_word()
        self.assertEqual(r.grade(9, engine.RATING_FUZZY), "due_fuzzy")
        self.assertEqual(r.due_done, 1)
        self.assertTrue(r.finished)

    def test_failed_review_comes_back_twice_then_gives_up(self):
        r = self._round(new=(), due=(9,))
        r.next_word()
        self.assertEqual(r.grade(9, engine.RATING_UNKNOWN), "due_fail_again")
        self.assertEqual(r.next_word(), (9, "relearn"))
        self.assertEqual(r.grade(9, engine.RATING_UNKNOWN), "due_fail_again")
        self.assertEqual(r.next_word(), (9, "relearn"))
        self.assertEqual(r.grade(9, engine.RATING_UNKNOWN), "due_fail")
        self.assertEqual(r.due_done, 1)

    def test_relearn_pass_ends_the_word(self):
        r = self._round(new=(), due=(9,))
        r.next_word()
        r.grade(9, engine.RATING_UNKNOWN)
        r.next_word()
        self.assertEqual(r.grade(9, engine.RATING_KNOW), "relearn_ok")
        self.assertEqual(r.due_done, 1)
        self.assertTrue(r.finished)

    def test_relearn_fuzzy_ends_the_word(self):
        r = self._round(new=(), due=(9,))
        r.next_word()
        r.grade(9, engine.RATING_UNKNOWN)
        r.next_word()
        self.assertEqual(r.grade(9, engine.RATING_FUZZY), "relearn_fuzzy")
        self.assertEqual(r.due_done, 1)
        self.assertTrue(r.finished)

    def test_progress_counts_both_pools(self):
        r = self._round(new=(1, 2), due=(9,))
        self.assertEqual((r.new_total, r.due_total, r.total), (2, 1, 3))
        self.assertEqual(r.progress, 0)

    def test_seen_ids_and_summary(self):
        r = self._round(new=(1,), due=())
        r.next_word()
        r.grade(1, engine.RATING_FUZZY)
        r.next_word()
        r.grade(1, engine.RATING_KNOW)
        r.next_word()
        r.grade(1, engine.RATING_KNOW)
        self.assertEqual(r.seen_ids, [1])
        self.assertEqual(r.summary(), "新词 1/1 · 复习 0/0 · 正确率 67%")

    def test_state_round_trip_keeps_the_place(self):
        r = self._round(new=(1, 2), due=(9,))
        r.next_word()
        r.grade(1, engine.RATING_FUZZY)   # waiting for the recheck
        r.next_word()             # draws something else
        saved = r.to_state()
        restored = engine.Round.from_state(saved)
        self.assertEqual(restored.new_total, r.new_total)
        self.assertEqual(restored.due_total, r.due_total)
        self.assertEqual(restored.passes, r.passes)
        self.assertEqual(restored.pending, r.pending)
        self.assertEqual(restored.progress, r.progress)
        self.assertEqual(restored.to_state(), saved)
        # the re-check still arrives, exactly once per remaining draw
        seen = []
        for _ in range(6):
            picked = restored.next_word()
            if picked is None:
                break
            seen.append(picked)
        self.assertIn(1, [wid for wid, _kind in seen])
        self.assertEqual(restored.to_state()["pending"], {})


class PlanTests(unittest.TestCase):
    def test_reviews_eat_the_budget_first(self):
        # 40 due, the user asks for 20 cards: all of them are reviews.
        self.assertEqual(engine.plan_round(20, 40, 5000), (20, 0))
        # later the same day 20 are still due, asking 50 gives 20 + 30 new.
        self.assertEqual(engine.plan_round(50, 20, 5000), (20, 30))
        # nothing due: the whole budget goes to new words.
        self.assertEqual(engine.plan_round(20, 0, 5000), (0, 20))
        # the daily cap trims only the new part.
        self.assertEqual(engine.plan_round(50, 20, 5000, 5), (20, 5))
        # an empty library yields nothing.
        self.assertEqual(engine.plan_round(20, 0, 0), (0, 0))

    def test_suggestion_always_covers_reviews(self):
        self.assertEqual(engine.suggest_round(0, 20, 5000), 20)
        self.assertEqual(engine.suggest_round(40, 20, 5000), 60)
        # the daily cap trims only the new part
        self.assertEqual(engine.suggest_round(40, 20, 5000, 5), 45)
        # not enough unlearned words left
        self.assertEqual(engine.suggest_round(40, 20, 5), 45)
        self.assertEqual(engine.suggest_round(40, 20, 0), 40)
        for due in (0, 7, 40, 300):
            self.assertGreaterEqual(engine.suggest_round(due, 20, 5000), due)


class DockTests(unittest.TestCase):
    work = (0, 0, 1920, 1040)

    def test_edges_are_detected(self):
        self.assertEqual(engine.pick_dock_edge(0, 300, 428, 166, self.work, 30), "left")
        self.assertEqual(engine.pick_dock_edge(1492, 300, 428, 166, self.work, 30), "right")
        self.assertEqual(engine.pick_dock_edge(500, 0, 428, 166, self.work, 30), "top")
        self.assertEqual(engine.pick_dock_edge(500, 874, 428, 166, self.work, 30), "bottom")

    def test_far_from_edges_does_not_dock(self):
        self.assertIsNone(engine.pick_dock_edge(500, 400, 428, 166, self.work, 30))

    def test_corner_picks_nearest(self):
        self.assertEqual(engine.pick_dock_edge(0, 0, 428, 166, self.work, 30), "left")
        self.assertEqual(engine.pick_dock_edge(1500, 700, 428, 166, self.work, 30), "right")
        self.assertEqual(engine.pick_dock_edge(1480, 870, 428, 166, self.work, 30), "bottom")
        self.assertEqual(engine.pick_dock_edge(700, -10, 428, 166, self.work, 30), "top")

    def test_snap_tolerance(self):
        self.assertIsNone(engine.pick_dock_edge(31, 300, 428, 166, self.work, 30))
        self.assertEqual(engine.pick_dock_edge(30, 300, 428, 166, self.work, 30), "left")

    def test_pushed_past_an_edge_still_docks(self):
        # Dragging by the middle to the screen border pushes most of the card
        # off-screen; the overshoot must still register as a dock request.
        self.assertEqual(engine.pick_dock_edge(-200, 300, 428, 166, self.work, 30), "left")
        self.assertEqual(engine.pick_dock_edge(1700, 300, 428, 166, self.work, 30), "right")
        self.assertEqual(engine.pick_dock_edge(500, -120, 428, 166, self.work, 30), "top")
        self.assertEqual(engine.pick_dock_edge(500, 1000, 428, 166, self.work, 30), "bottom")

    def test_overshoot_picks_the_edge_most_past(self):
        # Right and bottom both overshot: the deeper one wins.
        self.assertEqual(engine.pick_dock_edge(1640, 950, 428, 166, self.work, 30), "right")
        self.assertEqual(engine.pick_dock_edge(1500, 1010, 428, 166, self.work, 30), "bottom")


class ImportTests(unittest.TestCase):
    def test_tab_and_pipe_formats(self):
        report = parse_text(
            "abandon\t/əˈbændən/\t放弃；抛弃\n"
            "accurate | /ˈækjərət/ | 准确的 | It is accurate.\n"
        )
        self.assertEqual(len(report.rows), 2)
        first = report.rows[0]
        self.assertEqual(first.term, "abandon")
        self.assertEqual(first.meaning, "放弃；抛弃")
        self.assertEqual(first.phonetic, "/əˈbændən/")
        self.assertEqual(report.rows[1].example, "It is accurate.")

    def test_comma_meaning_list(self):
        report = parse_text("benefit, 益处, 使受益\n")
        self.assertEqual(len(report.rows), 1)
        self.assertEqual(report.rows[0].meaning, "益处，使受益")

    def test_phonetic_without_slashes(self):
        report = parse_text(
            "abandon ab-AN-don 放弃\n"
            "accurate\tab-AN-don\t准确的\t准确的例句\n"
        )
        self.assertEqual(report.rows[0].phonetic, "ab-AN-don")
        self.assertEqual(report.rows[0].meaning, "放弃")
        self.assertEqual(report.rows[1].meaning, "准确的")
        self.assertEqual(report.rows[1].example, "准确的例句")

    def test_single_space_phonetic(self):
        report = parse_text("abandon /əˈbændən/ 放弃\n")
        self.assertEqual(report.rows[0].phonetic, "/əˈbændən/")
        self.assertEqual(report.rows[0].meaning, "放弃")

    def test_multiple_chinese_meanings_by_spaces(self):
        report = parse_text(
            "abandon2 放弃 抛弃\n"
            "abandon\t/əˈbændən/\t放弃；抛弃\n"
        )
        self.assertEqual(report.rows[0].meaning, "放弃，抛弃")
        self.assertEqual(report.rows[0].phonetic, "")
        self.assertEqual(report.rows[1].phonetic, "/əˈbændən/")
        self.assertEqual(report.rows[1].meaning, "放弃；抛弃")

    def test_empty_phonetic_column(self):
        report = parse_text(
            "abandon\t\t放弃\n"
            "accurate\t\tto be exact\n"
        )
        self.assertEqual(len(report.rows), 2)
        self.assertEqual(report.rows[0].phonetic, "")
        self.assertEqual(report.rows[0].meaning, "放弃")
        self.assertEqual(report.rows[1].meaning, "to be exact")

    def test_csv_with_phonetic_column(self):
        from qw.importer import parse_csv_file

        path = Path(__file__).resolve().parent / "_tmp_import.csv"
        path.write_text("word,phonetic,meaning\nabandon,ab-AN-don,放弃\n",
                        encoding="utf-8")
        try:
            report = parse_csv_file(path)
        finally:
            path.unlink(missing_ok=True)
        self.assertEqual(len(report.rows), 1)
        self.assertEqual(report.rows[0].phonetic, "ab-AN-don")
        self.assertEqual(report.rows[0].meaning, "放弃")

    def test_minimum_two_fields_and_space_fallback(self):
        report = parse_text("agenda\t议程\nabandon 放弃\n")
        self.assertEqual([r.term for r in report.rows], ["agenda", "abandon"])
        self.assertEqual(report.rows[1].meaning, "放弃")

    def test_header_bom_and_numbering(self):
        text = "\ufeff单词\t音标\t释义\n1. abandon\t/i/\t放弃\n"
        report = parse_text(text)
        self.assertEqual(len(report.rows), 1)
        self.assertEqual(report.rows[0].term, "abandon")

    def test_errors_and_duplicates(self):
        report = parse_text("abandon\t放弃\nabandon\t放弃\nonlyword\n")
        self.assertEqual(len(report.rows), 1)
        self.assertEqual(len(report.errors), 2)
        self.assertEqual(parse_text("\n\n").rows, [])


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        # Keep temp files inside the workspace: the platform temp area may be
        # read-only under the DSH sandbox.
        self.tmp = Path(__file__).resolve().parent / f"_tmp_{uuid.uuid4().hex}"
        self.tmp.mkdir(parents=True)
        self.db = Database(self.tmp / "words.db")

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_add_duplicate_update(self):
        wid = self.db.add_word("abandon", "放弃", "/əˈbændən/")
        with self.assertRaises(DuplicateWord):
            self.db.add_word("Abandon", "抛弃")
        self.assertEqual(self.db.count(), 1)
        self.db.update_word(wid, term="Abandon", meaning="放弃；抛弃")
        self.assertEqual(self.db.get(wid).term, "Abandon")
        self.assertEqual(self.db.get(wid).meaning, "放弃；抛弃")

    def test_learn_and_review_stats(self):
        wid = self.db.add_word("abandon", "放弃")
        self.assertEqual(self.db.stats().learned, 0)
        now = time.time()
        self.db.mark_learned(wid, next_due_at=now + 86400)
        word = self.db.get(wid)
        self.assertTrue(word.learned)
        self.assertEqual((word.step, round(word.weight, 2)), (1, 1.0))
        self.assertAlmostEqual(word.next_due_at, now + 86400, delta=2)

        self.db.record_review(
            wid, False, engine.adjust_weight(1.0, engine.RATING_UNKNOWN), now
        )
        self.db.record_review(
            wid, True, engine.adjust_weight(1.8, engine.RATING_KNOW), now
        )
        word = self.db.get(wid)
        self.assertEqual((word.fail_count, word.pass_count), (1, 1))
        self.assertAlmostEqual(word.weight, 1.8 * 0.55)
        stats = self.db.stats()
        self.assertEqual(stats.today_reviews, 2)
        self.assertEqual(stats.today_passes, 1)
        self.assertEqual(stats.learned, 1)
        self.assertEqual(stats.new, 0)
        self.assertAlmostEqual(stats.accuracy, 0.5)
        self.assertAlmostEqual(stats.today_accuracy, 0.5)

        daily = self.db.daily(7, now)
        self.assertEqual(len(daily), 7)
        self.assertEqual(daily[-1]["total"], 2)
        self.assertEqual(daily[-1]["passed"], 1)

    def test_learned_ids_today_and_all(self):
        today_id = self.db.add_word("today", "今天")
        old_id = self.db.add_word("old", "以前")
        self.db.add_word("fresh", "新词")
        now = time.time()
        self.db.mark_learned(today_id, ts=now)
        self.db.mark_learned(old_id, ts=now - 2 * 86400)
        self.assertEqual(self.db.learned_ids(), [today_id, old_id])
        self.assertEqual(self.db.learned_ids(today=True), [today_id])
        stats = self.db.stats(now)
        self.assertEqual((stats.today_learned, stats.learned), (1, 2))
        self.db.mark_unlearned(today_id)
        self.assertEqual(self.db.learned_ids(today=True), [])
        self.assertEqual(self.db.learned_ids(), [old_id])

    def test_apply_lexicon_update_keeps_progress(self):
        scrutiny = self.db.add_word("scrutiny", "旧释义", "/ˈskruːtini/", tag="ielts")
        abandon = self.db.add_word(
            "abandon", "放弃；抛弃", "/əˈbændən_old/",
            example="They had to abandon the plan.",
        )
        custom = self.db.add_word("custom", "自定义", "/test/", tag="custom")
        self.db.mark_learned(scrutiny)
        self.db.update_word(scrutiny, homophone="思克鲁提尼")
        before = self.db.get(scrutiny)
        updated = self.db.apply_lexicon_update(
            {
                "scrutiny": ("/ˈskrutəni/", "n. 细察；调查"),
                "abandon": ("/WRONG/", "不应使用"),
            },
            {"abandon": "/əˈbændən/"},
        )
        self.assertEqual(updated, 2)
        word = self.db.get(scrutiny)
        self.assertEqual((word.phonetic, word.meaning), ("/ˈskrutəni/", "n. 细察；调查"))
        self.assertEqual(word.homophone, "思克鲁提尼")
        self.assertEqual(word.learned_at, before.learned_at)
        self.assertEqual(word.weight, before.weight)
        starter = self.db.get(abandon)
        self.assertEqual(starter.phonetic, "/əˈbændən/")
        self.assertEqual(starter.meaning, "放弃；抛弃")
        self.assertEqual(starter.example, "They had to abandon the plan.")
        other = self.db.get(custom)
        self.assertEqual((other.phonetic, other.meaning, other.tag),
                         ("/test/", "自定义", "custom"))

    def test_backup_and_reset_library(self):
        wid = self.db.add_word("keep", "保持")
        self.db.mark_learned(wid)
        snap = self.db.backup_to(self.tmp / "snap.db")
        self.assertTrue(snap.exists())
        copy = Database(snap)
        try:
            self.assertEqual((copy.count(), copy.stats().learned), (1, 1))
        finally:
            copy.close()
        self.db.reset_library()
        self.assertEqual(self.db.count(), 0)
        self.assertEqual(self.db.stats().learned, 0)
        self.assertEqual(self.db.meta_get("seeded"), None)
        # after a wipe the starter list seeds again
        self.assertEqual(self.db.seed([("alpha", "/\u02c8\u00e6lf\u0259/", "阿尔法", "")]), 1)

    def test_reset_progress_keeps_words(self):
        wid = self.db.add_word("abandon", "放弃")
        self.db.mark_learned(wid)
        self.db.record_review(wid, False, 1.8)
        self.db.reset_progress()
        word = self.db.get(wid)
        self.assertFalse(word.learned)
        self.assertEqual(word.weight, 1.0)
        self.assertEqual(self.db.count(), 1)
        self.assertEqual(self.db.stats().today_reviews, 0)

    def test_delete_cascades_reviews(self):
        wid = self.db.add_word("abandon", "放弃")
        self.db.mark_learned(wid)
        self.db.record_review(wid, True, 0.55)
        self.db.delete_words([wid])
        self.assertEqual(self.db.count(), 0)
        self.assertEqual(
            self.db.conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0], 0
        )

    def test_search_and_filters(self):
        self.db.add_word("abandon", "放弃", "/əˈbændən/")
        self.db.add_word("benefit", "益处")
        self.db.mark_learned(self.db.get_by_term("benefit").id)
        self.assertEqual(len(self.db.list_words("aban")), 1)
        self.assertEqual(len(self.db.list_words("放弃")), 1)
        self.assertEqual(len(self.db.list_words(status="learned")), 1)
        self.assertEqual(len(self.db.list_words(status="new")), 1)
        self.assertEqual(len(self.db.list_words(tag="ielts")), 0)
        self.assertEqual(len(self.db.list_words()), 2)

    def test_seed_runs_once(self):
        rows = [("a", "", "一", ""), ("b", "", "二", "")]
        self.assertEqual(self.db.seed(rows), 2)
        self.assertEqual(self.db.seed(rows), 0)
        self.assertEqual(self.db.count(), 2)

    def test_homophone_can_be_overridden(self):
        wid = self.db.add_word("basis", "基础", "/\u02c8beisis/", homophone="贝C斯")
        self.assertEqual(self.db.get(wid).homophone, "贝C斯")
        self.db.update_word(wid, homophone="贝西斯")
        self.assertEqual(self.db.get(wid).homophone, "贝西斯")
        self.assertEqual(self.db.get_by_term("basis").homophone, "贝西斯")

    def test_old_database_gains_homophone_column(self):
        path = self.tmp / "old.db"
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE words (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "term TEXT NOT NULL, phonetic TEXT NOT NULL DEFAULT '', "
            "meaning TEXT NOT NULL, example TEXT NOT NULL DEFAULT '', "
            "tag TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, "
            "updated_at REAL NOT NULL, seen_count INTEGER NOT NULL DEFAULT 0, "
            "learned_at REAL, pass_count INTEGER NOT NULL DEFAULT 0, "
            "fail_count INTEGER NOT NULL DEFAULT 0, "
            "weight REAL NOT NULL DEFAULT 1.0, last_review_at REAL)"
        )
        conn.commit()
        conn.close()
        old = Database(path)
        cols = {row["name"] for row in old.conn.execute("PRAGMA table_info(words)")}
        self.assertIn("homophone", cols)
        old.close()

    def test_record_review_keeps_due_date_when_omitted(self):
        wid = self.db.add_word("keep", "保持")
        due = time.time() + 86400 * 7
        self.db.mark_learned(wid, next_due_at=due)
        self.db.record_review(wid, True, 1.0)
        self.assertAlmostEqual(self.db.get(wid).next_due_at, due, delta=2)

    def test_reset_clears_the_ladder(self):
        wid = self.db.add_word("ladder", "阶梯")
        self.db.mark_learned(wid, next_due_at=time.time() + 3600)
        self.db.record_review(wid, True, 1.0, step=3,
                              next_due_at=time.time() + 86400 * 7)
        self.assertEqual(self.db.get(wid).step, 3)
        self.db.reset_progress()
        word = self.db.get(wid)
        self.assertEqual((word.step, word.next_due_at), (0, None))

    def test_daily_counter_rolls_over_at_midnight(self):
        day = "2026-12-14"
        self.assertEqual(self.db.daily_used(day), 0)
        self.assertEqual(self.db.bump_daily(day, 5), 5)
        self.assertEqual(self.db.daily_used(day), 5)
        # A new day starts from zero instead of inheriting yesterday's total.
        self.assertEqual(self.db.daily_used("2026-12-15"), 0)
        self.assertEqual(self.db.bump_daily("2026-12-15", 2), 2)
        self.assertEqual(self.db.daily_used("2026-12-15"), 2)

    def test_mark_learned_defaults_to_tomorrow(self):
        wid = self.db.add_word("tomorrow", "明天")
        now = time.time()
        self.db.mark_learned(wid, ts=now)
        self.assertAlmostEqual(self.db.get(wid).next_due_at, now + 86400,
                               delta=2)
        self.assertNotIn(wid, self.db.due_ids(now))

    def test_mark_learned_takes_weight_and_step(self):
        wid = self.db.add_word("familiar", "熟悉")
        now = time.time()
        self.db.mark_learned(wid, ts=now, next_due_at=now + 86400 * 3,
                             step=2, weight=0.55)
        word = self.db.get(wid)
        self.assertEqual((word.step, word.weight), (2, 0.55))
        self.assertAlmostEqual(word.next_due_at, now + 86400 * 3, delta=2)

    def test_set_weight_only_touches_weight(self):
        wid = self.db.add_word("unsure", "不确定")
        self.db.set_weight(wid, 1.25)
        word = self.db.get(wid)
        self.assertEqual(word.weight, 1.25)
        self.assertFalse(word.learned)

    def test_reset_word_progress_restarts_the_ladder(self):
        wid = self.db.add_word("hard", "难")
        now = time.time()
        self.db.mark_learned(wid, next_due_at=now + 86400 * 18)
        self.db.record_review(wid, True, 0.6, step=4,
                              next_due_at=now + 86400 * 18)
        self.db.reset_word_progress([wid])
        word = self.db.get(wid)
        self.assertEqual((word.step, round(word.weight, 2)), (1, 1.0))
        self.assertIn(wid, self.db.due_ids(now + 1))
        # unlearned words are left alone
        other = self.db.add_word("fresh", "新")
        self.db.reset_word_progress([other])
        self.assertEqual(self.db.get(other).step, 0)

    def test_reset_progress_clears_saved_round(self):
        self.db.meta_set("round_state", "{}")
        self.db.meta_set("new_day", "2026-12-14")
        self.db.meta_set("new_count", "9")
        self.db.reset_progress()
        self.assertFalse(self.db.meta_get("round_state"))
        self.assertFalse(self.db.meta_get("new_count"))

    def test_due_queue_follows_the_schedule(self):
        now = time.time()
        early = self.db.add_word("early", "早")
        late = self.db.add_word("late", "晚")
        self.db.mark_learned(early, next_due_at=now - 60)
        self.db.mark_learned(late, next_due_at=now + 86400 * 3)
        self.assertEqual(self.db.due_ids(now), [early])
        self.assertEqual(self.db.due_count(now), 1)
        self.assertEqual(self.db.due_ids(now + 86400 * 4), [early, late])
        terms = [r["term"] for r in self.db.upcoming(2)]
        self.assertEqual(terms, ["early", "late"])

    def test_pick_new_ids_prefers_unseen_words(self):
        seen = self.db.add_word("seen", "见过")
        unseen = self.db.add_word("unseen", "没见过")
        self.db.bump_seen(seen)
        picked = self.db.pick_new_ids(1, random.Random(1))
        self.assertEqual(picked, [unseen])
        self.assertEqual(sorted(self.db.pick_new_ids(5)), sorted([seen, unseen]))
        self.assertEqual(self.db.unseen_ids([seen, unseen]), {unseen})

    def test_hardest_words_come_from_the_round(self):
        easy = self.db.add_word("easy", "易")
        hard = self.db.add_word("hard", "难")
        self.db.mark_learned(easy)
        self.db.mark_learned(hard)
        self.db.record_review(hard, False, 1.8)
        rows = self.db.hardest([easy, hard])
        self.assertEqual(rows[0]["term"], "hard")
        self.assertAlmostEqual(rows[0]["weight"], 1.8)
        self.assertEqual(self.db.hardest([]), [])

    def test_bulk_add_skips_duplicates(self):
        rows = [
            ("alpha", "/a/", "一", ""),
            ("alpha", "", "二", ""),
            ("beta", "", "三", ""),
        ]
        self.assertEqual(self.db.bulk_add(rows, tag="test"), (2, 1, 0))
        self.assertEqual(self.db.count(), 2)
        self.assertEqual(self.db.get_by_term("alpha").meaning, "一")
        self.assertEqual(self.db.get_by_term("alpha").tag, "test")


class BundledDataTests(unittest.TestCase):
    def test_ielts_wordlist_is_complete(self):
        path = Path(__file__).resolve().parents[1] / "data" / "ielts.tsv"
        report = parse_file(path)
        self.assertGreater(len(report.rows), 4000)
        self.assertEqual(len(report.errors), 0)
        self.assertTrue(all(row.meaning for row in report.rows))
        self.assertTrue(all("\t" not in row.meaning for row in report.rows))
        self.assertGreater(sum(1 for row in report.rows if row.phonetic), 4000)


class ThemeTests(unittest.TestCase):
    def tearDown(self):
        theme.apply("dark")

    def test_light_and_dark_round_trip(self):
        self.assertEqual(theme.apply("light"), "light")
        self.assertEqual(theme.MODE, "light")
        self.assertEqual(theme.BG, theme.LIGHT["BG"])
        self.assertEqual(theme.FG, theme.LIGHT["FG"])
        self.assertEqual(theme.apply("dark"), "dark")
        self.assertEqual(theme.BG, theme.DARK["BG"])
        self.assertEqual(theme.FG, theme.DARK["FG"])

    def test_unknown_name_falls_back_to_dark(self):
        self.assertEqual(theme.apply("solarized"), "dark")
        self.assertEqual(theme.SURFACE, theme.DARK["SURFACE"])

    def test_palettes_define_the_same_keys(self):
        self.assertEqual(set(theme.DARK), set(theme.LIGHT))

    def test_lift_follows_the_theme(self):
        theme.apply("dark")
        self.assertEqual(theme.lift("#808080", 1.0).lower(), "#ffffff")
        theme.apply("light")
        self.assertEqual(theme.lift("#808080", 1.0).lower(), "#000000")

    def test_card_scale_is_clamped(self):
        self.assertEqual(theme.clamp_card_scale(0.1), theme.CARD_SCALE_MIN)
        self.assertEqual(theme.clamp_card_scale(5), theme.CARD_SCALE_MAX)
        self.assertEqual(theme.clamp_card_scale("bad"), 1.0)
        self.assertEqual(theme.clamp_card_scale(0.9), 0.9)


class GlossTests(unittest.TestCase):
    def test_single_words(self):
        self.assertEqual(homophone.gloss("/\u02c8glim\u0259/"), "格利默")
        self.assertEqual(homophone.gloss("/\u02c8bet\u0259/"), "贝特")

    def test_clusters_keep_their_vowel(self):
        # Preserve the /i:/ vowel in street, distinct from /treɪ/.
        self.assertEqual(homophone.gloss("/stri\u02d0t/"), "斯特里特")
        # consonant + yod merges too: 艾丘瑞特, not 艾克尤尔特.
        self.assertEqual(homophone.gloss("/\u02c8\u00e6kjur\u0259t/"), "艾丘瑞特")

    def test_initial_schwa_is_not_a(self):
        self.assertEqual(homophone.gloss("/\u0259\u02c8d\u0292end\u0259/"), "呃建德")

    def test_r_before_front_vowel_reads_rui(self):
        # /s\u0259\u02c8pres/ has no "lei" in it: 瑟普瑞斯, not 瑟普雷斯.
        self.assertEqual(homophone.gloss("/s\u0259\u02c8pres/"), "瑟普瑞斯")
        self.assertEqual(homophone.gloss("/red/"), "瑞德")
        self.assertEqual(homophone.gloss("/bred/"), "布瑞德")

    def test_ae_reads_like_ai(self):
        # e/e\u026a read as "A" (佩/费); \u00e6/a\u026a read as "ai" (派/凯).
        self.assertEqual(homophone.gloss("/pet/"), "佩特")
        self.assertEqual(homophone.gloss("/p\u00e6t/"), "派特")
        self.assertEqual(homophone.gloss("/h\u00e6nd/"), "汉德")

    def test_american_ipa_symbols(self):
        self.assertEqual(homophone.gloss("/ˈbɛtər/"), "贝特尔")
        self.assertEqual(homophone.gloss("/ɛʤ/"), "诶吉")
        self.assertEqual(homophone.gloss("/tɛr/"), "泰尔")
        self.assertEqual(homophone.gloss("/ʧeɪnʤ/"),
                         homophone.gloss("/tʃeɪndʒ/"))

    def test_diphthong_keeps_its_nasal(self):
        # Standard style: ai/en + 恩 instead of one fused syllable.
        self.assertEqual(homophone.gloss("/ta\u026am/"), "泰姆")
        self.assertEqual(homophone.gloss("/ne\u026am/"), "内姆")
        self.assertEqual(homophone.gloss("/ha\u028as/"), "豪斯")
        self.assertEqual(homophone.gloss("/ta\u028an/"), "陶恩")

    def test_empty_input(self):
        self.assertEqual(homophone.gloss(""), "")
        self.assertEqual(homophone.gloss("/"), "")


class MathSanityTest(unittest.TestCase):
    def test_weight_ratio(self):
        self.assertTrue(math.isclose(engine.weight_ratio(1.0), 1.0))


if __name__ == "__main__":
    unittest.main()
