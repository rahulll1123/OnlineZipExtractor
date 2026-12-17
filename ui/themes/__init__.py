"""Semantic design tokens and QSS stylesheet generator for System, Light, and Dark themes."""
from __future__ import annotations

from dataclasses import dataclass
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication
from persistence.paths import resolve_resource_path


@dataclass(frozen=True)
class ThemeTokens:
    name: str
    is_dark: bool
    window_background: str
    panel_background: str
    surface_background: str
    surface_alt: str
    surface_hover: str
    surface_selected: str
    text_primary: str
    text_secondary: str
    border: str
    accent: str
    accent_hover: str
    accent_text: str
    success: str
    warning: str
    error: str
    progress_track: str
    progress_fill: str


LIGHT_TOKENS = ThemeTokens(
    name="light",
    is_dark=False,
    window_background="#F4F6F9",
    panel_background="#FFFFFF",
    surface_background="#FFFFFF",
    surface_alt="#F8FAFC",
    surface_hover="#EEF2F7",
    surface_selected="#DBEAFE",
    text_primary="#0F172A",
    text_secondary="#475569",
    border="#CBD5E1",
    accent="#2563EB",
    accent_hover="#1D4ED8",
    accent_text="#FFFFFF",
    success="#15803D",
    warning="#B45309",
    error="#B91C1C",
    progress_track="#E2E8F0",
    progress_fill="#2563EB",
)

DARK_TOKENS = ThemeTokens(
    name="dark",
    is_dark=True,
    window_background="#0F141B",
    panel_background="#161D27",
    surface_background="#1B2430",
    surface_alt="#141B24",
    surface_hover="#243040",
    surface_selected="#1E3A5F",
    text_primary="#F1F5F9",
    text_secondary="#94A3B8",
    border="#2D3A4B",
    accent="#3B82F6",
    accent_hover="#60A5FA",
    accent_text="#FFFFFF",
    success="#22C55E",
    warning="#F59E0B",
    error="#EF4444",
    progress_track="#283548",
    progress_fill="#3B82F6",
)


def detect_system_dark() -> bool:
    app = QApplication.instance()
    if app is not None:
        hints = app.styleHints()
        if hasattr(hints, "colorScheme"):
            scheme = hints.colorScheme()
            if scheme == Qt.ColorScheme.Dark:
                return True
            if scheme == Qt.ColorScheme.Light:
                return False
        pal = app.palette()
        return pal.color(QPalette.ColorRole.Window).lightness() < 128
    return False


def build_stylesheet(t: ThemeTokens, font_size_pt: int = 10) -> str:
    check_svg = resolve_resource_path("icons", "check.svg").replace("\\", "/")
    chevron_svg = resolve_resource_path(
        "icons", "chevron-down-dark.svg" if t.is_dark else "chevron-down-light.svg"
    ).replace("\\", "/")
    return f"""
    QMainWindow, QDialog {{
        background-color: {t.window_background};
        color: {t.text_primary};
    }}
    QWidget {{
        color: {t.text_primary};
        font-family: "Segoe UI", "Inter", system-ui, sans-serif;
        font-size: {font_size_pt}pt;
    }}
    QCheckBox {{
        spacing: 7px;
    }}
    QCheckBox::indicator {{
        width: 15px;
        height: 15px;
        border: 1.5px solid {t.border};
        border-radius: 3px;
        background-color: {t.surface_background};
    }}
    QCheckBox::indicator:hover {{
        border-color: {t.accent};
    }}
    QCheckBox::indicator:checked {{
        background-color: {t.accent};
        border-color: {t.accent};
        image: url("{check_svg}");
    }}
    QComboBox {{
        combobox-popup: 0;
    }}
    QComboBox QAbstractItemView {{
        background-color: {t.panel_background};
        color: {t.text_primary};
        border: 1px solid {t.border};
        selection-background-color: {t.surface_selected};
        selection-color: {t.text_primary};
        outline: 0;
    }}
    QFrame#Sidebar {{
        background-color: {t.panel_background};
        border-right: 1px solid {t.border};
    }}
    QFrame#TopBar {{
        background-color: {t.panel_background};
        border-bottom: 1px solid {t.border};
    }}
    QFrame#Card, QGroupBox {{
        background-color: {t.panel_background};
        border: 1px solid {t.border};
        border-radius: 6px;
    }}
    QGroupBox {{
        margin-top: 10px;
        padding-top: 12px;
        font-weight: 600;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        left: 10px;
        padding: 0 4px;
        color: {t.text_secondary};
    }}
    QLabel#MutedLabel {{
        color: {t.text_secondary};
    }}
    QLabel#PageTitle {{
        font-size: 13pt;
        font-weight: 700;
    }}
    QLabel#SectionTitle {{
        font-size: 10.5pt;
        font-weight: 600;
    }}
    QPushButton, QToolButton {{
        background-color: {t.surface_background};
        border: 1px solid {t.border};
        border-radius: 5px;
        padding: 5px 12px;
        min-height: 22px;
    }}
    QToolButton[popupMode="1"] {{
        padding-right: 22px;
    }}
    QToolButton::menu-indicator {{
        image: url("{chevron_svg}");
        subcontrol-position: right center;
        right: 6px;
        width: 12px;
        height: 12px;
    }}
    QPushButton:hover, QToolButton:hover {{
        background-color: {t.surface_hover};
    }}
    QPushButton:disabled, QToolButton:disabled {{
        color: {t.text_secondary};
        opacity: 0.6;
    }}
    QPushButton#PrimaryButton {{
        background-color: {t.accent};
        color: {t.accent_text};
        border: 1px solid {t.accent};
        font-weight: 600;
    }}
    QPushButton#PrimaryButton:hover {{
        background-color: {t.accent_hover};
        border-color: {t.accent_hover};
    }}
    QPushButton#NavButton {{
        text-align: left;
        padding: 8px 12px;
        border: none;
        border-radius: 5px;
        background-color: transparent;
        font-weight: 500;
    }}
    QPushButton#NavButton:hover {{
        background-color: {t.surface_hover};
    }}
    QPushButton#NavButton:checked {{
        background-color: {t.surface_selected};
        color: {t.accent};
        font-weight: 700;
        border-left: 3px solid {t.accent};
    }}
    QLineEdit, QComboBox, QSpinBox, QPlainTextEdit, QTextEdit {{
        background-color: {t.surface_background};
        border: 1px solid {t.border};
        border-radius: 5px;
        padding: 4px 8px;
        selection-background-color: {t.surface_selected};
    }}
    QComboBox {{
        padding: 4px 28px 4px 10px;
        min-height: 22px;
    }}
    QComboBox::drop-down {{
        subcontrol-origin: padding;
        subcontrol-position: top right;
        width: 24px;
        border-left: 1px solid {t.border};
        border-top-right-radius: 4px;
        border-bottom-right-radius: 4px;
        background-color: transparent;
    }}
    QComboBox::drop-down:hover {{
        background-color: {t.surface_hover};
    }}
    QComboBox::down-arrow {{
        image: url("{chevron_svg}");
        width: 13px;
        height: 13px;
    }}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{
        border: 1px solid {t.accent};
    }}
    QTableView, QTreeView {{
        background-color: {t.surface_background};
        alternate-background-color: {t.surface_alt};
        border: 1px solid {t.border};
        border-radius: 5px;
        gridline-color: {t.border};
        selection-background-color: {t.surface_selected};
        selection-color: {t.text_primary};
    }}
    QTableView::item:hover, QTreeView::item:hover {{
        background-color: {t.surface_hover};
    }}
    QHeaderView::section {{
        background-color: {t.panel_background};
        color: {t.text_secondary};
        border: none;
        border-right: 1px solid {t.border};
        border-bottom: 1px solid {t.border};
        padding: 5px 8px;
        font-weight: 600;
    }}
    QProgressBar {{
        background-color: {t.progress_track};
        border: 1px solid {t.border};
        border-radius: 4px;
        text-align: center;
        min-height: 16px;
    }}
    QProgressBar::chunk {{
        background-color: {t.progress_fill};
        border-radius: 3px;
    }}
    QTabWidget::pane {{
        border: 1px solid {t.border};
        background-color: {t.panel_background};
        border-radius: 5px;
    }}
    QTabBar::tab {{
        background-color: {t.window_background};
        border: 1px solid {t.border};
        border-bottom: none;
        padding: 6px 14px;
        border-top-left-radius: 5px;
        border-top-right-radius: 5px;
        margin-right: 2px;
    }}
    QTabBar::tab:selected {{
        background-color: {t.panel_background};
        font-weight: 600;
        border-bottom: 2px solid {t.accent};
    }}
    QStatusBar {{
        background-color: {t.panel_background};
        border-top: 1px solid {t.border};
        color: {t.text_secondary};
    }}
    QToolTip {{
        background-color: {t.panel_background};
        color: {t.text_primary};
        border: 1px solid {t.border};
        padding: 4px 6px;
    }}
    QSplitter::handle {{
        background-color: transparent;
    }}
    QSplitter::handle:horizontal {{
        width: 6px;
    }}
    QSplitter::handle:vertical {{
        height: 6px;
    }}
    QSplitter::handle:hover {{
        background-color: {t.accent};
        border-radius: 2px;
    }}
    QFrame#ToastBanner {{
        background-color: {t.panel_background};
        border: 1px solid {t.accent};
        border-radius: 6px;
    }}
    """


class ThemeManager(QObject):
    theme_changed = Signal(object)  # emits ThemeTokens

    def __init__(self, initial_preference: str = "system", font_size_pt: int = 10) -> None:
        super().__init__()
        self._preference = initial_preference
        self._font_size_pt = font_size_pt
        self._tokens = DARK_TOKENS if (initial_preference == "dark" or (initial_preference == "system" and detect_system_dark())) else LIGHT_TOKENS

    @property
    def preference(self) -> str:
        return self._preference

    @property
    def font_size_pt(self) -> int:
        return self._font_size_pt

    @property
    def tokens(self) -> ThemeTokens:
        return self._tokens

    def apply(self, app: QApplication, preference: str | None = None, font_size_pt: int | None = None) -> ThemeTokens:
        if preference is not None:
            self._preference = preference
        if font_size_pt is not None:
            self._font_size_pt = max(8, min(18, int(font_size_pt)))
        if self._preference == "dark":
            tokens = DARK_TOKENS
        elif self._preference == "light":
            tokens = LIGHT_TOKENS
        else:
            tokens = DARK_TOKENS if detect_system_dark() else LIGHT_TOKENS
        self._tokens = tokens
        app.setStyle("Fusion")
        pal = QPalette()
        pal.setColor(QPalette.ColorRole.Window, QColor(tokens.window_background))
        pal.setColor(QPalette.ColorRole.WindowText, QColor(tokens.text_primary))
        pal.setColor(QPalette.ColorRole.Base, QColor(tokens.surface_background))
        pal.setColor(QPalette.ColorRole.AlternateBase, QColor(tokens.surface_alt))
        pal.setColor(QPalette.ColorRole.Text, QColor(tokens.text_primary))
        pal.setColor(QPalette.ColorRole.Button, QColor(tokens.surface_background))
        pal.setColor(QPalette.ColorRole.ButtonText, QColor(tokens.text_primary))
        pal.setColor(QPalette.ColorRole.Highlight, QColor(tokens.surface_selected))
        pal.setColor(QPalette.ColorRole.HighlightedText, QColor(tokens.text_primary))
        pal.setColor(QPalette.ColorRole.Link, QColor(tokens.accent))
        app.setPalette(pal)
        app.setStyleSheet(build_stylesheet(tokens, self._font_size_pt))
        self.theme_changed.emit(tokens)
        return tokens
