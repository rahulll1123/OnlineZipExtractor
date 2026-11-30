"""Destination file conflict resolution dialog."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
)


class ConflictDialog(QDialog):
    def __init__(self, archive_path: str, dest_path: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Destination File Conflict")
        self.setModal(True)
        self.setMinimumWidth(460)
        self.chosen_action = "skip"
        self.apply_to_all = False

        layout = QVBoxLayout(self)
        title = QLabel("A file already exists at the destination path.")
        title.setObjectName("SectionTitle")
        layout.addWidget(title)

        info = QLabel(f"<b>Archive entry:</b> {archive_path}<br><b>Destination:</b> {dest_path}")
        info.setWordWrap(True)
        layout.addWidget(info)

        self._apply_all_cb = QCheckBox("Apply this choice to all remaining conflicts in this session")
        layout.addWidget(self._apply_all_cb)

        btns = QHBoxLayout()
        btn_overwrite = QPushButton("Overwrite")
        btn_rename = QPushButton("Rename New File")
        btn_rename.setObjectName("PrimaryButton")
        btn_skip = QPushButton("Skip")
        btn_cancel = QPushButton("Cancel Session")

        btn_overwrite.clicked.connect(lambda: self._accept_action("overwrite"))
        btn_rename.clicked.connect(lambda: self._accept_action("rename"))
        btn_skip.clicked.connect(lambda: self._accept_action("skip"))
        btn_cancel.clicked.connect(lambda: self._accept_action("cancel"))

        btns.addWidget(btn_skip)
        btns.addWidget(btn_rename)
        btns.addWidget(btn_overwrite)
        btns.addStretch()
        btns.addWidget(btn_cancel)
        layout.addLayout(btns)

    def _accept_action(self, action: str) -> None:
        self.chosen_action = action
        self.apply_to_all = self._apply_all_cb.isChecked()
        self.accept()
