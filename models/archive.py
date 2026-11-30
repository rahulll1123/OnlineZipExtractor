"""Archive metadata and identity models."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional

from backend.security import archive_head_folder_name
from backend.zip_reader import ArchiveInspection
from models.entry import ArchiveEntryModel


@dataclass(frozen=True)
class ArchiveIdentity:
    url_redacted: str
    host: str
    etag: str = ""
    last_modified: str = ""
    content_length: Optional[int] = None
    cd_fingerprint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def matches(self, other: "ArchiveIdentity") -> bool:
        if self.cd_fingerprint and other.cd_fingerprint:
            if self.cd_fingerprint != other.cd_fingerprint:
                return False
        else:
            return False
        if self.etag and other.etag and self.etag != other.etag:
            return False
        if self.last_modified and other.last_modified and self.last_modified != other.last_modified:
            return False
        if self.content_length is not None and other.content_length is not None:
            if self.content_length != other.content_length:
                return False
        return True


@dataclass
class ArchiveModel:
    archive_id: str
    source_url: str  # Kept in memory for session extraction; never logged or shown raw
    source_url_redacted: str
    final_url_redacted: str
    host: str
    display_name: str
    archive_size: Optional[int]
    total_entries: int
    file_count: int
    folder_count: int
    zip64: Optional[bool]
    parser_strategy: str
    range_supported: Optional[bool]
    etag: str
    last_modified: str
    content_length: Optional[int]
    http_status: Optional[int]
    latency_ms: Optional[float]
    cd_offset: Optional[int]
    cd_size: Optional[int]
    eocd_offset: Optional[int]
    cd_fingerprint: str
    validated_at: str
    state: str
    entries: list[ArchiveEntryModel]
    warnings: list[str] = field(default_factory=list)
    head_folder_name: str = ""

    @property
    def identity(self) -> ArchiveIdentity:
        return ArchiveIdentity(
            url_redacted=self.source_url_redacted,
            host=self.host,
            etag=self.etag,
            last_modified=self.last_modified,
            content_length=self.content_length,
            cd_fingerprint=self.cd_fingerprint,
        )

    @classmethod
    def from_inspection(
        cls,
        archive_id: str,
        raw_url: str,
        inspection: ArchiveInspection,
    ) -> "ArchiveModel":
        entry_models = [
            ArchiveEntryModel.from_zip_entry(entry, idx)
            for idx, entry in enumerate(inspection.entries)
        ]
        return cls(
            archive_id=archive_id,
            source_url=raw_url,
            source_url_redacted=inspection.source_url_redacted,
            final_url_redacted=inspection.final_url_redacted,
            host=inspection.host,
            display_name=inspection.display_name,
            archive_size=inspection.archive_size,
            total_entries=inspection.total_entries,
            file_count=inspection.file_count,
            folder_count=inspection.folder_count,
            zip64=inspection.zip64,
            parser_strategy=inspection.parser_strategy,
            range_supported=inspection.range_supported,
            etag=inspection.etag,
            last_modified=inspection.last_modified,
            content_length=inspection.content_length,
            http_status=inspection.http_status,
            latency_ms=inspection.latency_ms,
            cd_offset=inspection.cd_offset,
            cd_size=inspection.cd_size,
            eocd_offset=inspection.eocd_offset,
            cd_fingerprint=inspection.cd_fingerprint,
            validated_at=inspection.validated_at,
            state="Ready",
            entries=entry_models,
            warnings=list(inspection.warnings),
            head_folder_name=inspection.head_folder_name or archive_head_folder_name(inspection.display_name),
        )
