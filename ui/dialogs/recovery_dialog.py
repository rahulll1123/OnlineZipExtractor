"""Startup interrupted-session recovery prompt dialog."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout,
)

from models.session import DownloadSessionRecord


class RecoveryDialog(QDialog):
    def __init__(self, interrupted_sessions: list[DownloadSessionRecord], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Interrupted Sessions Detected")
        self.setMinimumWidth(520)
        self.selected_session_id = interrupted_sessions[0].session_id if interrupted_sessions else ""
        self.action = "ignore"  # "history" | "ignore"

        layout = QVBoxLayout(self)
        title = QLabel("Previous extraction session(s) did not finish before exit.")
        title.setObjectName("SectionTitle")
        layout.addWidget(title)

        desc = QLabel(
            "Because unfinished members use temporary .part files, interrupted files may need to restart. "
            "Completed files will be revalidated before reuse."
        )
        desc.setWordWrap(True)
        desc.setObjectName("MutedLabel")
        layout.addWidget(desc)

        self.list_widget = QListWidget()
        for rec in interrupted_sessions:
            item = QListWidgetItem(
                f"{rec.archive_name} — {rec.completed_count}/{rec.total_selected} completed → {rec.destination_dir}"
            )
            item.setData(256, rec.session_id)
            self.list_widget.addItem(item)
        if interrupted_sessions:
            self.list_widget.setCurrentRow(0)
        self.list_widget.currentItemChanged.connect(self._on_item_changed)
        layout.addWidget(self.list_widget)

        btns = QHBoxLayout()
        btns.addStretch()
        later_btn = QPushButton("Review Later")
        open_btn = QPushButton("Open in History")
        open_btn.setObjectName("PrimaryButton")
        later_btn.clicked.connect(self.reject)
        open_btn.clicked.connect(self._open_history)
        btns.addWidget(later_btn)
        btns.addWidget(open_btn)
        layout.addLayout(btns)

    def _on_item_changed(self, current: QListWidgetItem, _prev) -> None:
        if current is not None:
            self.selected_session_id = current.data(256) or ""

    def _open_history(self) -> None:
        self.action = "history"
        self.accept()
