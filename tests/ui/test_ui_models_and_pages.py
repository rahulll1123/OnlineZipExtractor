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
    # Folder rows are hidden in the file table by default; only the 1 file row is shown
    assert win.explorer_page._proxy_model.rowCount() == 1
    assert win.explorer_page.ext_combo.count() == 2  # "All Types" + "TXT" (no "Folder")

    # Select all and start extraction
    win.explorer_page._select_all()
    win.explorer_page._start_extraction()
    assert win.stack.currentIndex() == MainWindow.PAGE_DOWNLOADS

    sid = win.downloads_page._active_session_id
    assert sid
    assert dl_svc._backends[sid].wait(timeout=10.0)
    win._flush_events()
    qapp.processEvents()

    # Extracted under <out_dir>/<zip_head_folder>/docs/note.txt
    assert (out_dir / "e2e" / "docs" / "note.txt").read_text(encoding="utf-8") == "UI E2E Extraction Works!"
    assert win.downloads_page._model.record_at(0).status in ("completed", "skipped")

    # Verify History page shows session
    win.navigate_to(MainWindow.PAGE_HISTORY)
    assert win.history_page.tree.topLevelItemCount() >= 1

    # Clear completed rows in Downloads UI leaves extracted file & history intact
    win.navigate_to(MainWindow.PAGE_DOWNLOADS)
    win.downloads_page._clear_completed_clicked()
    assert (out_dir / "e2e" / "docs" / "note.txt").exists()
    assert len(hist_svc.list_sessions()) >= 1

    win.close()


def test_settings_presets_units_no_raw_html_and_help_dialog(qapp, tmp_path):
    from models.settings import SETTING_SPECS
    from ui.dialogs.help_dialog import HelpDialog
    from ui.widgets.preset_value_input import PresetValueInput

    # Multi-unit conversion check (chunk_size_kb supports KB and MB)
    inp = PresetValueInput(SETTING_SPECS["chunk_size_kb"])
    inp.set_value(2048)
    assert inp.value() == 2048
    inp._set_custom_mode(True)
    # 2048 KB auto-selected MB unit (index 1, value 2)
    assert inp.unit_combo.currentText() == "MB"
    assert inp.spin.value() == 2
    inp.spin.setValue(4)
    assert inp.value() == 4096

    # Verify SettingsPage renders labels without raw <small> HTML
    paths = resolve_data_paths(str(tmp_path / "data"))
    bus = EventCoalescingBus()
    settings_svc = SettingsService(paths, SettingsStore(paths.settings_file))
    from ui.pages.settings_page import SettingsPage
    page = SettingsPage(settings_svc)
    from PySide6.QtWidgets import QLabel
    for lbl in page.findChildren(QLabel):
        assert "<small" not in lbl.text()

    # Verify HelpDialog opens cleanly
    dlg = HelpDialog()
    assert dlg.windowTitle().startswith("ZipOpener")
    dlg.close()


def test_3000_file_selection_is_fast_and_does_not_freeze(qapp):
    import time
    entries = []
    for i in range(3000):
        folder = f"pack_{i // 100}/sub_{i % 10}"
        raw = ZipEntry(f"{folder}/item_{i:04d}.json", 512, 200, i & 0xFFFFFFFF, False, header_offset=i * 300, raw_span=250, entry_index=i)
        entries.append(ArchiveEntryModel.from_zip_entry(raw, i))

    table = ArchiveTableModel()
    tree = ArchiveTreeModel()
    table.set_entries(entries)
    tree.set_entries("big.zip", entries)

    t0 = time.perf_counter()
    all_ids = {e.entry_id for e in entries}
    table.set_checked_ids(all_ids)
    tree.sync_checked_ids(table.checked_ids())
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert len(table.checked_ids()) == 3000
    assert elapsed_ms < 500.0, f"3000-file selection took {elapsed_ms:.1f}ms"


def test_loading_overlay_toast_zero_layout_shift_and_configurable_columns(qapp, tmp_path):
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
    qapp.processEvents()

    # 1. Verify LoadingOverlay & ToastBanner do NOT shift Invert button position
    pos_before = win.explorer_page.sel_invert_btn.pos()
    win.explorer_page._loading_overlay.show_loading("Loading test…")
    win._show_toast("Floating Z-axis alert!", "info")
    qapp.processEvents()
    pos_during = win.explorer_page.sel_invert_btn.pos()
    assert pos_during == pos_before
    assert win.explorer_page._loading_overlay.isVisible()
    assert win.toast.isVisible()
    win.explorer_page._loading_overlay.hide_loading()
    win.toast.hide()

    # 2. Verify Columns button removed (header context menu remains) and columns toggle/persist
    assert not hasattr(win.explorer_page, "columns_btn")
    for col_idx in (
        ArchiveTableModel.COL_CSIZE,
        ArchiveTableModel.COL_RATIO,
        ArchiveTableModel.COL_TYPE,
        ArchiveTableModel.COL_PATH,
    ):
        win.explorer_page._column_actions[col_idx].setChecked(False)
    assert win.explorer_page.table_view.isColumnHidden(ArchiveTableModel.COL_CSIZE) is True
    assert win.explorer_page.table_view.isColumnHidden(ArchiveTableModel.COL_SIZE) is False
    assert win.explorer_page.table_view.isColumnHidden(ArchiveTableModel.COL_STATUS) is False
    assert settings_svc.get_settings().explorer_visible_columns == ["Uncompressed", "Status"]

    # 3. Verify wide search bar & URL input proportions
    assert win.explorer_page.search_input.width() > win.explorer_page.ext_combo.width()
    assert win.explorer_page.url_input.width() > win.explorer_page.recent_combo.width()

    # 4. Verify icon_style revert option & folder tree visibility toggle in Settings
    s = settings_svc.get_settings()
    s.icon_style = "system_native"
    s.show_folder_tree = False
    settings_svc.update_settings(s)
    qapp.processEvents()
    assert win.explorer_page._table_model._icon_cache._icon_style == "system_native"
    assert not win.explorer_page.tree_view.isVisibleTo(win.explorer_page)

    s.icon_style = "theme_svg"
    s.show_folder_tree = True
    settings_svc.update_settings(s)
    qapp.processEvents()
    assert win.explorer_page._table_model._icon_cache._icon_style == "theme_svg"
    assert win.explorer_page.tree_view.isVisibleTo(win.explorer_page)

    # 5. Verify SettingsPage save_settings shows spinner overlay cleanly
    win.navigate_to(MainWindow.PAGE_SETTINGS)
    win.settings_page.save_settings()
    assert win.settings_page._loading_overlay.isVisible()
    qapp.processEvents()

    win.close()


def test_downloads_page_live_active_filter_append_order_sync_and_plan_dialog(qapp, tmp_path):
    from PySide6.QtCore import Qt
    from ui.dialogs.plan_info_dialog import PlanInfoDialog
    from ui.models.download_table_model import DownloadFilterProxyModel, DownloadTableModel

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

    # Build a synthetic archive & session without starting worker thread so we can drive deterministic events
    entries = [
        ArchiveEntryModel.from_zip_entry(ZipEntry("f0.bin", 1000, 500, 1, False, header_offset=0, raw_span=530, entry_index=0), 0),
        ArchiveEntryModel.from_zip_entry(ZipEntry("f1.bin", 2000, 900, 2, False, header_offset=530, raw_span=930, entry_index=1), 1),
        ArchiveEntryModel.from_zip_entry(ZipEntry("f2.bin", 3000, 1200, 3, False, header_offset=1460, raw_span=1230, entry_index=2), 2),
    ]
    archive = ArchiveModel(
        archive_id="arc-test",
        source_url="http://127.0.0.1/test.zip",
        source_url_redacted="http://127.0.0.1/test.zip",
        final_url_redacted="http://127.0.0.1/test.zip",
        host="127.0.0.1",
        display_name="test.zip",
        archive_size=3000,
        total_entries=3,
        file_count=3,
        folder_count=0,
        zip64=False,
        parser_strategy="Direct",
        range_supported=True,
        etag="",
        last_modified="",
        content_length=3000,
        http_status=206,
        latency_ms=1.0,
        cd_offset=2700,
        cd_size=250,
        eocd_offset=2950,
        cd_fingerprint="fp-test",
        validated_at="2026-12-03T03:20:00",
        state="ready",
        entries=entries,
        head_folder_name="test",
    )
    rec = dl_svc.create_session(archive, [e.entry_id for e in entries], str(tmp_path / "out"))
    win.downloads_page.set_active_session(rec.session_id)
    win.navigate_to(MainWindow.PAGE_DOWNLOADS)

    dp = win.downloads_page
    proxy = dp._proxy

    # 1. Default "All" preserves fixed insertion order [f0, f1, f2]
    assert [proxy.index(r, 0).data() for r in range(proxy.rowCount())] == ["f0.bin", "f1.bin", "f2.bin"]

    # 2. Select "Active (Downloading / Retrying)": initially empty, newly started rows append at bottom
    dp.status_combo.setCurrentText(DownloadFilterProxyModel.ACTIVE_FILTER_LABEL)
    assert proxy.rowCount() == 0

    ev_start_2 = StructuredEvent(event="file_started", session_id=rec.session_id, entry_id=entries[2].entry_id, status="downloading", percentage=0.0)
    ev_prog_2 = StructuredEvent(event="file_progress", session_id=rec.session_id, entry_id=entries[2].entry_id, status="downloading", bytes_written=1500, percentage=50.0)
    dl_svc._apply_event_to_record(rec.session_id, ev_start_2)
    dl_svc._apply_event_to_record(rec.session_id, ev_prog_2)
    dp.handle_events([ev_start_2, ev_prog_2])
    assert [proxy.index(r, 0).data() for r in range(proxy.rowCount())] == ["f2.bin"]
    assert proxy.index(0, DownloadTableModel.COL_PROGRESS).data() == "50.0%"

    # Now start f0 -> must APPEND AT BOTTOM after f2.bin!
    ev_start_0 = StructuredEvent(event="file_started", session_id=rec.session_id, entry_id=entries[0].entry_id, status="downloading", percentage=0.0)
    ev_prog_0 = StructuredEvent(event="file_progress", session_id=rec.session_id, entry_id=entries[0].entry_id, status="downloading", bytes_written=250, percentage=25.0)
    dl_svc._apply_event_to_record(rec.session_id, ev_start_0)
    dl_svc._apply_event_to_record(rec.session_id, ev_prog_0)
    dp.handle_events([ev_start_0, ev_prog_0])
    assert [proxy.index(r, 0).data() for r in range(proxy.rowCount())] == ["f2.bin", "f0.bin"]
    assert proxy.index(1, DownloadTableModel.COL_PROGRESS).data() == "25.0%"

    # Switch away & mutate progress in service, then navigate back -> sync_from_service catches live percentage
    win.navigate_to(MainWindow.PAGE_HISTORY)
    ev_prog_0_b = StructuredEvent(event="file_progress", session_id=rec.session_id, entry_id=entries[0].entry_id, status="downloading", bytes_written=750, percentage=75.0)
    dl_svc._apply_event_to_record(rec.session_id, ev_prog_0_b)
    win.navigate_to(MainWindow.PAGE_DOWNLOADS)
    assert proxy.index(1, DownloadTableModel.COL_PROGRESS).data() == "75.0%"

    # Complete f2 -> leaves Active filter cleanly; "All" still holds original [f0, f1, f2]
    ev_done_2 = StructuredEvent(event="file_completed", session_id=rec.session_id, entry_id=entries[2].entry_id, status="completed", bytes_written=3000, percentage=100.0)
    dl_svc._apply_event_to_record(rec.session_id, ev_done_2)
    dp.handle_events([ev_done_2])
    assert [proxy.index(r, 0).data() for r in range(proxy.rowCount())] == ["f0.bin"]
    dp.status_combo.setCurrentText("All")
    assert [proxy.index(r, 0).data() for r in range(proxy.rowCount())] == ["f0.bin", "f1.bin", "f2.bin"]

    # 3. Verify PlanInfoDialog displays Thread -> Batch (with file children) and single-thread explanation
    sample_plan = {
        "configured_parallel": True,
        "configured_max_workers": 6,
        "network_allowed_workers": 6,
        "network_probe": {"probed": 6, "allowed_workers": 6, "succeeded": 6, "latency_ms": 18.4, "reason": "Accepted 6/6."},
        "effective_workers": 1,
        "single_thread_reasons": ["Batching consolidated all 3 files into 1 HTTP Range request."],
        "plan_notes": [],
        "batching_enabled": True,
        "max_batch_bytes": 32 * 1024 * 1024,
        "effective_batch_bytes": 32 * 1024 * 1024,
        "max_gap_bytes": 512 * 1024,
        "large_file_threshold": 8 * 1024 * 1024,
        "total_files": 3,
        "dir_tasks": 0,
        "http_requests": 1,
        "batched_requests": 1,
        "single_requests": 0,
        "requests_saved": 2,
        "threads": [{
            "thread_index": 1,
            "job_count": 1,
            "file_count": 3,
            "wire_bytes": 2690,
            "uncompressed_bytes": 6000,
            "jobs": [{
                "job_id": "batch-1",
                "kind": "batch",
                "reason": "Coalesced 3 adjacent small files",
                "range_start": 0,
                "range_end": 2689,
                "wire_span": 2690,
                "uncompressed_bytes": 6000,
                "files": [
                    {"entry_id": e.entry_id, "path": e.filename, "file_size": e.file_size, "compress_size": e.compress_size, "header_offset": e.header_offset, "raw_span": e.raw_span}
                    for e in entries
                ],
            }],
        }],
    }
    dlg = PlanInfoDialog("test.zip", rec.session_id, sample_plan, tokens=tm.tokens, parent=win)
    assert dlg.reason_card.isVisibleTo(dlg) is True
    assert dlg.tree.topLevelItemCount() == 1
    thread_node = dlg.tree.topLevelItem(0)
    assert thread_node.text(0) == "Thread 1"
    assert thread_node.childCount() == 1
    batch_node = thread_node.child(0)
    assert batch_node.text(1) == "Batch Request"
    assert batch_node.childCount() == 3
    assert [batch_node.child(i).text(0) for i in range(3)] == ["f0.bin", "f1.bin", "f2.bin"]
    dlg.close()

    # 4. Verify zero widget geometry overlap on DownloadsPage & ArchiveExplorerPage at minimum size (1024x680)
    win.resize(1024, 680)
    win.navigate_to(MainWindow.PAGE_DOWNLOADS)
    qapp.processEvents()
    qapp.processEvents()
    dl_controls = [
        dp.session_combo, dp.pause_btn, dp.resume_btn, dp.cancel_btn, dp.retry_btn,
        dp.open_dest_btn, dp.plan_info_btn, dp.view_log_btn, dp.clear_completed_btn,
    ]
    for i in range(len(dl_controls)):
        for j in range(i + 1, len(dl_controls)):
            assert not dl_controls[i].geometry().intersects(dl_controls[j].geometry()), (
                f"Overlap between {dl_controls[i].text() if hasattr(dl_controls[i], 'text') else dl_controls[i]} "
                f"and {dl_controls[j].text() if hasattr(dl_controls[j], 'text') else dl_controls[j]}"
            )

    win.navigate_to(MainWindow.PAGE_EXPLORER)
    qapp.processEvents()
    qapp.processEvents()
    ex = win.explorer_page
    assert ex.main_splitter.handleWidth() <= 6
    ex_row3 = [ex.effective_dest_lbl, ex.check_conflicts_btn, ex.start_extract_btn]
    for i in range(len(ex_row3)):
        for j in range(i + 1, len(ex_row3)):
            if ex_row3[i].isVisible() and ex_row3[j].isVisible():
                assert not ex_row3[i].geometry().intersects(ex_row3[j].geometry())

    win.close()
