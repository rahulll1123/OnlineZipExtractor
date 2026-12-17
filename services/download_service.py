"""Download orchestration service bridging ArchiveModel, DownloadSession, HistoryStore, and EventBus."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import os
import shutil
import threading
import uuid
from typing import Any, Callable, Optional

from backend.downloader import DownloadSession
from backend.logger import get_logger
from backend.security import resolve_safe_member_path
from models.archive import ArchiveModel
from models.entry import ArchiveEntryModel
from models.events import StructuredEvent
from models.session import DownloadSessionRecord, SessionFileRecord
from models.settings import AppSettings
from persistence.history_store import HistoryStore
from persistence.paths import AppDataPaths
from services.event_bus import EventCoalescingBus
from services.settings_service import SettingsService

log = get_logger()


@dataclass
class PreflightResult:
    ok: bool
    errors: list[str]
    warnings: list[str]
    destination_conflicts: list[str]
    duplicate_collisions: list[str]
    expected_bytes: int
    selected_count: int
    free_disk_bytes: Optional[int]


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def resolve_archive_destination(base_dir: str, head_folder_name: str, use_subfolder: bool) -> str:
    """Resolve effective output folder; appends <head_folder_name> unless already targeting it."""
    clean_base = os.path.abspath((base_dir or "").strip())
    if not use_subfolder or not head_folder_name:
        return clean_base
    tail = os.path.basename(clean_base.rstrip("\\/"))
    if os.path.normcase(tail) == os.path.normcase(head_folder_name):
        return clean_base
    return os.path.join(clean_base, head_folder_name)


class DownloadService:
    def __init__(
        self,
        paths: AppDataPaths,
        settings_service: SettingsService,
        history_store: HistoryStore,
        event_bus: EventCoalescingBus,
    ) -> None:
        self.paths = paths
        self.settings_service = settings_service
        self.history_store = history_store
        self.event_bus = event_bus
        self._lock = threading.RLock()
        self._records: dict[str, DownloadSessionRecord] = {}
        self._backends: dict[str, DownloadSession] = {}
        self._archives: dict[str, ArchiveModel] = {}
        self._order_counters: dict[str, int] = {}
        self._conflict_handler: Optional[Callable[[str, str, str, str], tuple[str, bool]]] = None

    def set_conflict_handler(
        self,
        handler: Optional[Callable[[str, str, str, str], tuple[str, bool]]],
    ) -> None:
        """Set synchronous-safe UI bridge handler: (session_id, entry_id, archive_path, dest_path) -> (action, apply_all)."""
        self._conflict_handler = handler

    def check_preflight(
        self,
        archive: ArchiveModel,
        selected_entries: list[ArchiveEntryModel],
        destination_dir: str,
        *,
        preserve_structure: bool,
        create_empty_folders: bool,
        settings: Optional[AppSettings] = None,
    ) -> PreflightResult:
        cfg = settings or self.settings_service.get_settings()
        errors: list[str] = []
        warnings: list[str] = []
        dest_conflicts: list[str] = []
        dup_collisions: list[str] = []

        if not selected_entries:
            errors.append("Select at least one file or folder to extract.")

        dest = (destination_dir or "").strip()
        if not dest:
            errors.append("Choose a destination directory.")

        active_count = self.active_session_count()
        if active_count >= cfg.max_concurrent_sessions:
            errors.append(
                f"Maximum concurrent sessions ({cfg.max_concurrent_sessions}) reached. "
                "Wait for an active session to finish or raise the cap in Settings."
            )

        expected_bytes = sum(e.file_size for e in selected_entries if not e.is_dir)
        if cfg.max_total_output_gb > 0:
            cap_bytes = cfg.max_total_output_gb * 1024 * 1024 * 1024
            if expected_bytes > cap_bytes:
                errors.append(
                    f"Selected output size exceeds configured session safety cap ({cfg.max_total_output_gb} GB)."
                )

        encrypted_count = sum(1 for e in selected_entries if e.is_encrypted)
        if encrypted_count:
            warnings.append(
                f"{encrypted_count} selected entry(ies) are marked encrypted and cannot be extracted."
            )

        seen_targets: set[str] = set()
        if dest:
            for entry in selected_entries:
                if entry.is_dir and not create_empty_folders:
                    continue
                try:
                    target = resolve_safe_member_path(dest, entry.filename, preserve_structure=preserve_structure)
                except ValueError as exc:
                    errors.append(f"Unsafe archive path blocked ({entry.filename}): {exc}")
                    continue
                norm = os.path.normcase(os.path.abspath(target))
                if not entry.is_dir:
                    if norm in seen_targets:
                        dup_collisions.append(entry.filename)
                    else:
                        seen_targets.add(norm)
                    if os.path.exists(target):
                        dest_conflicts.append(entry.filename)

        free_bytes: Optional[int] = None
        if dest:
            probe = dest
            while probe and not os.path.exists(probe):
                parent = os.path.dirname(probe)
                if parent == probe:
                    break
                probe = parent
            try:
                if probe and os.path.exists(probe):
                    usage = shutil.disk_usage(probe)
                    free_bytes = usage.free
                    warn_bytes = cfg.low_disk_space_warn_mb * 1024 * 1024
                    if expected_bytes > free_bytes:
                        warnings.append(
                            "Expected output size exceeds currently available disk space at the destination."
                        )
                    elif warn_bytes > 0 and (free_bytes - expected_bytes) < warn_bytes:
                        warnings.append(
                            f"Low disk space warning: less than {cfg.low_disk_space_warn_mb} MB would remain after extraction."
                        )
            except OSError:
                pass

        if archive.range_supported is False:
            warnings.append(
                "Server did not advertise HTTP 206 byte-range support during archive inspection; extraction may fail."
            )

        return PreflightResult(
            ok=not errors,
            errors=errors,
            warnings=warnings,
            destination_conflicts=dest_conflicts,
            duplicate_collisions=dup_collisions,
            expected_bytes=expected_bytes,
            selected_count=len(selected_entries),
            free_disk_bytes=free_bytes,
        )

    def create_session(
        self,
        archive: ArchiveModel,
        selected_entry_ids: list[str],
        destination_dir: str,
        *,
        conflict_policy: Optional[str] = None,
        preserve_folder_structure: Optional[bool] = None,
        create_empty_folders: Optional[bool] = None,
        recoverable_url: str = "",
    ) -> DownloadSessionRecord:
        settings = self.settings_service.get_settings()
        if self.active_session_count() >= settings.max_concurrent_sessions:
            raise RuntimeError(
                f"Maximum concurrent sessions ({settings.max_concurrent_sessions}) reached."
            )

        policy = conflict_policy or settings.conflict_policy
        preserve = settings.preserve_folder_structure if preserve_folder_structure is None else preserve_folder_structure
        empty_dirs = settings.create_empty_folders if create_empty_folders is None else create_empty_folders

        entry_map = {e.entry_id: e for e in archive.entries}
        chosen_models = [entry_map[eid] for eid in selected_entry_ids if eid in entry_map]
        if not chosen_models:
            raise ValueError("No valid archive entries selected.")

        session_id = f"ses-{uuid.uuid4().hex[:10]}"
        now = _now_iso()
        files: dict[str, SessionFileRecord] = {}
        for em in chosen_models:
            files[em.entry_id] = SessionFileRecord(
                entry_id=em.entry_id,
                path=em.filename,
                name=em.name,
                status="waiting",
                bytes_written=0,
                expected_bytes=0 if em.is_dir else em.file_size,
                compressed_bytes=em.compress_size,
                crc32=em.crc32,
            )

        config_snapshot = {
            "parallel_enabled": settings.parallel_enabled,
            "max_workers": settings.max_workers if settings.parallel_enabled else 1,
            "batch_enabled": settings.batch_enabled,
            "max_batch_span_mb": settings.max_batch_span_mb,
            "chunk_size_kb": settings.chunk_size_kb,
            "speed_limit_mb_s": settings.speed_limit_mb_s,
            "max_retries": settings.max_retries,
            "connect_timeout_s": settings.connect_timeout_s,
            "read_timeout_s": settings.read_timeout_s,
            "batch_memory_limit_mb": settings.batch_memory_limit_mb,
            "max_member_output_gb": settings.max_member_output_gb,
            "max_total_output_gb": settings.max_total_output_gb,
            "max_compression_ratio": settings.max_compression_ratio,
            "verify_crc": settings.verify_crc,
            "conflict_policy": policy,
            "preserve_folder_structure": preserve,
            "create_empty_folders": empty_dirs,
            "cleanup_temp_on_cancel": settings.cleanup_temp_on_cancel,
        }

        record = DownloadSessionRecord(
            session_id=session_id,
            archive_id=archive.archive_id,
            archive_name=archive.display_name,
            url_redacted=archive.source_url_redacted,
            archive_identity=archive.identity.to_dict(),
            destination_dir=os.path.abspath(destination_dir),
            state="created",
            created_at=now,
            updated_at=now,
            config_snapshot=config_snapshot,
            selected_entry_ids=[m.entry_id for m in chosen_models],
            files=files,
            recoverable_url=recoverable_url,
            group_key=f"fp:{archive.cd_fingerprint}" if archive.cd_fingerprint else f"url:{archive.source_url_redacted.split('?', 1)[0]}",
        )
        record.recompute_counts()

        def _on_event(ev_dict: dict[str, Any]) -> None:
            ev = StructuredEvent.from_dict(ev_dict)
            self._apply_event_to_record(session_id, ev)
            self.event_bus.publish(ev)

        def _conflict_resolver(entry_id: str, arc_path: str, dest_path: str) -> tuple[str, bool]:
            if self._conflict_handler is not None:
                return self._conflict_handler(session_id, entry_id, arc_path, dest_path)
            return "skip", False

        backend = DownloadSession(
            archive.source_url,
            record.destination_dir,
            [m.raw_entry for m in chosen_models],
            on_progress=lambda _k, _p, _m: None,
            on_status=lambda msg: self._on_backend_status(session_id, msg),
            on_done=lambda had_err: self._on_backend_done(session_id, had_err),
            parallel=settings.parallel_enabled,
            batching=settings.batch_enabled,
            max_workers=settings.max_workers,
            max_batch_bytes=settings.max_batch_span_mb * 1024 * 1024,
            speed_limit_mb=settings.speed_limit_mb_s,
            chunk_size_bytes=settings.chunk_size_kb * 1024,
            session_id=session_id,
            state_dir=self.paths.state_dir,
            archive_identity=archive.identity.to_dict(),
            on_event=_on_event,
            conflict_resolver=_conflict_resolver if self._conflict_handler is not None else None,
            max_retries=settings.max_retries,
            connect_timeout=settings.connect_timeout_s,
            read_timeout=settings.read_timeout_s,
            max_uncompressed_member_bytes=settings.max_member_output_gb * 1024 * 1024 * 1024,
            max_total_output_bytes=settings.max_total_output_gb * 1024 * 1024 * 1024,
            max_compression_ratio=settings.max_compression_ratio,
            batch_memory_limit=settings.batch_memory_limit_mb * 1024 * 1024,
            conflict_policy=policy,
            preserve_folder_structure=preserve,
            create_empty_folders=empty_dirs,
            verify_crc=settings.verify_crc,
            cleanup_temp_on_cancel=settings.cleanup_temp_on_cancel,
        )

        with self._lock:
            self._records[session_id] = record
            self._backends[session_id] = backend
            self._archives[session_id] = archive

        self.history_store.upsert_session(record)
        self.event_bus.publish(StructuredEvent(
            event="session_created",
            session_id=session_id,
            status="created",
            payload={"archive_name": archive.display_name, "total_selected": record.total_selected},
        ))
        return record

    def _on_backend_status(self, session_id: str, message: str) -> None:
        self.event_bus.publish(StructuredEvent(
            event="diagnostic",
            session_id=session_id,
            status="info",
            payload={"message": message},
        ))

    def _on_backend_done(self, session_id: str, had_errors: bool) -> None:
        with self._lock:
            rec = self._records.get(session_id)
            backend = self._backends.get(session_id)
            if rec is None:
                return
            if rec.state != "cancelled":
                rec.state = "completed_with_errors" if had_errors else "completed"
            if backend is not None:
                rec.network_bytes_received = backend.get_network_bytes()
            rec.updated_at = _now_iso()
            rec.recompute_counts()
            self.history_store.upsert_session(rec)

    def _apply_event_to_record(self, session_id: str, ev: StructuredEvent) -> None:
        with self._lock:
            rec = self._records.get(session_id)
            if rec is None:
                return
            rec.updated_at = _now_iso()
            if ev.event == "session_started":
                rec.state = "running"
            elif ev.event == "session_plan_ready":
                plan_data = ev.payload.get("execution_plan")
                if isinstance(plan_data, dict):
                    rec.execution_plan = plan_data
            elif ev.event == "session_paused":
                rec.state = "paused"
                for f in rec.files.values():
                    if f.status == "downloading":
                        f.status = "paused"
            elif ev.event == "session_resumed":
                rec.state = "running"
                for f in rec.files.values():
                    if f.status == "paused":
                        f.status = "downloading"
            elif ev.event == "session_cancelled":
                rec.state = "cancelled"
                for f in rec.files.values():
                    if f.status in ("waiting", "queued", "downloading", "paused", "retrying"):
                        f.status = "cancelled"
            elif ev.event == "session_completed":
                rec.state = ev.status or "completed"

            frec = rec.files.get(ev.entry_id)
            if frec is not None:
                def _next_seq() -> int:
                    val = self._order_counters.get(session_id, 0) + 1
                    self._order_counters[session_id] = val
                    return val

                if ev.event == "file_started":
                    frec.status = "downloading"
                    frec.started_at = frec.started_at or ev.timestamp
                    if not frec.started_order:
                        frec.started_order = _next_seq()
                elif ev.event == "file_progress":
                    frec.status = "downloading"
                    frec.bytes_written = ev.bytes_written
                    if ev.percentage is not None:
                        frec.percentage = ev.percentage
                    if not frec.started_order:
                        frec.started_order = _next_seq()
                elif ev.event == "file_retrying":
                    frec.status = "retrying"
                    frec.retry_count = ev.retry_count
                    frec.error_code = ev.error_code
                    frec.error_message = ev.error_message
                elif ev.event == "file_completed":
                    frec.status = "completed"
                    frec.bytes_written = ev.bytes_written
                    frec.percentage = 100.0
                    frec.output_path = ev.output_path or frec.output_path
                    frec.ended_at = ev.timestamp
                    frec.error_code = ""
                    frec.error_message = ""
                    if not frec.completed_order:
                        frec.completed_order = _next_seq()
                elif ev.event == "file_skipped":
                    frec.status = "skipped"
                    frec.percentage = 100.0
                    frec.output_path = ev.output_path or frec.output_path
                    frec.ended_at = ev.timestamp
                    if not frec.completed_order:
                        frec.completed_order = _next_seq()
                elif ev.event == "file_failed":
                    frec.status = "conflict" if ev.status == "conflict" else "failed"
                    frec.retry_count = ev.retry_count
                    frec.error_code = ev.error_code
                    frec.error_message = ev.error_message
                    frec.output_path = ev.output_path or frec.output_path
                    frec.ended_at = ev.timestamp
                    rec.error_summary = ev.error_message or rec.error_summary
                    if not frec.completed_order:
                        frec.completed_order = _next_seq()
                elif ev.event == "destination_conflict":
                    frec.status = "conflict"
                    frec.output_path = ev.output_path or frec.output_path

            rec.recompute_counts()
            if not ev.is_replaceable_progress and ev.event in (
                "session_started", "session_plan_ready", "session_paused", "session_resumed", "session_cancelled", "session_completed"
            ):
                self.history_store.upsert_session(rec)

    def start_session(self, session_id: str) -> None:
        with self._lock:
            rec = self._records.get(session_id)
            backend = self._backends.get(session_id)
            if rec is None or backend is None:
                raise KeyError(f"Unknown download session: {session_id}")
            rec.state = "running"
            rec.updated_at = _now_iso()
            for f in rec.files.values():
                if f.status == "waiting":
                    f.status = "queued"
            self.history_store.upsert_session(rec)
            entry_ids = list(rec.selected_entry_ids)
        backend.start_entries(entry_ids)

    def pause_session(self, session_id: str) -> None:
        with self._lock:
            backend = self._backends.get(session_id)
        if backend:
            backend.pause()

    def resume_session(self, session_id: str) -> None:
        with self._lock:
            backend = self._backends.get(session_id)
        if backend:
            backend.resume()

    def cancel_session(self, session_id: str) -> None:
        with self._lock:
            backend = self._backends.get(session_id)
        if backend:
            backend.cancel()

    def retry_failed(self, session_id: str) -> None:
        with self._lock:
            rec = self._records.get(session_id)
            backend = self._backends.get(session_id)
            if rec is None or backend is None:
                return
            for f in rec.files.values():
                if f.status in ("failed", "conflict", "cancelled"):
                    f.status = "queued"
                    f.error_code = ""
                    f.error_message = ""
            rec.state = "running"
            self.history_store.upsert_session(rec)
        backend.retry_failed()

    def get_session(self, session_id: str) -> Optional[DownloadSessionRecord]:
        with self._lock:
            return self._records.get(session_id)

    def list_sessions(self) -> list[DownloadSessionRecord]:
        with self._lock:
            return list(self._records.values())

    def active_session_count(self) -> int:
        with self._lock:
            return sum(1 for r in self._records.values() if r.state in ("running", "paused"))

    def get_aggregate_speed_bps(self) -> int:
        with self._lock:
            backends = [
                self._backends[sid]
                for sid, rec in self._records.items()
                if rec.state == "running" and sid in self._backends
            ]
        return sum(int(b.get_speed_mb() * 1024 * 1024) for b in backends)

    def shutdown_all(self, wait_seconds: float = 5.0) -> bool:
        """Gracefully cancel active sessions, wait up to wait_seconds, and persist state."""
        with self._lock:
            active_items = [
                (sid, self._records[sid], self._backends[sid])
                for sid in list(self._records.keys())
                if self._records[sid].state in ("running", "paused") and sid in self._backends
            ]
        if not active_items:
            with self._lock:
                for b in self._backends.values():
                    b.close()
            return True

        for _sid, rec, backend in active_items:
            rec.interrupted_on_exit = True
            backend.cancel()

        all_stopped = True
        per_wait = max(0.5, wait_seconds / max(len(active_items), 1))
        for _sid, rec, backend in active_items:
            if not backend.wait(timeout=per_wait):
                all_stopped = False
            rec.state = "interrupted"
            rec.updated_at = _now_iso()
            rec.network_bytes_received = backend.get_network_bytes()
            rec.recompute_counts()
            self.history_store.upsert_session(rec)
            backend.save_state()

        if all_stopped:
            with self._lock:
                for b in self._backends.values():
                    b.close()
        return all_stopped
