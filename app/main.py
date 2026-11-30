"""PySide6 desktop application runner."""
from __future__ import annotations

import os
import sys

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from app.bootstrap import build_container
from persistence.paths import resolve_resource_path
from ui.main_window import MainWindow
from ui.themes import ThemeManager


def main(argv: list[str] | None = None) -> int:
    # Apply persisted GUI scale factor before QApplication initialization.
    from persistence.paths import resolve_data_paths
    from persistence.settings_store import SettingsStore
    pre_paths = resolve_data_paths()
    pre_settings = SettingsStore(pre_paths.settings_file).load()
    if pre_settings.ui_scale_pct != 100 and "QT_SCALE_FACTOR" not in os.environ:
        os.environ["QT_SCALE_FACTOR"] = f"{pre_settings.ui_scale_pct / 100.0:.2f}"

    app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName("ZipOpener")
    app.setOrganizationName("ZipOpener")

    icon_path = resolve_resource_path("icons", "zipopener.svg")
    if os.path.exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))

    container = build_container()
    interrupted = container.history_service.startup_recover_interrupted()

    settings = container.settings_service.get_settings()
    theme_manager = ThemeManager(settings.theme, font_size_pt=settings.font_size_pt)
    theme_manager.apply(app, settings.theme, font_size_pt=settings.font_size_pt)

    window = MainWindow(
        settings_service=container.settings_service,
        archive_service=container.archive_service,
        download_service=container.download_service,
        history_service=container.history_service,
        diagnostics_service=container.diagnostics_service,
        event_bus=container.event_bus,
        theme_manager=theme_manager,
        interrupted_sessions=interrupted,
    )
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
