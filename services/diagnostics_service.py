"""Diagnostics service: connection, archive, extraction summaries & redacted export."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import platform
import sys
from typing import Any, Optional

from backend.logger import get_log_buffer
from backend.security import redact_text
from models.archive import ArchiveModel
from models.session import DownloadSessionRecord
from persistence.paths import AppDataPaths
from services.download_service import DownloadService
from services.event_bus import EventCoalescingBus


class DiagnosticsService:
    def __init__(
        self,
        paths: AppDataPaths,
        download_service: DownloadService,
        event_bus: EventCoalescingBus,
    ) -> None:
        self.paths = paths
        self.download_service = download_service
        self.event_bus = event_bus
        self._current_archive: Optional[ArchiveModel] = None

    def set_current_archive(self, archive: Optional[ArchiveModel]) -> None:
        self._current_archive = archive

    def get_report(self, session_id: str = "") -> dict[str, Any]:
        archive = self._current_archive
        session: Optional[DownloadSessionRecord] = (
            self.download_service.get_session(session_id)
            if session_id
            else (self.download_service.list_sessions()[0] if self.download_service.list_sessions() else None)
        )
        bus_metrics = self.event_bus.metrics()

        connection_info = {
            "host": archive.host if archive else "—",
            "url_redacted": archive.source_url_redacted if archive else "—",
            "final_url_redacted": archive.final_url_redacted if archive else "—",
            "http_status": archive.http_status if archive and archive.http_status is not None else "Unknown",
            "range_supported": (
                "Supported (HTTP 206)" if archive and archive.range_supported is True
                else ("Not supported (HTTP 200)" if archive and archive.range_supported is False else "Unknown")
            ),
            "latency_ms": f"{archive.latency_ms:.1f} ms" if archive and archive.latency_ms is not None else "Unknown",
            "etag": (archive.etag or "—") if archive else "—",
            "last_modified": (archive.last_modified or "—") if archive else "—",
        }

        archive_info = {
            "display_name": archive.display_name if archive else "—",
            "parser_strategy": archive.parser_strategy if archive else "—",
            "zip64": (
                "Yes" if archive and archive.zip64 is True
                else ("No" if archive and archive.zip64 is False else "Unknown")
            ),
            "total_entries": archive.total_entries if archive else 0,
            "cd_offset": archive.cd_offset if archive and archive.cd_offset is not None else "Unknown",
            "cd_size": archive.cd_size if archive and archive.cd_size is not None else "Unknown",
            "cd_fingerprint": archive.cd_fingerprint[:16] + "…" if archive and archive.cd_fingerprint else "—",
            "warnings": list(archive.warnings) if archive else [],
        }

        per_file_errors = []
        if session is not None:
            for f in session.files.values():
                if f.status in ("failed", "conflict") or f.error_message:
                    per_file_errors.append({
                        "entry_id": f.entry_id,
                        "path": f.path,
                        "status": f.status,
                        "retry_count": f.retry_count,
                        "error_code": f.error_code,
                        "error_message": redact_text(f.error_message),
                    })

        extraction_info = {
            "session_id": session.session_id if session else "—",
            "state": session.state if session else "Idle",
            "workers": session.config_snapshot.get("max_workers", "—") if session else "—",
            "verify_crc": session.config_snapshot.get("verify_crc", "—") if session else "—",
            "conflict_policy": session.config_snapshot.get("conflict_policy", "—") if session else "—",
            "completed_count": session.completed_count if session else 0,
            "failed_count": session.failed_count if session else 0,
            "skipped_count": session.skipped_count if session else 0,
            "network_bytes_received": session.network_bytes_received if session else 0,
            "completed_output_bytes": session.completed_output_bytes if session else 0,
            "per_file_errors": per_file_errors,
        }

        return {
            "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            "redacted": True,
            "environment": {
                "os": platform.platform(),
                "python": sys.version.split()[0],
                "data_dir": self.paths.data_dir,
                "portable_data": self.paths.is_portable,
            },
            "connection": connection_info,
            "archive": archive_info,
            "extraction": extraction_info,
            "event_bus": {
                "total_published": bus_metrics.total_published,
                "coalesced_progress_count": bus_metrics.coalesced_progress_count,
                "dropped_progress_count": bus_metrics.dropped_progress_count,
                "max_queue_depth": bus_metrics.max_queue_depth,
                "last_flush_duration_ms": bus_metrics.last_flush_duration_ms,
            },
        }

    def export_report(self, destination_path: str, session_id: str = "") -> str:
        report = self.get_report(session_id)
        logs = [
            {
                "timestamp": rec.timestamp,
                "level": rec.level,
                "error_code": rec.error_code,
                "message": redact_text(rec.message),
            }
            for rec in get_log_buffer().get_records()
        ]
        report["logs"] = logs
        os.makedirs(os.path.dirname(os.path.abspath(destination_path)), exist_ok=True)
        with open(destination_path, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2)
        return destination_path
