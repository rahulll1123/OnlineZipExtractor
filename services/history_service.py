"""History & recovery service with output validation and safe deletion."""
from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Optional

from models.archive import ArchiveIdentity
from models.session import DownloadSessionRecord
from persistence.history_store import HistoryStore


@dataclass
class OutputValidationResult:
    session_id: str
    verified_complete: int
    missing_or_mismatch: int
    unfinished: int
    missing_paths: list[str]


class HistoryService:
    def __init__(self, history_store: HistoryStore) -> None:
        self.history_store = history_store

    def startup_recover_interrupted(self) -> list[DownloadSessionRecord]:
        """Mark sessions left active on prior exit as interrupted."""
        return self.history_store.mark_active_as_interrupted_on_startup()

    def list_sessions(self) -> list[DownloadSessionRecord]:
        return self.history_store.list_sessions()

    def grouped_sessions(self) -> list[tuple[str, list[DownloadSessionRecord]]]:
        """Group sessions by archive fingerprint / base URL (newest group & newest session first)."""
        groups: dict[str, list[DownloadSessionRecord]] = {}
        for rec in self.history_store.list_sessions():
            key = rec.effective_group_key()
            groups.setdefault(key, []).append(rec)
        return list(groups.items())

    def find_matching_sessions(self, current: ArchiveIdentity, archive_name: str = "") -> list[DownloadSessionRecord]:
        """Find prior sessions matching the same archive identity or same display name + incomplete work."""
        matches: list[DownloadSessionRecord] = []
        for rec in self.history_store.list_sessions():
            if self.archive_identity_matches(rec, current):
                matches.append(rec)
            elif archive_name and rec.archive_name == archive_name and rec.url_redacted.split("?", 1)[0] == current.url_redacted.split("?", 1)[0]:
                matches.append(rec)
        return matches

    def get_session_history(self, session_id: str) -> Optional[DownloadSessionRecord]:
        return self.history_store.get_session(session_id)

    def delete_history(self, session_id: str) -> bool:
        """Delete only the persisted history record; output files are never removed."""
        return self.history_store.delete_session(session_id)

    def validate_session_outputs(self, session_id: str) -> Optional[OutputValidationResult]:
        """Verify completed flags against real files and sizes on disk."""
        rec = self.history_store.get_session(session_id)
        if rec is None:
            return None
        verified = 0
        mismatch = 0
        unfinished = 0
        missing_paths: list[str] = []
        changed = False

        for f in rec.files.values():
            if f.status == "completed":
                out_path = f.output_path or os.path.join(rec.destination_dir, f.path)
                try:
                    if os.path.isfile(out_path) and os.path.getsize(out_path) == f.expected_bytes:
                        verified += 1
                    else:
                        mismatch += 1
                        missing_paths.append(out_path)
                        f.status = "failed"
                        f.error_code = "OUTPUT_MISSING_OR_MODIFIED"
                        f.error_message = "Previously completed output file is missing or size changed."
                        changed = True
                except OSError:
                    mismatch += 1
                    missing_paths.append(out_path)
            elif f.status != "skipped":
                unfinished += 1

        if changed:
            rec.recompute_counts()
            self.history_store.upsert_session(rec)

        return OutputValidationResult(
            session_id=session_id,
            verified_complete=verified,
            missing_or_mismatch=mismatch,
            unfinished=unfinished,
            missing_paths=missing_paths,
        )

    @staticmethod
    def archive_identity_matches(rec: DownloadSessionRecord, current: ArchiveIdentity) -> bool:
        stored_dict = rec.archive_identity or {}
        if not stored_dict:
            return False
        stored = ArchiveIdentity(
            url_redacted=stored_dict.get("url_redacted", ""),
            host=stored_dict.get("host", ""),
            etag=stored_dict.get("etag", ""),
            last_modified=stored_dict.get("last_modified", ""),
            content_length=stored_dict.get("content_length"),
            cd_fingerprint=stored_dict.get("cd_fingerprint", ""),
        )
        return stored.matches(current)
