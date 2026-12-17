"""Structured event models for worker-to-service-to-UI communication."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional


TERMINAL_EVENT_TYPES = frozenset({
    "archive_open_completed",
    "archive_open_failed",
    "session_created",
    "session_started",
    "session_plan_ready",
    "session_paused",
    "session_resumed",
    "session_cancelled",
    "session_completed",
    "file_started",
    "file_completed",
    "file_failed",
    "file_retrying",
    "file_skipped",
    "destination_conflict",
    "warning",
    "diagnostic",
})


@dataclass(frozen=True)
class StructuredEvent:
    event: str
    session_id: str = ""
    entry_id: str = ""
    path: str = ""
    status: str = ""
    bytes_written: int = 0
    expected_bytes: int = 0
    compressed_bytes: int = 0
    percentage: Optional[float] = None
    speed_bytes_per_second: Optional[int] = None
    retry_count: int = 0
    error_code: str = ""
    error_message: str = ""
    output_path: str = ""
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")
    )
    payload: dict[str, Any] = field(default_factory=dict)

    @property
    def is_replaceable_progress(self) -> bool:
        return self.event == "file_progress"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StructuredEvent":
        return cls(
            event=str(data.get("event", "")),
            session_id=str(data.get("session_id", "")),
            entry_id=str(data.get("entry_id", "")),
            path=str(data.get("path", "")),
            status=str(data.get("status", "")),
            bytes_written=int(data.get("bytes_written", 0) or 0),
            expected_bytes=int(data.get("expected_bytes", 0) or 0),
            compressed_bytes=int(data.get("compressed_bytes", 0) or 0),
            percentage=data.get("percentage"),
            speed_bytes_per_second=data.get("speed_bytes_per_second"),
            retry_count=int(data.get("retry_count", 0) or 0),
            error_code=str(data.get("error_code", "")),
            error_message=str(data.get("error_message", "")),
            output_path=str(data.get("output_path", "")),
            timestamp=str(data.get("timestamp") or datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")),
            payload=dict(data),
        )
