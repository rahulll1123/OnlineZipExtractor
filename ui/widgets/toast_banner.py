"""Non-blocking toast notification banner."""
from __future__ import annotations

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton


class ToastBanner(QFrame):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("ToastBanner")
        self.setVisible(False)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        self._icon = QLabel("ℹ")
        self._message = QLabel("")
        self._message.setWordWrap(True)
        self._close_btn = QPushButton("Dismiss")
        self._close_btn.clicked.connect(self.hide)
        layout.addWidget(self._icon)
        layout.addWidget(self._message, 1)
        layout.addWidget(self._close_btn)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def show_message(self, text: str, level: str = "info", duration_ms: int = 5000) -> None:
        icons = {"info": "ℹ", "success": "✓", "warning": "⚠", "error": "✕"}
        self._icon.setText(icons.get(level, "ℹ"))
        self._message.setText(text)
        self.setVisible(True)
        if duration_ms > 0:
            self._timer.start(duration_ms)
        else:
            self._timer.stop()
