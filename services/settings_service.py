"""Settings service: validation, persistence, recent URLs, and change notifications."""
from __future__ import annotations

import threading
from typing import Callable
from urllib.parse import parse_qsl, urlparse

from backend.security import SENSITIVE_QUERY_KEYS, redact_url, url_display_name
from models.settings import AppSettings, SETTING_SPECS, validate_settings
from persistence.paths import AppDataPaths
from persistence.settings_store import SettingsStore


def _has_sensitive_params(url: str) -> bool:
    try:
        parsed = urlparse(url.strip())
        if parsed.username or parsed.password:
            return True
        for k, _v in parse_qsl(parsed.query, keep_blank_values=True):
            kl = k.lower()
            if kl in SENSITIVE_QUERY_KEYS or kl.startswith(("x-amz-", "x-goog-")):
                return True
        return False
    except Exception:
        return True


class SettingsService:
    def __init__(self, paths: AppDataPaths, store: SettingsStore) -> None:
        self.paths = paths
        self.store = store
        self._lock = threading.RLock()
        self._settings = self.store.load()
        self._listeners: list[Callable[[AppSettings], None]] = []

    def get_settings(self) -> AppSettings:
        with self._lock:
            return AppSettings.from_dict(self._settings.to_dict())

    def update_settings(self, updated: AppSettings) -> dict[str, str]:
        """Validate and persist updated settings. Returns {} on success or field errors."""
        errors = validate_settings(updated)
        if errors:
            return errors
        with self._lock:
            self._settings = AppSettings.from_dict(updated.to_dict())
            self.store.save(self._settings)
            listeners = list(self._listeners)
            snapshot = self.get_settings()
        for cb in listeners:
            try:
                cb(snapshot)
            except Exception:
                pass
        return {}

    def get_specs(self):
        return SETTING_SPECS

    def add_listener(self, cb: Callable[[AppSettings], None]) -> None:
        with self._lock:
            if cb not in self._listeners:
                self._listeners.append(cb)

    def remove_listener(self, cb: Callable[[AppSettings], None]) -> None:
        with self._lock:
            if cb in self._listeners:
                self._listeners.remove(cb)

    def record_recent_url(self, raw_url: str, display_name: str = "") -> None:
        with self._lock:
            limit = self._settings.max_recent_urls
            if limit <= 0:
                self._settings.recent_urls = []
                self.store.save(self._settings)
                return
            display_url = redact_url(raw_url)
            name = display_name or url_display_name(raw_url)
            # Only store exact URL when it does not carry credentials or signed tokens.
            stored_url = "" if _has_sensitive_params(raw_url) else raw_url.strip()
            entry = {
                "display_url": display_url,
                "display_name": name,
                "url": stored_url,
                "requires_fresh_url": "1" if not stored_url else "0",
            }
            existing = [
                item for item in self._settings.recent_urls
                if item.get("display_url") != display_url
            ]
            self._settings.recent_urls = [entry] + existing[: max(0, limit - 1)]
            self.store.save(self._settings)

    def clear_recent_urls(self) -> None:
        with self._lock:
            self._settings.recent_urls = []
            self.store.save(self._settings)
