"""History & Recovery page: grouped sessions by archive/link, output validation, and link-update attach."""
from __future__ import annotations

import os
from typing import Optional

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QMessageBox,
    QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from backend.zip_reader import human_size
from models.session import DownloadSessionRecord
from services.history_service import HistoryService
from ui.delegates.status_delegate import StatusDelegate
from ui.themes import LIGHT_TOKENS, ThemeTokens
from ui.themes.icons import get_themed_icon


class HistoryPage(QWidget):
    reopen_url_requested = Signal(str)
    attach_resume_requested = Signal(str, object)  # (url, DownloadSessionRecord)
    notify = Signal(str, str)

    def __init__(self, history_service: HistoryService, parent=None) -> None:
        super().__init__(parent)
        self.history_service = history_service
        self._records_by_id: dict[str, DownloadSessionRecord] = {}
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
        bar_layout.setSpacing(6)
        self.refresh_btn = QPushButton("Refresh")
        self.validate_btn = QPushButton("Validate Files")
        self.attach_btn = QPushButton("Attach Link && Resume")
        self.attach_btn.setObjectName("PrimaryButton")
        self.recover_btn = QPushButton("Re-open")
        self.open_dest_btn = QPushButton("Open Folder")
        self.delete_btn = QPushButton("Delete Record")

        bar_layout.addWidget(self.refresh_btn)
        bar_layout.addWidget(self.validate_btn)
        bar_layout.addWidget(self.attach_btn)
        bar_layout.addWidget(self.recover_btn)
        bar_layout.addWidget(self.open_dest_btn)
        bar_layout.addStretch()
        bar_layout.addWidget(self.delete_btn)
        root.addWidget(bar)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(8)
        self.tree.setHeaderLabels([
            "Archive / Session Group", "Session ID", "State", "Progress", "Output Size",
            "Destination", "Updated", "Source (Redacted)",
        ])
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionBehavior(QTreeWidget.SelectionBehavior.SelectRows)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.SingleSelection)
        self.tree.setItemDelegateForColumn(2, self._status_delegate)
        hdr = self.tree.header()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.tree.setColumnWidth(0, 220)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.tree, 1)

        self.detail_lbl = QLabel("Sessions for the same link or archive are grouped together. Select a session to validate, attach an updated link, or recover.")
        self.detail_lbl.setObjectName("MutedLabel")
        self.detail_lbl.setWordWrap(True)
        root.addWidget(self.detail_lbl)

        self.refresh_btn.clicked.connect(self.refresh)
        self.validate_btn.clicked.connect(self._validate_selected)
        self.attach_btn.clicked.connect(self._attach_updated_link)
        self.recover_btn.clicked.connect(self._recover_selected)
        self.open_dest_btn.clicked.connect(self._open_dest)
        self.delete_btn.clicked.connect(self._delete_selected)
        self.tree.currentItemChanged.connect(self._on_item_changed)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._status_delegate.set_tokens(tokens)
        c = tokens.text_primary
        self.refresh_btn.setIcon(get_themed_icon("refresh", c, 15))
        self.validate_btn.setIcon(get_themed_icon("shield-check", c, 15))
        self.attach_btn.setIcon(get_themed_icon("link", tokens.accent_text, 15))
        self.recover_btn.setIcon(get_themed_icon("archive", c, 15))
        self.open_dest_btn.setIcon(get_themed_icon("folder-open", c, 15))
        self.delete_btn.setIcon(get_themed_icon("trash", c, 15))
        self.tree.viewport().update()

    def refresh(self) -> None:
        self.tree.clear()
        self._records_by_id.clear()
        grouped = self.history_service.grouped_sessions()

        for _gkey, sessions in grouped:
            latest = sessions[0]
            if len(sessions) == 1:
                item = self._make_session_item(latest, display_name=latest.archive_name)
                self.tree.addTopLevelItem(item)
            else:
                total_done = sum(s.completed_count for s in sessions)
                total_sel = sum(s.total_selected for s in sessions)
                group_item = QTreeWidgetItem([
                    f"{latest.archive_name} ({len(sessions)} sessions)",
                    f"Latest: {latest.session_id}",
                    latest.state.replace("_", " ").title(),
                    f"{latest.completed_count}/{latest.total_selected} (total {total_done}/{total_sel})",
                    f"{human_size(latest.completed_output_bytes)} / {human_size(latest.expected_output_bytes)}",
                    latest.destination_dir,
                    latest.updated_at.replace("T", " "),
                    latest.url_redacted,
                ])
                group_item.setData(0, Qt.ItemDataRole.UserRole, latest.session_id)
                for col in range(8):
                    group_item.setToolTip(col, group_item.text(col))
                for s in sessions:
                    child = self._make_session_item(s, display_name=f"Run {s.created_at.replace('T', ' ')}")
                    group_item.addChild(child)
                self.tree.addTopLevelItem(group_item)
                group_item.setExpanded(True)

    def _make_session_item(self, rec: DownloadSessionRecord, *, display_name: str) -> QTreeWidgetItem:
        self._records_by_id[rec.session_id] = rec
        vals = [
            display_name,
            rec.session_id,
            rec.state.replace("_", " ").title(),
            f"{rec.completed_count}/{rec.total_selected} ({rec.failed_count} failed)",
            f"{human_size(rec.completed_output_bytes)} / {human_size(rec.expected_output_bytes)}",
            rec.destination_dir,
            rec.updated_at.replace("T", " "),
            rec.url_redacted,
        ]
        item = QTreeWidgetItem(vals)
        item.setData(0, Qt.ItemDataRole.UserRole, rec.session_id)
        for c, val in enumerate(vals):
            item.setToolTip(c, val)
        return item

    def select_session(self, session_id: str) -> None:
        self.refresh()
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            if top.data(0, Qt.ItemDataRole.UserRole) == session_id and top.childCount() == 0:
                self.tree.setCurrentItem(top)
                return
            for j in range(top.childCount()):
                ch = top.child(j)
                if ch.data(0, Qt.ItemDataRole.UserRole) == session_id:
                    self.tree.setCurrentItem(ch)
                    return

    def _selected_record(self) -> Optional[DownloadSessionRecord]:
        item = self.tree.currentItem()
        if item is None:
            return None
        sid = item.data(0, Qt.ItemDataRole.UserRole)
        return self._records_by_id.get(sid)

    def _on_item_changed(self, current: Optional[QTreeWidgetItem], _prev) -> None:
        if current is None:
            return
        sid = current.data(0, Qt.ItemDataRole.UserRole)
        rec = self._records_by_id.get(sid)
        if rec:
            note = "Interrupted on previous shutdown." if rec.interrupted_on_exit else ""
            err = f"Last error: {rec.error_summary}" if rec.error_summary else ""
            self.detail_lbl.setText(" | ".join(p for p in [f"Session {rec.session_id}", f"Folder: {rec.destination_dir}", note, err] if p))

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

    def _prompt_for_url(self, rec: DownloadSessionRecord, title: str) -> str:
        default_url = rec.recoverable_url or ""
        entered, ok = QInputDialog.getText(
            self,
            title,
            f"Archive: {rec.archive_name}\nDestination folder: {rec.destination_dir}\n\n"
            "Enter the active or refreshed archive URL to attach and continue:",
            text=default_url,
        )
        return entered.strip() if ok and entered.strip() else ""

    def _attach_updated_link(self) -> None:
        rec = self._selected_record()
        if not rec:
            return
        url = self._prompt_for_url(rec, "Attach Updated Link & Resume")
        if not url:
            return
        self.attach_resume_requested.emit(url, rec)

    def _recover_selected(self) -> None:
        rec = self._selected_record()
        if not rec:
            return
        url = rec.recoverable_url
        if not url:
            url = self._prompt_for_url(rec, "Re-enter Source URL")
            if not url:
                return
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
