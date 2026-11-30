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
    QLineEdit, QMessageBox, QProgressBar, QPushButton, QTableView, QVBoxLayout, QWidget,
)

from backend.zip_reader import human_size
from models.events import StructuredEvent
from models.session import DownloadSessionRecord
from services.download_service import DownloadService
from services.settings_service import SettingsService
from ui.delegates.progress_delegate import ProgressDelegate
from ui.delegates.status_delegate import StatusDelegate
from ui.models.download_table_model import DownloadFilterProxyModel, DownloadTableModel
from ui.themes import LIGHT_TOKENS, ThemeTokens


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

        hdr_row = QHBoxLayout()
        self.session_combo = QComboBox()
        self.session_combo.setMinimumWidth(260)
        self.session_combo.setMaxVisibleItems(10)
        self.pause_btn = QPushButton("Pause Session")
        self.resume_btn = QPushButton("Resume Session")
        self.cancel_btn = QPushButton("Cancel")
        self.retry_btn = QPushButton("Retry Failed")
        self.open_dest_btn = QPushButton("Open Destination")
        self.view_log_btn = QPushButton("View Session Log")
        self.clear_completed_btn = QPushButton("Clear Completed")

        hdr_row.addWidget(QLabel("Session:"))
        hdr_row.addWidget(self.session_combo, 1)
        hdr_row.addWidget(self.pause_btn)
        hdr_row.addWidget(self.resume_btn)
        hdr_row.addWidget(self.cancel_btn)
        hdr_row.addWidget(self.retry_btn)
        hdr_row.addWidget(self.open_dest_btn)
        hdr_row.addWidget(self.view_log_btn)
        hdr_row.addWidget(self.clear_completed_btn)
        top_layout.addLayout(hdr_row)

        # Summary Grid
        grid = QGridLayout()
        self.lbl_session_id = QLabel("Session: —")
        self.lbl_archive = QLabel("Archive: —")
        self.lbl_state = QLabel("State: Idle")
        self.lbl_counts = QLabel("Selected: 0 | Done: 0 | Failed: 0 | Pending: 0 | Skipped: 0")
        self.lbl_bytes = QLabel("Output: 0.0 B / 0.0 B")
        self.lbl_speed = QLabel("Speed: —")
        self.lbl_elapsed = QLabel("Elapsed: —")
        self.lbl_eta = QLabel("ETA: —")

        grid.addWidget(self.lbl_session_id, 0, 0)
        grid.addWidget(self.lbl_archive, 0, 1)
        grid.addWidget(self.lbl_state, 0, 2)
        grid.addWidget(self.lbl_speed, 0, 3)
        grid.addWidget(self.lbl_counts, 1, 0, 1, 2)
        grid.addWidget(self.lbl_bytes, 1, 2)
        grid.addWidget(self.lbl_elapsed, 1, 3)
        grid.addWidget(self.lbl_eta, 1, 4)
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
        self.search_input.setPlaceholderText("Filter queue by filename or path…")
        self.status_combo = QComboBox()
        self.status_combo.setMaxVisibleItems(10)
        self.status_combo.addItems([
            "All", "Waiting", "Queued", "Downloading", "Paused",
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
        self.table_view.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table_view.verticalHeader().setVisible(False)
        self.table_view.verticalHeader().setDefaultSectionSize(28)
        self.table_view.setItemDelegateForColumn(DownloadTableModel.COL_STATUS, self._status_delegate)
        self.table_view.setItemDelegateForColumn(DownloadTableModel.COL_PROGRESS, self._progress_delegate)

        hdr = self.table_view.horizontalHeader()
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
        self.view_log_btn.clicked.connect(lambda: self.open_diagnostics_requested.emit(self._active_session_id))
        self.clear_completed_btn.clicked.connect(self._clear_completed_clicked)
        self.search_input.textChanged.connect(self._apply_filters)
        self.status_combo.currentTextChanged.connect(self._apply_filters)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._progress_delegate.set_tokens(tokens)
        self._status_delegate.set_tokens(tokens)
        self.table_view.viewport().update()

    def set_active_session(self, session_id: str) -> None:
        self._active_session_id = session_id
        self._session_start_mono.setdefault(session_id, time.monotonic())
        self.refresh_session_list()
        rec = self.download_service.get_session(session_id)
        if rec is not None:
            self._model.set_records(list(rec.files.values()))
            self._refresh_summary(rec)

    def refresh_session_list(self) -> None:
        sessions = self.download_service.list_sessions()
        self.session_combo.blockSignals(True)
        self.session_combo.clear()
        for rec in sessions:
            self.session_combo.addItem(f"{rec.archive_name} ({rec.session_id}) — {rec.state}", rec.session_id)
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
        if session_events:
            self._model.apply_events(session_events)

        needs_list_refresh = any(
            e.event in ("session_created", "session_started", "session_paused", "session_resumed", "session_cancelled", "session_completed")
            for e in events
        )
        if needs_list_refresh:
            self.refresh_session_list()
            if self._active_session_id:
                rec = self.download_service.get_session(self._active_session_id)
                if rec is not None:
                    self._model.sync_session_state(rec.files)
                    if any(e.event == "session_completed" and e.session_id == rec.session_id for e in events):
                        if rec.state == "completed":
                            self.notify.emit(f"Extraction finished: {rec.archive_name}", "success")
                            if self.settings_service.get_settings().open_output_on_complete and os.path.isdir(rec.destination_dir):
                                QDesktopServices.openUrl(QUrl.fromLocalFile(rec.destination_dir))
                        elif rec.state == "completed_with_errors":
                            self.notify.emit(f"Extraction finished with {rec.failed_count} error(s).", "warning")

        self.refresh_active_summary()

    def refresh_active_summary(self) -> None:
        if not self._active_session_id:
            return
        rec = self.download_service.get_session(self._active_session_id)
        if rec is not None:
            self._refresh_summary(rec)

    def _refresh_summary(self, rec: DownloadSessionRecord) -> None:
        self.lbl_session_id.setText(f"Session: <b>{rec.session_id}</b>")
        self.lbl_archive.setText(f"Archive: {rec.archive_name}")
        self.lbl_state.setText(f"State: <b>{rec.state}</b>")

        pending = sum(
            1 for f in rec.files.values()
            if f.status in ("waiting", "queued", "downloading", "paused", "retrying")
        )
        self.lbl_counts.setText(
            f"Selected: {rec.total_selected} | Completed: {rec.completed_count} | "
            f"Failed: {rec.failed_count} | Pending: {pending} | Skipped: {rec.skipped_count}"
        )

        # Include in-flight bytes from model for smoother overall bar
        in_flight = sum(
            f.bytes_written for f in rec.files.values()
            if f.status in ("downloading", "completed")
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
        self.view_log_btn.setEnabled(has_rec)
        self.clear_completed_btn.setEnabled(has_rec)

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
        self._proxy.set_filters(
            status_filter=self.status_combo.currentText(),
            search_text=self.search_input.text(),
        )
