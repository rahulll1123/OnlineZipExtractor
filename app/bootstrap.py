"""Application dependency wiring and startup bootstrap."""
from __future__ import annotations

from dataclasses import dataclass

from backend.logger import configure_logging, get_logger
from persistence.history_store import HistoryStore
from persistence.paths import AppDataPaths, resolve_data_paths
from persistence.settings_store import SettingsStore
from services.archive_service import ArchiveService
from services.diagnostics_service import DiagnosticsService
from services.download_service import DownloadService
from services.event_bus import EventCoalescingBus
from services.history_service import HistoryService
from services.settings_service import SettingsService


@dataclass
class AppContainer:
    paths: AppDataPaths
    event_bus: EventCoalescingBus
    settings_service: SettingsService
    archive_service: ArchiveService
    download_service: DownloadService
    history_service: HistoryService
    diagnostics_service: DiagnosticsService


def build_container(override_data_dir: str = "") -> AppContainer:
    paths = resolve_data_paths(override_data_dir=override_data_dir)
    configure_logging(log_dir=paths.logs_dir)
    log = get_logger()
    log.info("ZipOpener starting. Data dir: %s (portable=%s)", paths.data_dir, paths.is_portable)

    event_bus = EventCoalescingBus()
    settings_store = SettingsStore(paths.settings_file)
    history_store = HistoryStore(paths.history_file)

    settings_service = SettingsService(paths, settings_store)
    archive_service = ArchiveService(settings_service, event_bus)
    download_service = DownloadService(paths, settings_service, history_store, event_bus)
    history_service = HistoryService(history_store)
    diagnostics_service = DiagnosticsService(paths, download_service, event_bus)

    return AppContainer(
        paths=paths,
        event_bus=event_bus,
        settings_service=settings_service,
        archive_service=archive_service,
        download_service=download_service,
        history_service=history_service,
        diagnostics_service=diagnostics_service,
    )
