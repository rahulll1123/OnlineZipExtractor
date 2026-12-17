"""Custom QStyledItemDelegate rendering accessible status badges (icon + text)."""
from __future__ import annotations

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QStyleOptionViewItem, QStyledItemDelegate

from ui.themes import LIGHT_TOKENS, ThemeTokens

_STATUS_ICONS = {
    "waiting": "○",
    "queued": "◔",
    "downloading": "↓",
    "paused": "⏸",
    "retrying": "↻",
    "completed": "✓",
    "failed": "✕",
    "cancelled": "■",
    "skipped": "↷",
    "conflict": "!",
    "ready": "•",
    "encrypted": "🔒",
}


class StatusDelegate(QStyledItemDelegate):
    def __init__(self, parent=None, tokens: ThemeTokens = LIGHT_TOKENS) -> None:
        super().__init__(parent)
        self._tokens = tokens

    def set_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        raw_text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        key = raw_text.strip().lower()
        painter.save()
        if option.state & option.state.State_Selected:
            painter.fillRect(option.rect, QColor(self._tokens.surface_selected))

        symbol = _STATUS_ICONS.get(key, "•")
        if key in ("ready", "waiting"):
            painter.setPen(QColor(self._tokens.text_secondary))
            painter.drawText(option.rect, Qt.AlignmentFlag.AlignCenter, f"{symbol} {raw_text}")
            painter.restore()
            return

        accent = QColor(self._tokens.text_secondary)
        if key in ("completed", "done"):
            accent = QColor(self._tokens.success)
        elif key in ("failed", "error", "conflict", "encrypted"):
            accent = QColor(self._tokens.error)
        elif key in ("paused", "retrying", "cancelled"):
            accent = QColor(self._tokens.warning)
        elif key in ("downloading", "queued"):
            accent = QColor(self._tokens.accent)

        badge_rect = QRect(
            option.rect.left() + 6,
            option.rect.top() + 4,
            max(10, option.rect.width() - 12),
            max(14, option.rect.height() - 8),
        )
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        fill = QColor(accent)
        fill.setAlpha(28)
        painter.setBrush(fill)
        painter.setPen(QPen(accent, 1))
        painter.drawRoundedRect(badge_rect, 4, 4)

        painter.setPen(QColor(self._tokens.text_primary))
        painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, f"{symbol} {raw_text}")
        painter.restore()
