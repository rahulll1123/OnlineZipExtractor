"""Atomic JSON session history store separate from temp downloader state."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from typing import Optional

from models.session import DownloadSessionRecord


class HistoryStore:
    def __init__(self, history_file: str) -> None:
        self.history_file = history_file
        self._lock = threading.RLock()

    def _read_all_unlocked(self) -> list[DownloadSessionRecord]:
        try:
            with open(self.history_file, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            items = raw.get("sessions", []) if isinstance(raw, dict) else []
            records = [DownloadSessionRecord.from_dict(item) for item in items if isinstance(item, dict)]
            records.sort(key=lambda r: r.updated_at or r.created_at, reverse=True)
            return records
        except (OSError, ValueError, TypeError):
            return []

    def _write_all_unlocked(self, records: list[DownloadSessionRecord]) -> None:
        parent = os.path.dirname(self.history_file)
        os.makedirs(parent, exist_ok=True)
        payload = {"version": 1, "sessions": [r.to_dict() for r in records]}
        fd, tmp = tempfile.mkstemp(prefix=".history-", suffix=".tmp", dir=parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.history_file)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def list_sessions(self) -> list[DownloadSessionRecord]:
        with self._lock:
            return self._read_all_unlocked()

    def get_session(self, session_id: str) -> Optional[DownloadSessionRecord]:
        with self._lock:
            for rec in self._read_all_unlocked():
                if rec.session_id == session_id:
                    return rec
            return None

    def upsert_session(self, record: DownloadSessionRecord) -> None:
        with self._lock:
            records = self._read_all_unlocked()
            updated = False
            for idx, existing in enumerate(records):
                if existing.session_id == record.session_id:
                    records[idx] = record
                    updated = True
                    break
            if not updated:
                records.insert(0, record)
            self._write_all_unlocked(records)

    def delete_session(self, session_id: str) -> bool:
        """Delete only the history record; never touches extracted output files."""
        with self._lock:
            records = self._read_all_unlocked()
            filtered = [r for r in records if r.session_id != session_id]
            if len(filtered) == len(records):
                return False
            self._write_all_unlocked(filtered)
            return True

    def mark_active_as_interrupted_on_startup(self) -> list[DownloadSessionRecord]:
        """Identify sessions left running/paused at last shutdown and mark them interrupted."""
        with self._lock:
            records = self._read_all_unlocked()
            interrupted: list[DownloadSessionRecord] = []
            changed = False
            for rec in records:
                if rec.state in ("running", "paused", "created"):
                    rec.state = "interrupted"
                    rec.interrupted_on_exit = True
                    for f in rec.files.values():
                        if f.status in ("downloading", "waiting", "queued", "retrying", "paused"):
                            f.status = "cancelled"
                            f.error_message = "Session interrupted by previous application exit."
                    rec.recompute_counts()
                    interrupted.append(rec)
                    changed = True
            if changed:
                self._write_all_unlocked(records)
            return interrupted
