"""History & Recovery page: persisted sessions, output validation, and safe record deletion."""
from __future__ import annotations

import os
from typing import Optional

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QMessageBox,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from backend.zip_reader import human_size
from models.session import DownloadSessionRecord
from services.history_service import HistoryService
from ui.delegates.status_delegate import StatusDelegate
from ui.themes import LIGHT_TOKENS, ThemeTokens


class HistoryPage(QWidget):
    reopen_url_requested = Signal(str)
    notify = Signal(str, str)

    def __init__(self, history_service: HistoryService, parent=None) -> None:
        super().__init__(parent)
        self.history_service = history_service
        self._records: list[DownloadSessionRecord] = []
        self._tokens: ThemeTokens = LIGHT_TOKENS
        self._status_delegate = StatusDelegate(self, self._tokens)
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        bar = QFrame()
        bar.setObjectName("Card")
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(10, 8, 10, 8)
        self.refresh_btn = QPushButton("Refresh")
        self.validate_btn = QPushButton("Validate Output Files")
        self.recover_btn = QPushButton("Recover / Re-open in Explorer")
        self.open_dest_btn = QPushButton("Open Destination")
        self.delete_btn = QPushButton("Delete History Record")

        bar_layout.addWidget(self.refresh_btn)
        bar_layout.addWidget(self.validate_btn)
        bar_layout.addWidget(self.recover_btn)
        bar_layout.addWidget(self.open_dest_btn)
        bar_layout.addStretch()
        bar_layout.addWidget(self.delete_btn)
        root.addWidget(bar)

        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels([
            "Archive", "Session ID", "State", "Progress", "Output Size",
            "Destination", "Updated", "Source (Redacted)",
        ])
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setItemDelegateForColumn(2, self._status_delegate)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(7, QHeaderView.ResizeMode.Interactive)
        root.addWidget(self.table, 1)

        self.detail_lbl = QLabel("Select a session to inspect, validate outputs, or recover.")
        self.detail_lbl.setObjectName("MutedLabel")
        self.detail_lbl.setWordWrap(True)
        root.addWidget(self.detail_lbl)

        self.refresh_btn.clicked.connect(self.refresh)
        self.validate_btn.clicked.connect(self._validate_selected)
        self.recover_btn.clicked.connect(self._recover_selected)
        self.open_dest_btn.clicked.connect(self._open_dest)
        self.delete_btn.clicked.connect(self._delete_selected)
        self.table.currentCellChanged.connect(self._on_row_changed)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._status_delegate.set_tokens(tokens)
        self.table.viewport().update()

    def refresh(self) -> None:
        self._records = self.history_service.list_sessions()
        self.table.setRowCount(len(self._records))
        for r, rec in enumerate(self._records):
            vals = [
                rec.archive_name,
                rec.session_id,
                rec.state.replace("_", " ").title(),
                f"{rec.completed_count}/{rec.total_selected} ({rec.failed_count} failed)",
                f"{human_size(rec.completed_output_bytes)} / {human_size(rec.expected_output_bytes)}",
                rec.destination_dir,
                rec.updated_at.replace("T", " "),
                rec.url_redacted,
            ]
            for c, val in enumerate(vals):
                item = QTableWidgetItem(val)
                item.setToolTip(val)
                self.table.setItem(r, c, item)

    def select_session(self, session_id: str) -> None:
        self.refresh()
        for r, rec in enumerate(self._records):
            if rec.session_id == session_id:
                self.table.selectRow(r)
                break

    def _selected_record(self) -> Optional[DownloadSessionRecord]:
        row = self.table.currentRow()
        if 0 <= row < len(self._records):
            return self._records[row]
        return None

    def _on_row_changed(self, row: int, *_args) -> None:
        if 0 <= row < len(self._records):
            rec = self._records[row]
            note = "Interrupted on previous shutdown." if rec.interrupted_on_exit else ""
            err = f"Last error: {rec.error_summary}" if rec.error_summary else ""
            self.detail_lbl.setText(" | ".join(p for p in [f"Session {rec.session_id}", note, err] if p))

    def _validate_selected(self) -> None:
        rec = self._selected_record()
        if not rec:
            return
        res = self.history_service.validate_session_outputs(rec.session_id)
        if res is None:
            return
        self.refresh()
        msg = (
            f"Verified on disk: {res.verified_complete}\n"
            f"Missing or size mismatch: {res.missing_or_mismatch}\n"
            f"Unfinished / pending: {res.unfinished}"
        )
        if res.missing_paths:
            msg += "\n\nAffected files:\n" + "\n".join(res.missing_paths[:10])
        QMessageBox.information(self, "Output Validation Results", msg)

    def _recover_selected(self) -> None:
        rec = self._selected_record()
        if not rec:
            return
        url = rec.recoverable_url
        if not url:
            entered, ok = QInputDialog.getText(
                self,
                "Re-enter Source URL",
                f"This session's URL ({rec.url_redacted}) contained credentials or signed parameters that were not saved.\n"
                "Paste a fresh archive URL to revalidate identity and continue:",
            )
            if not ok or not entered.strip():
                return
            url = entered.strip()
        self.reopen_url_requested.emit(url)

    def _open_dest(self) -> None:
        rec = self._selected_record()
        if rec and os.path.isdir(rec.destination_dir):
            QDesktopServices.openUrl(QUrl.fromLocalFile(rec.destination_dir))
        elif rec:
            self.notify.emit("Destination folder does not exist on disk.", "warning")

    def _delete_selected(self) -> None:
        rec = self._selected_record()
        if not rec:
            return
        ans = QMessageBox.question(
            self,
            "Delete History Record",
            f"Remove session '{rec.archive_name}' ({rec.session_id}) from history?\n\n"
            "Extracted files in the destination folder will NOT be deleted.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.history_service.delete_history(rec.session_id)
            self.refresh()
            self.notify.emit("History record deleted (extracted files untouched).", "info")
