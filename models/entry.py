"""Archive entry view/service model with stable identity."""
from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Optional

from backend.zip_reader import ZipEntry
from models.settings import COMPRESSION_METHOD_NAMES


@dataclass
class ArchiveEntryModel:
    entry_id: str
    entry_index: int
    filename: str
    name: str
    parent_dir: str
    extension: str
    file_size: int
    compress_size: int
    compression_ratio: Optional[float]
    crc32: int
    is_dir: bool
    header_offset: int
    raw_span: int
    compress_type: int
    compress_method_name: str
    is_encrypted: Optional[bool]
    raw_entry: ZipEntry
    checked: bool = False
    status: str = "Ready"

    @classmethod
    def from_zip_entry(cls, entry: ZipEntry, index: int) -> "ArchiveEntryModel":
        clean = entry.filename.replace("\\", "/").rstrip("/")
        if "/" in clean:
            parent_dir, name = clean.rsplit("/", 1)
        else:
            parent_dir, name = "", clean
        if entry.is_dir:
            ext = "Folder"
        else:
            _stem, raw_ext = os.path.splitext(name)
            ext = raw_ext.lstrip(".").upper() if raw_ext else "File"

        ratio: Optional[float] = None
        if not entry.is_dir and entry.file_size > 0:
            ratio = round((1.0 - (entry.compress_size / entry.file_size)) * 100.0, 1)

        method_name = COMPRESSION_METHOD_NAMES.get(entry.compress_type, f"Method {entry.compress_type}")
        return cls(
            entry_id=entry.entry_id,
            entry_index=entry.entry_index if entry.entry_index or index == 0 else index,
            filename=entry.filename,
            name=name or entry.filename,
            parent_dir=parent_dir,
            extension=ext,
            file_size=entry.file_size,
            compress_size=entry.compress_size,
            compression_ratio=ratio,
            crc32=entry.crc32,
            is_dir=entry.is_dir,
            header_offset=entry.header_offset,
            raw_span=entry.raw_span,
            compress_type=entry.compress_type,
            compress_method_name=method_name,
            is_encrypted=entry.is_encrypted,
            raw_entry=entry,
        )
