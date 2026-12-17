"""Download Manager page with coalesced progress updates, delegates, and session controls."""
from __future__ import annotations

from datetime import datetime
import os
import time
from typing import Optional

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMessageBox, QProgressBar, QPushButton, QSizePolicy, QTableView, QVBoxLayout, QWidget,
)

from backend.zip_reader import human_size
from models.events import StructuredEvent
from models.session import DownloadSessionRecord
from services.download_service import DownloadService
from services.settings_service import SettingsService
from ui.delegates.progress_delegate import ProgressDelegate
from ui.delegates.status_delegate import StatusDelegate
from ui.dialogs.plan_info_dialog import PlanInfoDialog
from ui.models.download_table_model import DownloadFilterProxyModel, DownloadTableModel
from ui.themes import LIGHT_TOKENS, ThemeTokens
from ui.themes.icons import get_themed_icon


def _format_duration(seconds: float) -> str:
    sec = max(0, int(seconds))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


class DownloadsPage(QWidget):
    open_diagnostics_requested = Signal(str)
    notify = Signal(str, str)

    def __init__(
        self,
        download_service: DownloadService,
        settings_service: SettingsService,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.download_service = download_service
        self.settings_service = settings_service
        self._active_session_id: str = ""
        self._session_start_mono: dict[str, float] = {}
        self._last_session_sig: tuple = ()
        self._tokens: ThemeTokens = LIGHT_TOKENS

        self._model = DownloadTableModel(self)
        self._proxy = DownloadFilterProxyModel(self)
        self._proxy.setSourceModel(self._model)
        self._progress_delegate = ProgressDelegate(self, self._tokens)
        self._status_delegate = StatusDelegate(self, self._tokens)

        self._build_ui()
        self._connect_signals()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        # Top Session Selector & Controls
        top_card = QFrame()
        top_card.setObjectName("Card")
        top_layout = QVBoxLayout(top_card)
        top_layout.setContentsMargins(10, 10, 10, 10)
        top_layout.setSpacing(6)

        hdr_row1 = QHBoxLayout()
        hdr_row1.setSpacing(6)
        self.session_combo = QComboBox()
        self.session_combo.setMinimumWidth(160)
        self.session_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.session_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.session_combo.setMinimumContentsLength(16)
        self.session_combo.setMaxVisibleItems(10)
        self.pause_btn = QPushButton("Pause")
        self.resume_btn = QPushButton("Resume")
        self.cancel_btn = QPushButton("Cancel")

        hdr_row1.addWidget(QLabel("Session:"))
        hdr_row1.addWidget(self.session_combo, 1)
        hdr_row1.addWidget(self.pause_btn)
        hdr_row1.addWidget(self.resume_btn)
        hdr_row1.addWidget(self.cancel_btn)
        top_layout.addLayout(hdr_row1)

        hdr_row2 = QHBoxLayout()
        hdr_row2.setSpacing(6)
        self.retry_btn = QPushButton("Retry Failed")
        self.open_dest_btn = QPushButton("Open Folder")
        self.plan_info_btn = QPushButton("Plan && Threads")
        self.plan_info_btn.setToolTip(
            "Inspect network concurrency probe, batch groupings, per-thread file assignments, and single-thread explanation"
        )
        self.view_log_btn = QPushButton("Session Log")
        self.clear_completed_btn = QPushButton("Clear Completed")

        hdr_row2.addWidget(self.retry_btn)
        hdr_row2.addWidget(self.open_dest_btn)
        hdr_row2.addWidget(self.plan_info_btn)
        hdr_row2.addWidget(self.view_log_btn)
        hdr_row2.addWidget(self.clear_completed_btn)
        hdr_row2.addStretch()
        top_layout.addLayout(hdr_row2)

        # Summary Grid
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(4)
        self.lbl_session_id = QLabel("Session: —")
        self.lbl_archive = QLabel("Archive: —")
        self.lbl_state = QLabel("State: Idle")
        self.lbl_counts = QLabel("Selected: 0 | Done: 0 | Failed: 0 | Pending: 0 | Skipped: 0")
        self.lbl_bytes = QLabel("Output: 0.0 B / 0.0 B")
        self.lbl_speed = QLabel("Speed: —")
        self.lbl_elapsed = QLabel("Elapsed: —")
        self.lbl_eta = QLabel("ETA: —")
        self.lbl_plan = QLabel("Plan: —")
        self.lbl_plan.setObjectName("MutedLabel")

        grid.addWidget(self.lbl_session_id, 0, 0)
        grid.addWidget(self.lbl_archive, 0, 1)
        grid.addWidget(self.lbl_state, 0, 2)
        grid.addWidget(self.lbl_speed, 0, 3)
        grid.addWidget(self.lbl_plan, 0, 4)
        grid.addWidget(self.lbl_counts, 1, 0, 1, 2)
        grid.addWidget(self.lbl_bytes, 1, 2)
        grid.addWidget(self.lbl_elapsed, 1, 3)
        grid.addWidget(self.lbl_eta, 1, 4)
        grid.setColumnStretch(1, 2)
        grid.setColumnStretch(4, 1)
        top_layout.addLayout(grid)

        prog_row = QHBoxLayout()
        self.overall_bar = QProgressBar()
        self.overall_bar.setRange(0, 100)
        self.overall_bar.setValue(0)
        self.overall_bar.setFormat("%p% (byte-weighted)")
        self.pause_note = QLabel(
            "Session pause/resume: unfinished members write to .part files and restart if interrupted."
        )
        self.pause_note.setObjectName("MutedLabel")
        prog_row.addWidget(self.overall_bar, 1)
        prog_row.addWidget(self.pause_note)
        top_layout.addLayout(prog_row)

        root.addWidget(top_card)

        # Filter Row
        filter_row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setPlaceholderText("Filter queue by filename or path…")
        self.status_combo = QComboBox()
        self.status_combo.setMaxVisibleItems(12)
        self.status_combo.addItems([
            "All",
            DownloadFilterProxyModel.ACTIVE_FILTER_LABEL,
            "Waiting", "Queued", "Downloading", "Paused",
            "Retrying", "Completed", "Failed", "Cancelled", "Skipped", "Conflict",
        ])
        filter_row.addWidget(self.search_input, 1)
        filter_row.addWidget(QLabel("Status:"))
        filter_row.addWidget(self.status_combo)
        root.addLayout(filter_row)

        # Download Table (Model/View + Delegates, zero per-row widgets)
        self.table_view = QTableView()
        self.table_view.setModel(self._proxy)
        self.table_view.setSortingEnabled(True)
        self.table_view.setAlternatingRowColors(True)
        self.table_view.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.table_view.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table_view.verticalHeader().setVisible(False)
        self.table_view.verticalHeader().setDefaultSectionSize(28)
        self.table_view.setItemDelegateForColumn(DownloadTableModel.COL_STATUS, self._status_delegate)
        self.table_view.setItemDelegateForColumn(DownloadTableModel.COL_PROGRESS, self._progress_delegate)

        hdr = self.table_view.horizontalHeader()
        hdr.setSortIndicatorShown(False)
        hdr.setSectionResizeMode(DownloadTableModel.COL_PATH, QHeaderView.ResizeMode.Stretch)
        self.table_view.setColumnWidth(DownloadTableModel.COL_STATUS, 115)
        self.table_view.setColumnWidth(DownloadTableModel.COL_PROGRESS, 150)
        self.table_view.setColumnWidth(DownloadTableModel.COL_BYTES, 150)
        self.table_view.setColumnWidth(DownloadTableModel.COL_RETRIES, 65)
        self.table_view.setColumnWidth(DownloadTableModel.COL_ERROR, 220)
        self.table_view.setColumnWidth(DownloadTableModel.COL_TIME, 90)
        root.addWidget(self.table_view, 1)

        self._update_controls_state(None)

    def _connect_signals(self) -> None:
        self.session_combo.currentIndexChanged.connect(self._on_session_selected)
        self.pause_btn.clicked.connect(self._pause_clicked)
        self.resume_btn.clicked.connect(self._resume_clicked)
        self.cancel_btn.clicked.connect(self._cancel_clicked)
        self.retry_btn.clicked.connect(self._retry_clicked)
        self.open_dest_btn.clicked.connect(self._open_destination)
        self.plan_info_btn.clicked.connect(self._show_plan_info)
        self.view_log_btn.clicked.connect(lambda: self.open_diagnostics_requested.emit(self._active_session_id))
        self.clear_completed_btn.clicked.connect(self._clear_completed_clicked)
        self.search_input.textChanged.connect(self._apply_filters)
        self.status_combo.currentTextChanged.connect(self._apply_filters)
        self.table_view.horizontalHeader().sectionClicked.connect(self._on_header_clicked)

    def _on_header_clicked(self, logical_index: int) -> None:
        hdr = self.table_view.horizontalHeader()
        hdr.setSortIndicatorShown(True)
        self._proxy.set_user_sort(True, logical_index, hdr.sortIndicatorOrder())

    def _current_selected_entry_id(self) -> str:
        cur = self.table_view.currentIndex()
        if not cur.isValid():
            return ""
        val = cur.data(DownloadTableModel.ENTRY_ID_ROLE)
        return str(val or "")

    def _restore_selected_entry_id(self, entry_id: str) -> None:
        if not entry_id:
            return
        for r in range(self._proxy.rowCount()):
            idx = self._proxy.index(r, 0)
            if idx.data(DownloadTableModel.ENTRY_ID_ROLE) == entry_id:
                self.table_view.setCurrentIndex(idx)
                return

    def _refresh_proxy_preserving_selection(self) -> None:
        sel_id = self._current_selected_entry_id()
        self._proxy.refresh_filter_and_order()
        self._restore_selected_entry_id(sel_id)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._progress_delegate.set_tokens(tokens)
        self._status_delegate.set_tokens(tokens)
        c = tokens.text_primary
        self.pause_btn.setIcon(get_themed_icon("pause", c, 15))
        self.resume_btn.setIcon(get_themed_icon("play", c, 15))
        self.cancel_btn.setIcon(get_themed_icon("x", c, 15))
        self.retry_btn.setIcon(get_themed_icon("refresh", c, 15))
        self.open_dest_btn.setIcon(get_themed_icon("folder-open", c, 15))
        self.plan_info_btn.setIcon(get_themed_icon("info", c, 15))
        self.view_log_btn.setIcon(get_themed_icon("activity", c, 15))
        self.clear_completed_btn.setIcon(get_themed_icon("trash", c, 15))
        self.table_view.viewport().update()

    def set_active_session(self, session_id: str) -> None:
        self._active_session_id = session_id
        self._session_start_mono.setdefault(session_id, time.monotonic())
        self.refresh_session_list(force=True)
        rec = self.download_service.get_session(session_id)
        if rec is not None:
            self._model.set_records(list(rec.files.values()))
            self._proxy.refresh_filter_and_order()
            self._refresh_summary(rec)

    def sync_from_service(self) -> None:
        """Synchronize table model, filter view, and summary with latest DownloadService state."""
        self.refresh_session_list()
        if not self._active_session_id:
            sessions = self.download_service.list_sessions()
            if sessions:
                self.set_active_session(sessions[-1].session_id)
            return
        rec = self.download_service.get_session(self._active_session_id)
        if rec is None:
            return
        if self._model.rowCount() == 0 and rec.files:
            self._model.set_records(list(rec.files.values()))
            self._refresh_proxy_preserving_selection()
        else:
            status_changed = self._model.sync_session_state(rec.files)
            if status_changed:
                self._refresh_proxy_preserving_selection()
        self._refresh_summary(rec)

    def refresh_session_list(self, *, force: bool = False) -> None:
        sessions = self.download_service.list_sessions()
        sig = tuple(
            (r.session_id, r.archive_name, r.state, r.completed_count, r.total_selected)
            for r in sessions
        )
        if not force and sig == self._last_session_sig:
            return
        self._last_session_sig = sig
        self.session_combo.blockSignals(True)
        self.session_combo.clear()
        for rec in sessions:
            self.session_combo.addItem(
                f"{rec.archive_name} ({rec.session_id}) — {rec.state} ({rec.completed_count}/{rec.total_selected})",
                rec.session_id,
            )
        if self._active_session_id:
            idx = self.session_combo.findData(self._active_session_id)
            if idx >= 0:
                self.session_combo.setCurrentIndex(idx)
        self.session_combo.blockSignals(False)

    def _on_session_selected(self, idx: int) -> None:
        sid = self.session_combo.itemData(idx)
        if sid and sid != self._active_session_id:
            self.set_active_session(sid)

    def handle_events(self, events: list[StructuredEvent]) -> None:
        """Apply coalesced event batch on the UI thread (called by 50 ms flush timer)."""
        session_events = [e for e in events if e.session_id == self._active_session_id] if self._active_session_id else []
        status_changed = False
        if session_events:
            self._model.apply_events(session_events)
            status_changed = self._model.last_status_changed

        needs_list_refresh = any(
            e.event in (
                "session_created", "session_started", "session_plan_ready",
                "session_paused", "session_resumed", "session_cancelled", "session_completed",
            )
            for e in events
        )
        # Also keep session_combo completion counter fresh on file completions
        any_file_terminal = any(
            e.event in ("file_completed", "file_failed", "file_skipped")
            for e in events
        )
        if needs_list_refresh or any_file_terminal:
            self.refresh_session_list()

        if self._active_session_id and (needs_list_refresh or not session_events):
            rec = self.download_service.get_session(self._active_session_id)
            if rec is not None:
                if self._model.sync_session_state(rec.files):
                    status_changed = True
                if any(e.event == "session_completed" and e.session_id == rec.session_id for e in events):
                    if rec.state == "completed":
                        self.notify.emit(f"Extraction finished: {rec.archive_name}", "success")
                        if self.settings_service.get_settings().open_output_on_complete and os.path.isdir(rec.destination_dir):
                            QDesktopServices.openUrl(QUrl.fromLocalFile(rec.destination_dir))
                    elif rec.state == "completed_with_errors":
                        self.notify.emit(f"Extraction finished with {rec.failed_count} error(s).", "warning")

        if status_changed:
            self._refresh_proxy_preserving_selection()

        self.refresh_active_summary()

    def refresh_active_summary(self) -> None:
        if not self._active_session_id:
            return
        rec = self.download_service.get_session(self._active_session_id)
        if rec is not None:
            self._refresh_summary(rec)

    def _refresh_summary(self, rec: DownloadSessionRecord) -> None:
        self.lbl_session_id.setText(f"Session: <b>{rec.session_id}</b>")
        arc_disp = rec.archive_name if len(rec.archive_name) <= 34 else f"{rec.archive_name[:20]}…{rec.archive_name[-11:]}"
        self.lbl_archive.setText(f"Archive: {arc_disp}")
        self.lbl_archive.setToolTip(rec.archive_name)
        self.lbl_state.setText(f"State: <b>{rec.state}</b>")

        pending = sum(
            1 for f in rec.files.values()
            if f.status in ("waiting", "queued", "downloading", "paused", "retrying")
        )
        self.lbl_counts.setText(
            f"Selected: {rec.total_selected} | Completed: {rec.completed_count} | "
            f"Failed: {rec.failed_count} | Pending: {pending} | Skipped: {rec.skipped_count}"
        )

        # Include in-flight bytes across downloading/paused/retrying/completed for smooth overall bar
        in_flight = sum(
            f.bytes_written for f in rec.files.values()
            if f.status in ("downloading", "paused", "retrying", "completed")
        )
        self.lbl_bytes.setText(f"Output: {human_size(in_flight)} / {human_size(rec.expected_output_bytes)}")
        if rec.expected_output_bytes > 0:
            pct = min(100, int((in_flight / rec.expected_output_bytes) * 100))
            self.overall_bar.setRange(0, 100)
            self.overall_bar.setValue(pct)
        else:
            self.overall_bar.setRange(0, 100)
            self.overall_bar.setValue(100 if rec.state == "completed" else 0)

        bps = self.download_service.get_aggregate_speed_bps() if rec.state == "running" else 0
        self.lbl_speed.setText(f"Speed: {human_size(bps)}/s" if bps > 0 else "Speed: —")

        started = self._session_start_mono.get(rec.session_id)
        elapsed = (time.monotonic() - started) if started else 0.0
        self.lbl_elapsed.setText(f"Elapsed: {_format_duration(elapsed)}" if started else "Elapsed: —")

        remaining_bytes = max(0, rec.expected_output_bytes - in_flight)
        if rec.state == "running" and bps > 1024 and elapsed >= 1.0 and remaining_bytes > 0:
            self.lbl_eta.setText(f"ETA: {_format_duration(remaining_bytes / bps)}")
        else:
            self.lbl_eta.setText("ETA: —")

        plan = rec.execution_plan or {}
        if plan:
            eff_w = int(plan.get("effective_workers", 1) or 1)
            net_w = int(plan.get("network_allowed_workers", eff_w) or eff_w)
            reqs = int(plan.get("http_requests", 0) or 0)
            saved = int(plan.get("requests_saved", 0) or 0)
            t_label = "1 thread" if eff_w == 1 else f"{eff_w} threads"
            self.lbl_plan.setText(f"Plan: {t_label} (net max {net_w}) | {reqs} reqs ({saved} saved)")
            if eff_w == 1 and plan.get("single_thread_reasons"):
                self.lbl_plan.setToolTip("\n".join(plan["single_thread_reasons"]))
            else:
                self.lbl_plan.setToolTip((plan.get("network_probe") or {}).get("reason", ""))
        else:
            self.lbl_plan.setText("Plan: waiting…" if rec.state in ("created", "running") else "Plan: —")
            self.lbl_plan.setToolTip("")

        self._update_controls_state(rec)

    def _update_controls_state(self, rec: Optional[DownloadSessionRecord]) -> None:
        has_rec = rec is not None
        running = has_rec and rec.state == "running"
        paused = has_rec and rec.state == "paused"
        can_retry = has_rec and rec.state in ("completed_with_errors", "cancelled", "failed") and rec.failed_count > 0
        self.pause_btn.setEnabled(running)
        self.resume_btn.setEnabled(paused)
        self.cancel_btn.setEnabled(running or paused)
        self.retry_btn.setEnabled(can_retry)
        self.open_dest_btn.setEnabled(has_rec and os.path.isdir(rec.destination_dir))
        self.plan_info_btn.setEnabled(has_rec and bool(rec.execution_plan))
        self.view_log_btn.setEnabled(has_rec)
        self.clear_completed_btn.setEnabled(has_rec)

    def _show_plan_info(self) -> None:
        rec = self.download_service.get_session(self._active_session_id)
        if rec is None or not rec.execution_plan:
            return
        dlg = PlanInfoDialog(rec.archive_name, rec.session_id, rec.execution_plan, tokens=self._tokens, parent=self)
        dlg.exec()

    def _pause_clicked(self) -> None:
        if self._active_session_id:
            self.download_service.pause_session(self._active_session_id)

    def _resume_clicked(self) -> None:
        if self._active_session_id:
            self.download_service.resume_session(self._active_session_id)

    def _cancel_clicked(self) -> None:
        if not self._active_session_id:
            return
        ans = QMessageBox.question(
            self,
            "Cancel Extraction",
            "Cancel the active extraction session? Unfinished temporary .part files will follow your cleanup policy.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.download_service.cancel_session(self._active_session_id)

    def _retry_clicked(self) -> None:
        if self._active_session_id:
            self.download_service.retry_failed(self._active_session_id)

    def _open_destination(self) -> None:
        rec = self.download_service.get_session(self._active_session_id)
        if rec and os.path.isdir(rec.destination_dir):
            QDesktopServices.openUrl(QUrl.fromLocalFile(rec.destination_dir))

    def _clear_completed_clicked(self) -> None:
        removed = self._model.clear_completed()
        self.notify.emit(
            f"Cleared {removed} completed/skipped item(s) from the active view (files and history preserved).",
            "info",
        )

    def _apply_filters(self) -> None:
        sel_id = self._current_selected_entry_id()
        self._proxy.set_filters(
            status_filter=self.status_combo.currentText(),
            search_text=self.search_input.text(),
        )
        self._restore_selected_entry_id(sel_id)
