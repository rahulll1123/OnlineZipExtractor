"""Atomic JSON settings store."""
from __future__ import annotations

import json
import os
import tempfile
import threading

from models.settings import AppSettings


class SettingsStore:
    def __init__(self, settings_file: str) -> None:
        self.settings_file = settings_file
        self._lock = threading.Lock()

    def load(self) -> AppSettings:
        with self._lock:
            try:
                with open(self.settings_file, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                return AppSettings.from_dict(raw)
            except (OSError, ValueError, TypeError):
                return AppSettings()

    def save(self, settings: AppSettings) -> None:
        with self._lock:
            parent = os.path.dirname(self.settings_file)
            os.makedirs(parent, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(settings.to_dict(), fh, indent=2)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, self.settings_file)
            except Exception:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
