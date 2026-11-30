"""Dialog for selecting archive entries by uncompressed size range."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QPushButton, QSpinBox, QVBoxLayout,
)


class SizeRangeDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Select by Uncompressed Size Range")
        self.setMinimumWidth(360)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.unit_combo = QComboBox()
        self.unit_combo.addItems(["Bytes", "KB", "MB", "GB"])
        self.unit_combo.setCurrentText("KB")

        self.min_spin = QSpinBox()
        self.min_spin.setRange(0, 10_000_000)
        self.min_spin.setValue(0)

        self.max_spin = QSpinBox()
        self.max_spin.setRange(0, 10_000_000)
        self.max_spin.setValue(10240)

        form.addRow("Unit:", self.unit_combo)
        form.addRow("Minimum size:", self.min_spin)
        form.addRow("Maximum size (0 = no max):", self.max_spin)
        layout.addLayout(form)

        note = QLabel("Only file entries within the specified inclusive uncompressed size range will be selected.")
        note.setObjectName("MutedLabel")
        note.setWordWrap(True)
        layout.addWidget(note)

        btns = QHBoxLayout()
        btns.addStretch()
        cancel_btn = QPushButton("Cancel")
        ok_btn = QPushButton("Select Matching")
        ok_btn.setObjectName("PrimaryButton")
        cancel_btn.clicked.connect(self.reject)
        ok_btn.clicked.connect(self.accept)
        btns.addWidget(cancel_btn)
        btns.addWidget(ok_btn)
        layout.addLayout(btns)

    def bounds_bytes(self) -> tuple[int, int | None]:
        mult = {"Bytes": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3}[self.unit_combo.currentText()]
        lo = self.min_spin.value() * mult
        hi = None if self.max_spin.value() == 0 else self.max_spin.value() * mult
        return lo, hi
