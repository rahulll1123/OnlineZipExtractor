"""Centered circular loading overlay with optional background blur (zero layout shift)."""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame, QGraphicsBlurEffect, QGraphicsDropShadowEffect, QLabel,
    QVBoxLayout, QWidget,
)

from ui.themes import LIGHT_TOKENS, ThemeTokens


class CircularSpinner(QWidget):
    """Smooth painted circular indeterminate spinner."""

    def __init__(self, size: int = 44, parent=None) -> None:
        super().__init__(parent)
        self._angle = 0
        self._tokens: ThemeTokens = LIGHT_TOKENS
        self.setFixedSize(size, size)
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    def set_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def start(self) -> None:
        if not self._timer.isActive():
            self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def _tick(self) -> None:
        self._angle = (self._angle - 8) % 360
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        margin = 5
        rect = QRectF(margin, margin, self.width() - margin * 2, self.height() - margin * 2)

        track_pen = QPen(QColor(self._tokens.progress_track), 4.0)
        track_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(track_pen)
        painter.drawEllipse(rect)

        arc_pen = QPen(QColor(self._tokens.accent), 4.0)
        arc_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(arc_pen)
        painter.drawArc(rect, self._angle * 16, 100 * 16)


class LoadingOverlay(QWidget):
    """Higher-Z translucent overlay with blurred backdrop and centered circular spinner."""

    def __init__(self, parent: QWidget, blur_target: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._blur_target = blur_target
        self._tokens: ThemeTokens = LIGHT_TOKENS
        self.setVisible(False)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        parent.installEventFilter(self)

        outer = QVBoxLayout(self)
        outer.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._card = QFrame(self)
        self._card.setObjectName("Card")
        self._card.setMinimumWidth(260)
        self._card.setMaximumWidth(440)
        shadow = QGraphicsDropShadowEffect(self._card)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, 90))
        self._card.setGraphicsEffect(shadow)

        card_layout = QVBoxLayout(self._card)
        card_layout.setContentsMargins(24, 20, 24, 20)
        card_layout.setSpacing(12)
        card_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._spinner = CircularSpinner(46, self._card)
        self._label = QLabel("Loading…")
        self._label.setWordWrap(True)
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        card_layout.addWidget(self._spinner, 0, Qt.AlignmentFlag.AlignCenter)
        card_layout.addWidget(self._label)
        outer.addWidget(self._card, 0, Qt.AlignmentFlag.AlignCenter)

    def set_blur_target(self, target: Optional[QWidget]) -> None:
        self._blur_target = target

    def set_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._spinner.set_tokens(tokens)
        self.update()

    def show_loading(self, message: str = "Processing…") -> None:
        self._label.setText(message)
        if self.parentWidget() is not None:
            self.setGeometry(self.parentWidget().rect())
        if self._blur_target is not None:
            try:
                blur = QGraphicsBlurEffect(self._blur_target)
                blur.setBlurRadius(4.5)
                self._blur_target.setGraphicsEffect(blur)
            except Exception:
                pass
        self._spinner.start()
        self.setVisible(True)
        self.raise_()

    def update_message(self, message: str) -> None:
        self._label.setText(message)

    def hide_loading(self) -> None:
        self._spinner.stop()
        self.setVisible(False)
        if self._blur_target is not None:
            try:
                self._blur_target.setGraphicsEffect(None)
            except Exception:
                pass

    def eventFilter(self, obj, event) -> bool:
        if obj is self.parent() and event.type() == QEvent.Type.Resize:
            self.setGeometry(self.parentWidget().rect())
            if self.isVisible():
                self.raise_()
        return super().eventFilter(obj, event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        scrim = QColor(15, 20, 27, 135) if self._tokens.is_dark else QColor(244, 246, 249, 160)
        painter.fillRect(self.rect(), scrim)
