"""Small JSON-backed settings file (portable, human editable)."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

_UI_REV = 5

DEFAULTS: dict[str, Any] = {
    "theme": "light",
    "ui_rev": _UI_REV,
    "homophone": True,
    "round_size": 20,
    "daily_new": 0,
    "alpha": 0.9,
    "card_scale": 0.8,
    "topmost": True,
    "x": None,
    "y": None,
    "mode": "learn",
    "auto_hide": 0,
    "hotkey_preset": "off",
    "autostart": False,
    "brief": True,
    "dock": None,
    "dock_x": None,
    "dock_y": None,
    "panel_geometry": "",
}


class Config:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._data = dict(DEFAULTS)
        self.load()

    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.save()
            return
        except (OSError, ValueError):
            # A broken config must never stop the app from opening.
            return
        if not isinstance(raw, dict):
            return
        for key, value in raw.items():
            if key in DEFAULTS:
                self._data[key] = value
        try:
            rev = int(raw.get("ui_rev") or 0)
        except (TypeError, ValueError, OverflowError):
            rev = 4  # Preserve existing visual choices on unknown revisions.
        # 1.0.0 ships light, brief-on-hover, a smaller card and 90% alpha:
        # existing installs are switched once, then the user's own choice
        # wins again (ui_rev stops the migration repeating).
        if rev < 1:
            self._data["theme"] = "light"
        if rev < 2:
            self._data["brief"] = True
        if rev < 3:
            self._data["card_scale"] = 0.8
        if rev < 4:
            self._data["alpha"] = 0.9
        # Earlier releases saved "default" even when settings were never
        # opened. Only "safe" was unambiguously opted into on those builds.
        preset = self._data["hotkey_preset"]
        if preset not in ("off", "default", "safe") or (rev < 5 and preset == "default"):
            self._data["hotkey_preset"] = "off"
        if rev < _UI_REV:
            self._data["ui_rev"] = _UI_REV
            self.save()

    def get(self, key: str, default=None):
        return self._data.get(key, DEFAULTS.get(key, default))

    def set(self, key: str, value: Any, save: bool = True) -> None:
        self._data[key] = value
        if save:
            self.save()

    def update(self, **kwargs) -> None:
        self._data.update(kwargs)
        self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self._data, ensure_ascii=False, indent=2)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp, self.path)
        finally:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass
