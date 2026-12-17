"""Custom QStyledItemDelegate drawing compact progress bars without per-row widgets."""
from __future__ import annotations

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QStyleOptionViewItem, QStyledItemDelegate

from ui.themes import LIGHT_TOKENS, ThemeTokens


class ProgressDelegate(QStyledItemDelegate):
    def __init__(self, parent=None, tokens: ThemeTokens = LIGHT_TOKENS) -> None:
        super().__init__(parent)
        self._tokens = tokens

    def set_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        pct_val = index.data(Qt.ItemDataRole.UserRole)
        text = index.data(Qt.ItemDataRole.DisplayRole) or ""
        status_key = (index.data(Qt.ItemDataRole.UserRole + 1) or "").lower()

        if pct_val is None:
            super().paint(painter, option, index)
            return

        painter.save()
        if option.state & option.state.State_Selected:
            painter.fillRect(option.rect, QColor(self._tokens.surface_selected))

        margin_x = 6
        margin_y = 5
        bar_rect = QRect(
            option.rect.left() + margin_x,
            option.rect.top() + margin_y,
            max(10, option.rect.width() - margin_x * 2),
            max(12, option.rect.height() - margin_y * 2),
        )

        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(QColor(self._tokens.border), 1))
        painter.setBrush(QColor(self._tokens.progress_track))
        painter.drawRoundedRect(bar_rect, 3, 3)

        pct = max(0.0, min(100.0, float(pct_val)))
        if pct > 0.0:
            fill_w = max(2, int((bar_rect.width() - 2) * (pct / 100.0)))
            fill_rect = QRect(bar_rect.left() + 1, bar_rect.top() + 1, fill_w, max(2, bar_rect.height() - 2))
            if status_key == "completed":
                fill_color = QColor(self._tokens.success)
            elif status_key in ("failed", "conflict"):
                fill_color = QColor(self._tokens.error)
            elif status_key in ("paused", "retrying"):
                fill_color = QColor(self._tokens.warning)
            else:
                fill_color = QColor(self._tokens.progress_fill)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill_color)
            painter.drawRoundedRect(fill_rect, 2, 2)

        painter.setPen(QColor(self._tokens.text_primary))
        if 0.0 < pct < 100.0 and status_key in ("downloading", "retrying"):
            label = f"{pct:.1f}%"
        else:
            label = text or f"{pct:.0f}%"
        painter.drawText(bar_rect, Qt.AlignmentFlag.AlignCenter, label)
        painter.restore()
