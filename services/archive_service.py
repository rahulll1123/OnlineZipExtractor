"""Archive service: opens remote ZIPs in background, caches open archives, queries/trees."""
from __future__ import annotations

import concurrent.futures
import threading
import uuid
from typing import Callable, Optional

from backend.errors import MappedError, map_exception
from backend.logger import get_logger
from backend.security import redact_url, validate_http_url
from backend.zip_reader import inspect_remote_zip
from models.archive import ArchiveModel
from models.entry import ArchiveEntryModel
from models.events import StructuredEvent
from services.event_bus import EventCoalescingBus
from services.settings_service import SettingsService

log = get_logger()


class ArchiveService:
    def __init__(self, settings_service: SettingsService, event_bus: EventCoalescingBus) -> None:
        self.settings_service = settings_service
        self.event_bus = event_bus
        self._lock = threading.RLock()
        self._archives: dict[str, ArchiveModel] = {}
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="ArchiveOpen")

    def open_archive(
        self,
        url: str,
        *,
        on_stage: Optional[Callable[[str, str], None]] = None,
        on_success: Optional[Callable[[ArchiveModel], None]] = None,
        on_error: Optional[Callable[[MappedError], None]] = None,
    ) -> str:
        """Validate URL and asynchronously open remote ZIP metadata; returns request archive_id."""
        archive_id = f"arc-{uuid.uuid4().hex[:10]}"
        ok, normalized, err_msg = validate_http_url(url)
        if not ok:
            mapped = MappedError("URL_INVALID", "Invalid archive URL", err_msg)
            self.event_bus.publish(StructuredEvent(
                event="archive_open_failed",
                entry_id=archive_id,
                error_code=mapped.code,
                error_message=mapped.message,
            ))
            if on_error:
                on_error(mapped)
            return archive_id

        safe_url = redact_url(normalized)
        self.event_bus.publish(StructuredEvent(
            event="archive_open_started",
            entry_id=archive_id,
            path=safe_url,
            status="validating_url",
        ))

        def _stage(stage_key: str, msg: str) -> None:
            self.event_bus.publish(StructuredEvent(
                event="diagnostic",
                entry_id=archive_id,
                status=stage_key,
                payload={"stage": stage_key, "message": msg, "url_redacted": safe_url},
            ))
            if on_stage:
                on_stage(stage_key, msg)

        def _run() -> None:
            settings = self.settings_service.get_settings()
            timeout = max(5, settings.connect_timeout_s)
            try:
                inspection = inspect_remote_zip(
                    normalized,
                    timeout=timeout,
                    on_stage=_stage,
                )
                model = ArchiveModel.from_inspection(archive_id, normalized, inspection)
                with self._lock:
                    self._archives[archive_id] = model
                self.settings_service.record_recent_url(normalized, model.display_name)
                self.event_bus.publish(StructuredEvent(
                    event="archive_open_completed",
                    entry_id=archive_id,
                    path=model.display_name,
                    status="ready",
                    payload={"archive_id": archive_id, "total_entries": model.total_entries},
                ))
                if on_success:
                    on_success(model)
            except Exception as exc:
                mapped = map_exception(exc)
                log.warning("Failed to open archive %s (%s): %s", safe_url, mapped.code, mapped.message)
                self.event_bus.publish(StructuredEvent(
                    event="archive_open_failed",
                    entry_id=archive_id,
                    path=safe_url,
                    status="failed",
                    error_code=mapped.code,
                    error_message=mapped.message,
                    payload={"detail": mapped.detail},
                ))
                if on_error:
                    on_error(mapped)

        self._executor.submit(_run)
        return archive_id

    def register_archive(self, archive: ArchiveModel) -> None:
        """Register an ArchiveModel (useful in tests and synthetic fixtures)."""
        with self._lock:
            self._archives[archive.archive_id] = archive

    def get_archive_info(self, archive_id: str) -> Optional[ArchiveModel]:
        with self._lock:
            return self._archives.get(archive_id)

    def get_entries(
        self,
        archive_id: str,
        *,
        query: str = "",
        extension_filter: str = "",
        folder_prefix: str = "",
        selected_only: bool = False,
    ) -> list[ArchiveEntryModel]:
        archive = self.get_archive_info(archive_id)
        if archive is None:
            return []
        q = query.strip().lower()
        ext = extension_filter.strip().upper()
        prefix = folder_prefix.strip().replace("\\", "/").strip("/")
        result: list[ArchiveEntryModel] = []
        for entry in archive.entries:
            if selected_only and not entry.checked:
                continue
            if ext and entry.extension.upper() != ext:
                continue
            if prefix:
                norm_path = entry.filename.replace("\\", "/").rstrip("/")
                if norm_path != prefix and not norm_path.startswith(prefix + "/"):
                    continue
            if q and q not in entry.filename.lower():
                continue
            result.append(entry)
        return result

    def get_tree(self, archive_id: str) -> dict:
        """Build a lightweight folder hierarchy structure referencing entry_ids."""
        archive = self.get_archive_info(archive_id)
        if archive is None:
            return {}
        root: dict = {"name": archive.display_name, "path": "", "children": {}, "entry_ids": [], "file_count": 0, "total_size": 0}
        for entry in archive.entries:
            clean = entry.filename.replace("\\", "/").rstrip("/")
            if not clean:
                continue
            parts = [p for p in clean.split("/") if p]
            if not parts:
                continue
            node = root
            if entry.is_dir:
                for idx, part in enumerate(parts):
                    sub_path = "/".join(parts[: idx + 1])
                    child = node["children"].setdefault(
                        part,
                        {"name": part, "path": sub_path, "children": {}, "entry_ids": [], "file_count": 0, "total_size": 0},
                    )
                    node = child
            else:
                for idx, part in enumerate(parts[:-1]):
                    sub_path = "/".join(parts[: idx + 1])
                    child = node["children"].setdefault(
                        part,
                        {"name": part, "path": sub_path, "children": {}, "entry_ids": [], "file_count": 0, "total_size": 0},
                    )
                    child["file_count"] += 1
                    child["total_size"] += entry.file_size
                    node = child
                root["file_count"] += 1
                root["total_size"] += entry.file_size
                node["entry_ids"].append(entry.entry_id)
        return root

    def close_archive(self, archive_id: str) -> None:
        with self._lock:
            self._archives.pop(archive_id, None)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
