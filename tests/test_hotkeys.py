"""Opt-in global shortcuts. Neither tests nor fixtures register system keys."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from qw.config import Config, DEFAULTS

if sys.platform == "win32":
    from app import QuietWords
    from qw.card import CardView
    from qw.hotkeys import PRESETS


class HotkeyConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "config.json"

    def test_fresh_install_and_factory_defaults(self):
        self.assertEqual(Config(self.path).get("hotkey_preset"), "off")
        self.assertEqual(DEFAULTS["hotkey_preset"], "off")
        cfg = Config(self.path)
        cfg.update(**DEFAULTS)
        cfg.set("hotkey_preset", "default")
        self.assertEqual(Config(self.path).get("hotkey_preset"), "default")

    def test_migrate_once_and_preserve_personal_choices(self):
        raw = dict(ui_rev=4, alpha=0.55, theme="dark", brief=False)
        for old, new in (("default", "off"), ("safe", "safe"), ("off", "off")):
            with self.subTest(old=old):
                raw["hotkey_preset"] = old
                self.path.write_text(json.dumps(raw), encoding="utf-8")
                cfg = Config(self.path)
                self.assertEqual(cfg.get("hotkey_preset"), new)
                self.assertEqual(Config(self.path).get("hotkey_preset"), new)
                for key in ("theme", "alpha", "brief"):
                    self.assertEqual(cfg.get(key), raw[key])
                cfg.set("hotkey_preset", "default")
                self.assertEqual(Config(self.path).get("hotkey_preset"), "default")

    def test_invalid_preset_falls_back_to_off(self):
        for value in ("unexpected", None, []):
            raw = dict(DEFAULTS, hotkey_preset=value)
            self.path.write_text(json.dumps(raw), encoding="utf-8")
            self.assertEqual(Config(self.path).get("hotkey_preset"), "off")


@unittest.skipUnless(sys.platform == "win32", "Windows app imports Win32")
class HotkeyControllerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.app = app = QuietWords.__new__(QuietWords)
        app.cfg = Config(Path(temp.name) / "config.json")
        app.root = Mock()
        app.log = Mock()
        app.card = Mock(app=app)
        app._hotkeys = app._hotkey_poll_job = app._hotkey_warn_job = None
        app._hotkey_status = {}
        factory = patch("app.HotkeyManager", autospec=True)
        self.manager = factory.start()
        self.addCleanup(factory.stop)

    def test_off_skips_both_worker_and_timer(self):
        app = self.app
        app._start_hotkeys()
        app._poll_hotkeys()
        self.manager.assert_not_called()
        app.root.after.assert_not_called()
        self.assertIn("Esc", CardView._hide_tip(app.card))
        app._onboarding_hint()
        self.assertNotIn("Ctrl+", app.card.set_hint.call_args.args[0])
        app._bind_keys()
        app.root.bind.assert_any_call("<space>", app._on_space)

    def test_enable_change_and_disable_release_every_registration(self):
        app = self.app
        app.root.after.side_effect = ["poll1", "poll2", "warn"]
        normal, safe = Mock(), Mock()
        self.manager.side_effect = [normal, safe]
        normal.status.return_value = {"toggle": True}
        safe.status.return_value = {"toggle": False}
        app.apply_hotkey_preset("default")
        normal.start.assert_called_once()
        self.assertIn(PRESETS["default"]["toggle"], CardView._hide_tip(app.card))
        app.apply_hotkey_preset("safe")
        normal.stop.assert_called_once()
        safe.start.assert_called_once()
        self.assertIn("Esc", CardView._hide_tip(app.card))
        app.apply_hotkey_preset("off")
        safe.stop.assert_called_once()
        self.assertEqual(self.manager.call_args_list,
                         [call(PRESETS["default"]), call(PRESETS["safe"])])
        self.assertEqual(app.root.after_cancel.call_args_list,
                         [call("poll1"), call("poll2"), call("warn")])
        self.assertIsNone(app._hotkeys)
        self.assertEqual(app.hotkey_status(), {})
        self.assertEqual(Config(app.cfg.path).get("hotkey_preset"), "off")

    def test_restore_off_settings_detaches_active_worker(self):
        app = self.app
        worker = self.manager.return_value
        worker.status.return_value = {"toggle": True}
        app.apply_hotkey_preset("safe")
        app.cfg = Config(app.cfg.path.with_name("restored.json"))
        app._start_hotkeys()
        worker.stop.assert_called_once()
        self.manager.assert_called_once()
        self.assertIsNone(app._hotkey_poll_job)

    def test_partial_failure_releases_worker(self):
        app = self.app
        worker = self.manager.return_value
        worker.status.side_effect = RuntimeError("Worker unavailable")
        app.apply_hotkey_preset("default")
        worker.stop.assert_called_once()
        self.assertIsNone(app._hotkeys)
        self.assertEqual(app.hotkey_status(), {})
