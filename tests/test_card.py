"""Windows Tk regressions using transparent, off-screen cards and no user data."""
from __future__ import annotations

import ctypes
import sys
import unittest
from ctypes import wintypes
from types import SimpleNamespace
from unittest.mock import Mock, patch

if sys.platform == "win32":
    import tkinter as tk
    from qw import motion, theme, winutil
    from qw.card import CardView, NumberPopup, dock_tab_size


@unittest.skipUnless(sys.platform == "win32", "requires the Windows desktop")
class CardTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.overrideredirect(True)
        self.root.attributes("-alpha", 0)
        self.errors = []
        self.root.report_callback_exception = lambda _, error, tb: self.errors.append(error)
        self.word = SimpleNamespace(
            term="comparative advantage",
            phonetic="/kəmˈpærətɪv ədˈvæntɪdʒ/",
            homophone="比较优势的谐音" * 12,
            meaning="比较优势" * 20,
            example="A trade agreement can benefit both parties. " * 4,
        )
        self.app = Mock(root=self.root, busy=False, card_scale=0.8,
                        current=self.word, revealed=False, show_gloss=True,
                        _size_popup=None, _review_confirm=False)
        self.card = CardView(self.app)
        self.card._motion_enabled = False
        self.resize(self.card.w, self.card.h)

    def resize(self, w, h):
        self.root.geometry(f"{w}x{h}+-8000+-8000")
        self.root.deiconify()
        self.root.update()

    def tearDown(self):
        self.card.destroy()
        self.root.destroy()
        self.assertEqual(self.errors, [])

    def test_masked_word_and_clipped_answers(self):
        card = self.card
        card.render(self.word, False)
        self.assertFalse(card._meaning_tip())
        self.assertFalse(card._example_text())
        self.assertFalse(card.pass_btn.winfo_manager())
        self.app.revealed = True
        card.set_revealed(True)
        self.root.update()
        self.assertEqual(card._meaning_tip(), self.word.meaning)
        self.assertEqual(card._example_text(), self.word.example.strip())
        self.assertEqual(card.word.cget("text"), self.word.term)
        for widget in (card.word, card.meaning, card.example, card.gloss):
            self.assertLess(widget.winfo_x() + widget.winfo_width(), card.w)
        self.assertLessEqual(card.example.winfo_y() + card.example.winfo_height(),
                             card.pass_btn.winfo_y())

    def test_four_line_prompt_clears_buttons(self):
        card = self.card
        self.app.current = None
        card.set_empty("开始一轮", "今天到期复习 125 个\n建议 145 张：复习 125 + 新词 20"
                       "\n今日新词 10/999\n这一轮下去今天就是 123 个新词，明天会很累哦")
        card.set_actions("只复习 125 个", None, "建议 145 张", None, ("自定义", None))
        self.root.update()
        self.assertLessEqual(card.meaning.winfo_y() + card.meaning.winfo_height(),
                             card.more_btn.winfo_y())
        self.assertIn("明天", card.meaning.cget("text"))

    def test_short_and_long_custom_readings(self):
        self.word.phonetic = ""
        self.card.set_pronunciation(self.word)
        self.root.update()
        self.assertFalse(self.card.phonetic.winfo_ismapped())
        self.assertTrue(self.card.gloss.winfo_ismapped())
        self.assertIn(self.word.homophone, self.card._reading_tip())
        self.word.phonetic = "/aɪˈdiə/"
        self.word.homophone = "我的读法"
        self.card.set_pronunciation(self.word)
        self.assertEqual(self.card.gloss.cget("text"), "我的读法")
        self.word.homophone = ""
        self.card.set_pronunciation(self.word)
        self.assertEqual(self.card.gloss.cget("text"), "爱迪亚")
        self.app.show_gloss = False
        self.card.set_pronunciation(self.word)
        self.assertFalse(self.card.gloss.winfo_manager())

    def test_region_tracks_dock_and_expansion(self):
        card = self.card
        full = (-8000, -8000, card.w, card.h)
        hwnd = winutil.parent_hwnd(self.root.winfo_id())
        for edge in ("left", "top", "right", "bottom"):
            card.set_dock_view(edge, True)
            card.arrange(full, (-8000, -8000, *dock_tab_size(edge)), show=True)
            self.root.update()
            self.assertTrue(card.dock_frame.winfo_viewable())
            self.assertFalse(card.main.winfo_viewable())
            self.assertIsNone(card._pending_frame)
            card.set_dock_view(edge, False)
            card.arrange(full)
            self.root.update()
            self.assertTrue(card.main.winfo_viewable())
            self.assertFalse(card.strip.winfo_viewable())
            self.assertIsNone(card._pending_frame)
            rect = wintypes.RECT()
            region = winutil.user32.GetWindowRgnBox(hwnd, ctypes.byref(rect))
            self.assertEqual(region, 3)  # COMPLEXREGION, rounded corners
            self.assertEqual((rect.left, rect.top, rect.right, rect.bottom),
                             (0, 0, card.w, card.h))
            self.assertFalse(card._effects)

    def test_crossfade_waits_for_paint_and_keeps_fixed_mask(self):
        card = self.card
        card._motion_enabled = True
        full = (-8000, -8000, card.w, card.h)
        brief = (-7900, -7950, card.brief_w, card.brief_h)
        card.set_brief(True)
        card.arrange(full, brief, show=True)
        self.root.update()
        self.assertTrue(card.brief.winfo_viewable())
        # Record alpha writes but keep both offscreen surfaces transparent.
        card._opacity = 0.8
        frames = []
        def record_alpha(key, value):
            if value > 0:
                frames.append((value, card.main.winfo_viewable(),
                               card.main.winfo_width(), card.main.winfo_height()))

        with patch("qw.card.CardLayer", side_effect=OSError("unavailable")), \
                patch.object(self.root, "attributes", side_effect=record_alpha), \
                patch.object(card.strip, "attributes", return_value=0.8), \
                patch.object(winutil, "round_region", wraps=winutil.round_region) as shape:
            card.arrange(full)
            self.root.after(350, self.root.quit)
            self.root.mainloop()
            self.assertFalse(card.strip.winfo_viewable())
            self.assertFalse(card._effects)
            self.assertIsNone(card._frame_job)
            self.assertGreater(len(frames), 1)
            self.assertEqual(frames[-1][0], card._opacity)
            self.assertEqual(frames, sorted(frames))
            self.assertTrue(all(mapped and (w, h) == (card.w - 2, card.h - 2)
                                for _, mapped, w, h in frames))
            hwnd = winutil.parent_hwnd(self.root.winfo_id())
            self.assertFalse(any(call.args[0] == hwnd for call in shape.call_args_list))

    def test_zoom_keeps_the_docked_edge_and_lands_exactly(self):
        start = (-9, 32, 9, 88)
        end = (-342, 10, 342, 133)
        rects = [motion.interpolate(start, end, motion.spring(i / 40))
                 for i in range(41)]
        self.assertEqual((rects[0], rects[-1]), (start, end))
        self.assertTrue(all(x + w == 0 for x, _, w, _ in rects))
        widths = [r[2] for r in rects]
        self.assertEqual(widths, sorted(widths))
        self.assertGreater(widths[12] - widths[4], widths[36] - widths[28])

    def test_native_zoom_reverses_in_place_and_drops_old_answer(self):
        # Use the same import order as the executable (tray has a different
        # ctypes BITMAPINFO). Never send a frame to a physical monitor.
        from qw import tray
        card = self.card
        card.render(self.word, True)
        full = (-8000, -8000, card.w, card.h)
        brief = (-7900, -7950, card.brief_w, card.brief_h)
        card.set_brief(True)
        card.arrange(full, brief, show=True)
        self.root.update()
        card._motion_enabled = True
        card.arrange(full)
        self.root.update()
        opening = card._layer
        self.assertIsNotNone(opening)
        self.assertEqual((opening.start, opening.end), (brief, full))
        opening.draw(.6, 0)
        visual_rect = opening.rect
        self.assertEqual(opening.frame.pixels[3], 0)
        self.assertNotEqual(bytes(opening.frame.pixels[4*card.px(12):][:4]),
                            b"\0\0\0\xff")
        card.set_brief(True)
        card.arrange(full, brief)
        self.root.update()
        self.assertIsNone(opening.hwnd)
        self.assertIsNone(opening.source)
        closing = card._layer
        self.assertIsNotNone(closing)
        self.assertEqual(closing.start, visual_rect)
        self.assertFalse(card.main.winfo_viewable())
        self.assertEqual(len(closing.source.pixels), 4 * brief[2] * brief[3])
        card.withdraw()
        self.root.update()
        self.assertIsNone(closing.hwnd)
        self.assertIsNone(closing.frame)
        self.assertIsNone(card._frame_job)
        self.assertIsNone(card._layer)

    def test_zoom_finishes_on_real_card_and_can_be_interrupted(self):
        card = self.card
        card._motion_enabled = True
        full = (-8000, -8000, card.w, card.h)
        tab = (-8000, -7980, *dock_tab_size("left"))
        for interrupted in (False, True):
            card.set_dock_view("left", True)
            card.arrange(full, tab, show=True)
            self.root.update()
            card.set_dock_view("left", False)
            card.arrange(full)
            self.root.update()
            self.assertIsNotNone(card._layer)
            if interrupted:
                card.set_revealed(True)
            else:
                self.root.after(375, self.root.quit)
                self.root.mainloop()
            self.assertIsNone(card._layer)
            self.assertNotIn("window", card._effects)
            self.assertTrue(card.main.winfo_viewable())
            self.assertFalse(card.strip.winfo_viewable())
            card.withdraw()

    def test_change_strip_mode_before_first_map(self):
        card = self.card
        full = (-8000, -8000, card.w, card.h)
        card.set_brief(True)
        card.arrange(full, (-7900, -7950, card.brief_w, card.brief_h), show=True)
        card.set_dock_view("left", True)
        card.arrange(full, (-8000, -8000, *dock_tab_size("left")))
        self.root.update()
        self.assertTrue(card.dock_frame.winfo_viewable())
        self.assertIsNone(card._pending_frame)
        self.assertIsNone(card._paint_job)

    def test_hide_while_mapping_or_fading(self):
        card = self.card
        card._motion_enabled = True
        full = (-8000, -8000, card.w, card.h)
        brief = (-7900, -7950, card.brief_w, card.brief_h)
        for wait in (False, True):
            card.set_brief(True)
            card.arrange(full, brief, show=True)
            self.root.update()
            card.arrange(full)
            if wait:
                self.root.update()
            card.withdraw()
            self.root.update()
            self.assertFalse(card.strip.winfo_viewable())
            self.assertFalse(card.visible())
            self.assertIsNone(card._pending_frame)
            self.assertIsNone(card._paint_job)
            self.assertIsNone(card._frame_job)
            self.assertFalse(card._effects)

    def test_hide_cancels_overlays_and_pending_frames(self):
        card = self.card
        card._motion_enabled = True
        card.render(self.word, True)
        card._edit_gloss()
        # Saving a long custom hint must never write the ellipsis to the DB.
        self.assertEqual(card._gloss_popup.entry.get(), self.word.homophone)
        self.root.withdraw()
        self.root.update()
        self.assertFalse(card.editing_gloss)
        self.assertFalse(card._effects)
        self.assertEqual(float(self.root.attributes("-alpha")), 0)
        self.app.set_gloss_text.assert_not_called()
        self.resize(card.w, card.h)
        done = Mock()
        self.app._size_popup = NumberPopup(card, 20, done)
        self.root.withdraw()
        self.root.update()
        done.assert_called_once_with(None)
        self.app._size_popup = None

    def test_leave_during_grade_is_rechecked(self):
        self.app.busy = True
        self.card._check_pointer()
        self.assertIsNotNone(self.card._leave_job)
        self.card._cancel_leave()
        self.app.busy = False
        self.card._check_pointer()
        self.app.pointer_left.assert_called_once()
