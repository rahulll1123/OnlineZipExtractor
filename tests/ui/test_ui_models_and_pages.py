"""UI model/view, duplicate entry, theme switching, and settings validation tests."""
from __future__ import annotations

import zipfile

from backend.zip_reader import ZipEntry
from models.archive import ArchiveModel
from models.entry import ArchiveEntryModel
from models.events import StructuredEvent
from models.session import SessionFileRecord
from models.settings import AppSettings
from persistence.history_store import HistoryStore
from persistence.paths import resolve_data_paths
from persistence.settings_store import SettingsStore
from services.archive_service import ArchiveService
from services.diagnostics_service import DiagnosticsService
from services.download_service import DownloadService
from services.event_bus import EventCoalescingBus
from services.history_service import HistoryService
from services.settings_service import SettingsService
from ui.main_window import MainWindow
from ui.models.archive_table_model import ArchiveFilterProxyModel, ArchiveTableModel
from ui.models.archive_tree_model import ArchiveTreeModel
from ui.models.download_table_model import DownloadTableModel
from ui.themes import ThemeManager


def test_duplicate_entries_distinct_and_selection_stable_across_sort(qapp):
    e1 = ArchiveEntryModel.from_zip_entry(
        ZipEntry("dir/dup.txt", 100, 50, 0x11111111, False, header_offset=0, raw_span=80, entry_index=0), 0
    )
    e2 = ArchiveEntryModel.from_zip_entry(
        ZipEntry("dir/dup.txt", 250, 90, 0x22222222, False, header_offset=100, raw_span=120, entry_index=1), 1
    )
    e3 = ArchiveEntryModel.from_zip_entry(
        ZipEntry("other/alpha.txt", 40, 40, 0x33333333, False, header_offset=250, raw_span=70, entry_index=2), 2
    )
    assert e1.entry_id != e2.entry_id

    model = ArchiveTableModel()
    proxy = ArchiveFilterProxyModel()
    proxy.setSourceModel(model)
    model.set_entries([e1, e2, e3])

    assert proxy.rowCount() == 3
    model.set_entries_checked([e2.entry_id], True)
    assert model.checked_ids() == {e2.entry_id}

    # Sort descending by uncompressed size
    from PySide6.QtCore import Qt
    proxy.sort(ArchiveTableModel.COL_SIZE, Qt.SortOrder.DescendingOrder)
    assert model.checked_ids() == {e2.entry_id}

    # Tree partial selection check
    tree = ArchiveTreeModel()
    tree.set_entries("dup.zip", [e1, e2, e3])
    tree.sync_checked_ids({e2.entry_id})
    dir_idx = tree.index_for_path("dir")
    assert dir_idx.isValid()
    from PySide6.QtCore import Qt
    assert tree.data(dir_idx, Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.PartiallyChecked


def test_download_table_model_updates_only_affected_rows(qapp):
    records = [
        SessionFileRecord("e-0", "a.bin", "a.bin", status="queued", expected_bytes=1000),
        SessionFileRecord("e-1", "b.bin", "b.bin", status="queued", expected_bytes=2000),
    ]
    model = DownloadTableModel()
    model.set_records(records)

    changed_ranges = []
    model.dataChanged.connect(lambda tl, br, _roles=None: changed_ranges.append((tl.row(), br.row())))

    model.apply_events([
        StructuredEvent(event="file_progress", entry_id="e-1", bytes_written=1000, percentage=50.0),
    ])
    assert changed_ranges == [(1, 1)]
    assert model.record_at(1).bytes_written == 1000
    assert model.record_at(0).bytes_written == 0


def test_main_window_themes_and_settings_validation(qapp, tmp_path):
    paths = resolve_data_paths(str(tmp_path / "data"))
    bus = EventCoalescingBus()
    settings_svc = SettingsService(paths, SettingsStore(paths.settings_file))
    history_store = HistoryStore(paths.history_file)
    archive_svc = ArchiveService(settings_svc, bus)
    dl_svc = DownloadService(paths, settings_svc, history_store, bus)
    hist_svc = HistoryService(history_store)
    diag_svc = DiagnosticsService(paths, dl_svc, bus)
    tm = ThemeManager("light")
    tm.apply(qapp, "light")

    win = MainWindow(
        settings_service=settings_svc,
        archive_service=archive_svc,
        download_service=dl_svc,
        history_service=hist_svc,
        diagnostics_service=diag_svc,
        event_bus=bus,
        theme_manager=tm,
    )
    win.show()

    # Switch themes
    win._apply_theme_preference("dark")
    assert tm.tokens.is_dark is True
    win._apply_theme_preference("light")
    assert tm.tokens.is_dark is False

    # Settings validation enforces backend bounds
    bad = AppSettings(max_workers=999)
    errs = settings_svc.update_settings(bad)
    assert "max_workers" in errs

    win.close()


def test_end_to_end_explorer_to_downloads_and_history_ui(qapp, range_server, tmp_path):
    from tests.conftest import build_zip_bytes
    zip_data = build_zip_bytes([
        ("docs/", b"", zipfile.ZIP_STORED),
        ("docs/note.txt", b"UI E2E Extraction Works!", zipfile.ZIP_DEFLATED),
    ])
    url = range_server.add_route("/e2e.zip", zip_data)
    out_dir = tmp_path / "e2e_out"

    paths = resolve_data_paths(str(tmp_path / "data"))
    bus = EventCoalescingBus()
    settings_svc = SettingsService(paths, SettingsStore(paths.settings_file))
    s = settings_svc.get_settings()
    s.default_output_dir = str(out_dir)
    s.conflict_policy = "overwrite"
    settings_svc.update_settings(s)

    history_store = HistoryStore(paths.history_file)
    archive_svc = ArchiveService(settings_svc, bus)
    dl_svc = DownloadService(paths, settings_svc, history_store, bus)
    hist_svc = HistoryService(history_store)
    diag_svc = DiagnosticsService(paths, dl_svc, bus)
    tm = ThemeManager("light")
    tm.apply(qapp, "light")

    win = MainWindow(
        settings_service=settings_svc,
        archive_service=archive_svc,
        download_service=dl_svc,
        history_service=hist_svc,
        diagnostics_service=diag_svc,
        event_bus=bus,
        theme_manager=tm,
    )
    win.show()
    win.explorer_page.set_url_and_open(url)

    # Pump Qt events until archive opens
    import time
    deadline = time.monotonic() + 5.0
    while win.explorer_page._current_archive is None and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.02)
    assert win.explorer_page._current_archive is not None
    assert win.explorer_page._table_model.rowCount() == 2

    # Select all and start extraction
    win.explorer_page._select_all()
    win.explorer_page._start_extraction()
    assert win.stack.currentIndex() == MainWindow.PAGE_DOWNLOADS

    sid = win.downloads_page._active_session_id
    assert sid
    assert dl_svc._backends[sid].wait(timeout=10.0)
    win._flush_events()
    qapp.processEvents()

    assert (out_dir / "docs" / "note.txt").read_text(encoding="utf-8") == "UI E2E Extraction Works!"
    assert win.downloads_page._model.record_at(1).status in ("completed", "skipped")

    # Verify History page shows session
    win.navigate_to(MainWindow.PAGE_HISTORY)
    assert win.history_page.table.rowCount() >= 1

    # Clear completed rows in Downloads UI leaves extracted file & history intact
    win.navigate_to(MainWindow.PAGE_DOWNLOADS)
    win.downloads_page._clear_completed_clicked()
    assert (out_dir / "docs" / "note.txt").exists()
    assert len(hist_svc.list_sessions()) >= 1

    win.close()
