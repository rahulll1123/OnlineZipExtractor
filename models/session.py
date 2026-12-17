"""Download session and per-file persistence models."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional


@dataclass
class SessionFileRecord:
    entry_id: str
    path: str
    name: str
    status: str = "waiting"  # waiting|queued|downloading|paused|retrying|completed|failed|cancelled|skipped|conflict
    bytes_written: int = 0
    expected_bytes: int = 0
    compressed_bytes: int = 0
    percentage: float = 0.0
    retry_count: int = 0
    error_code: str = ""
    error_message: str = ""
    output_path: str = ""
    started_at: str = ""
    ended_at: str = ""
    crc32: int = 0
    started_order: int = 0
    completed_order: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SessionFileRecord":
        allowed = cls.__dataclass_fields__.keys()
        return cls(**{k: data[k] for k in allowed if k in data})


@dataclass
class DownloadSessionRecord:
    session_id: str
    archive_id: str
    archive_name: str
    url_redacted: str
    archive_identity: dict[str, Any]
    destination_dir: str
    state: str  # created|running|paused|completed|completed_with_errors|cancelled|interrupted|failed
    created_at: str
    updated_at: str
    config_snapshot: dict[str, Any] = field(default_factory=dict)
    selected_entry_ids: list[str] = field(default_factory=list)
    files: dict[str, SessionFileRecord] = field(default_factory=dict)
    total_selected: int = 0
    completed_count: int = 0
    failed_count: int = 0
    skipped_count: int = 0
    expected_output_bytes: int = 0
    completed_output_bytes: int = 0
    network_bytes_received: int = 0
    error_summary: str = ""
    interrupted_on_exit: bool = False
    # Optional non-secret source URL for re-opening public links; redacted links with secrets are stripped
    recoverable_url: str = ""
    group_key: str = ""
    execution_plan: dict[str, Any] = field(default_factory=dict)

    def effective_group_key(self) -> str:
        if self.group_key:
            return self.group_key
        fp = (self.archive_identity or {}).get("cd_fingerprint", "")
        if fp:
            return f"fp:{fp}"
        base_url = (self.url_redacted or "").split("?", 1)[0]
        return f"url:{base_url or self.archive_name}"

    def recompute_counts(self) -> None:
        records = list(self.files.values())
        self.total_selected = len(records)
        self.completed_count = sum(1 for r in records if r.status == "completed")
        self.failed_count = sum(1 for r in records if r.status in ("failed", "conflict"))
        self.skipped_count = sum(1 for r in records if r.status == "skipped")
        self.expected_output_bytes = sum(max(0, r.expected_bytes) for r in records)
        self.completed_output_bytes = sum(
            r.bytes_written for r in records if r.status == "completed"
        )

    def to_dict(self) -> dict[str, Any]:
        self.recompute_counts()
        data = asdict(self)
        data["files"] = {k: v.to_dict() for k, v in self.files.items()}
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DownloadSessionRecord":
        raw_files = data.get("files") or {}
        files = {
            k: SessionFileRecord.from_dict(v)
            for k, v in raw_files.items()
            if isinstance(v, dict)
        }
        return cls(
            session_id=str(data.get("session_id", "")),
            archive_id=str(data.get("archive_id", "")),
            archive_name=str(data.get("archive_name", "")),
            url_redacted=str(data.get("url_redacted", "")),
            archive_identity=dict(data.get("archive_identity") or {}),
            destination_dir=str(data.get("destination_dir", "")),
            state=str(data.get("state", "created")),
            created_at=str(data.get("created_at", "")),
            updated_at=str(data.get("updated_at", "")),
            config_snapshot=dict(data.get("config_snapshot") or {}),
            selected_entry_ids=list(data.get("selected_entry_ids") or []),
            files=files,
            total_selected=int(data.get("total_selected", len(files))),
            completed_count=int(data.get("completed_count", 0)),
            failed_count=int(data.get("failed_count", 0)),
            skipped_count=int(data.get("skipped_count", 0)),
            expected_output_bytes=int(data.get("expected_output_bytes", 0)),
            completed_output_bytes=int(data.get("completed_output_bytes", 0)),
            network_bytes_received=int(data.get("network_bytes_received", 0)),
            error_summary=str(data.get("error_summary", "")),
            interrupted_on_exit=bool(data.get("interrupted_on_exit", False)),
            recoverable_url=str(data.get("recoverable_url", "")),
            group_key=str(data.get("group_key", "")),
            execution_plan=dict(data.get("execution_plan") or {}),
        )
