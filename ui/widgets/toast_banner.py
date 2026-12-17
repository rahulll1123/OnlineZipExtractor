"""Non-blocking floating toast notification banner on a higher Z-axis (zero layout shift)."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QPushButton


class ToastBanner(QFrame):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("ToastBanner")
        self.setVisible(False)
        self.setMaximumWidth(500)
        self.setMinimumWidth(280)

        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(18)
        shadow.setOffset(0, 3)
        shadow.setColor(QColor(0, 0, 0, 80))
        self.setGraphicsEffect(shadow)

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

        if parent is not None:
            parent.installEventFilter(self)

    def _reposition(self) -> None:
        p = self.parentWidget()
        if p is None:
            return
        self.adjustSize()
        w = min(max(300, self.sizeHint().width()), max(300, p.width() - 32))
        h = self.sizeHint().height()
        x = max(12, p.width() - w - 16)
        y = 12
        self.setGeometry(x, y, w, h)
        self.raise_()

    def show_message(self, text: str, level: str = "info", duration_ms: int = 5000) -> None:
        icons = {"info": "ℹ", "success": "✓", "warning": "⚠", "error": "✕"}
        self._icon.setText(icons.get(level, "ℹ"))
        self._message.setText(text)
        self.setVisible(True)
        self._reposition()
        if duration_ms > 0:
            self._timer.start(duration_ms)
        else:
            self._timer.stop()

    def eventFilter(self, obj, event) -> bool:
        if obj is self.parent() and event.type() == QEvent.Type.Resize and self.isVisible():
            self._reposition()
        return super().eventFilter(obj, event)
