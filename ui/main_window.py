"""Main QMainWindow shell, navigation, 50ms event-flush loop, and safe shutdown."""
from __future__ import annotations

import base64
import threading
from typing import Optional

from PySide6.QtCore import QByteArray, QObject, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QCloseEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QComboBox, QFrame, QHBoxLayout, QLabel,
    QMainWindow, QMessageBox, QPushButton, QSplitter, QStackedWidget,
    QStatusBar, QVBoxLayout, QWidget,
)

from backend.zip_reader import human_size
from models.archive import ArchiveModel
from models.session import DownloadSessionRecord
from services.archive_service import ArchiveService
from services.diagnostics_service import DiagnosticsService
from services.download_service import DownloadService
from services.event_bus import EventCoalescingBus
from services.history_service import HistoryService
from services.settings_service import SettingsService
from ui.dialogs.conflict_dialog import ConflictDialog
from ui.dialogs.help_dialog import HelpDialog
from ui.dialogs.recovery_dialog import RecoveryDialog
from ui.pages.archive_explorer_page import ArchiveExplorerPage
from ui.pages.diagnostics_page import DiagnosticsPage
from ui.pages.downloads_page import DownloadsPage
from ui.pages.history_page import HistoryPage
from ui.pages.settings_page import SettingsPage
from ui.themes import ThemeManager, ThemeTokens
from ui.themes.icons import get_themed_icon
from ui.widgets.toast_banner import ToastBanner


class _ConflictPromptBridge(QObject):
    prompt_requested = Signal(str, str, str, object, object)  # (arc_path, dest_path, session_id, result_box, done_event)

    @Slot(str, str, str, object, object)
    def show_prompt(self, arc_path: str, dest_path: str, _sid: str, result_box: dict, done_event: threading.Event) -> None:
        try:
            dlg = ConflictDialog(arc_path, dest_path, self.parent())
            if dlg.exec():
                result_box["action"] = dlg.chosen_action
                result_box["apply_all"] = dlg.apply_to_all
            else:
                result_box["action"] = "skip"
                result_box["apply_all"] = False
        finally:
            done_event.set()


class MainWindow(QMainWindow):
    PAGE_EXPLORER = 0
    PAGE_DOWNLOADS = 1
    PAGE_HISTORY = 2
    PAGE_DIAGNOSTICS = 3
    PAGE_SETTINGS = 4

    def __init__(
        self,
        *,
        settings_service: SettingsService,
        archive_service: ArchiveService,
        download_service: DownloadService,
        history_service: HistoryService,
        diagnostics_service: DiagnosticsService,
        event_bus: EventCoalescingBus,
        theme_manager: ThemeManager,
        interrupted_sessions: Optional[list[DownloadSessionRecord]] = None,
    ) -> None:
        super().__init__()
        self.settings_service = settings_service
        self.archive_service = archive_service
        self.download_service = download_service
        self.history_service = history_service
        self.diagnostics_service = diagnostics_service
        self.event_bus = event_bus
        self.theme_manager = theme_manager
        self._closing = False
        self._interrupted_sessions = interrupted_sessions or []

        self.setWindowTitle("ZipOpener — Remote ZIP Explorer & Selective Extractor")
        self.setMinimumSize(1024, 680)
        self.resize(1280, 820)

        self._conflict_bridge = _ConflictPromptBridge(self)
        self._conflict_bridge.prompt_requested.connect(
            self._conflict_bridge.show_prompt,
            Qt.ConnectionType.QueuedConnection,
        )
        self.download_service.set_conflict_handler(self._resolve_conflict_from_worker)

        self._build_ui()
        self._connect_signals()
        self._setup_shortcuts()
        self._restore_window_state()
        self._apply_theme_tokens(self.theme_manager.tokens)

        # 50 ms bounded UI event coalescing timer (20 updates/sec max, Spec §9.3)
        self._flush_timer = QTimer(self)
        self._flush_timer.setInterval(50)
        self._flush_timer.timeout.connect(self._flush_events)
        self._flush_timer.start()

        if self._interrupted_sessions:
            QTimer.singleShot(200, self._show_startup_recovery)

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Top Toolbar
        top_bar = QFrame()
        top_bar.setObjectName("TopBar")
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(14, 8, 14, 8)
        self.brand_lbl = QLabel("<b>ZipOpener</b>")
        self.brand_lbl.setObjectName("PageTitle")
        self.context_lbl = QLabel("Archive Explorer")
        self.context_lbl.setObjectName("MutedLabel")
        self.context_lbl.setMinimumWidth(120)

        self.quick_theme_combo = QComboBox()
        self.quick_theme_combo.setMinimumWidth(140)
        self.quick_theme_combo.setMaxVisibleItems(10)
        self.quick_theme_combo.addItem("Theme: System", "system")
        self.quick_theme_combo.addItem("Theme: Light", "light")
        self.quick_theme_combo.addItem("Theme: Dark", "dark")
        idx = self.quick_theme_combo.findData(self.theme_manager.preference)
        if idx >= 0:
            self.quick_theme_combo.setCurrentIndex(idx)

        self.help_btn = QPushButton("Help")
        self.help_btn.setToolTip("Keyboard shortcuts and feature guide (F1)")
        self.quick_settings_btn = QPushButton("Settings")
        top_layout.addWidget(self.brand_lbl)
        top_layout.addSpacing(12)
        top_layout.addWidget(self.context_lbl, 1)
        top_layout.addWidget(self.quick_theme_combo)
        top_layout.addWidget(self.help_btn)
        top_layout.addWidget(self.quick_settings_btn)
        outer.addWidget(top_bar)

        # Main horizontal splitter (Sidebar | Content)
        self.shell_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.shell_splitter.setHandleWidth(4)

        self.sidebar = QFrame()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setMinimumWidth(175)
        self.sidebar.setMaximumWidth(280)
        side_layout = QVBoxLayout(self.sidebar)
        side_layout.setContentsMargins(10, 12, 10, 12)
        side_layout.setSpacing(4)

        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self._nav_buttons: list[QPushButton] = []
        for idx, title in enumerate([
            "Archive Explorer",
            "Downloads",
            "History",
            "Diagnostics",
            "Settings",
        ]):
            btn = QPushButton(title)
            btn.setObjectName("NavButton")
            btn.setCheckable(True)
            if idx == 0:
                btn.setChecked(True)
            self._nav_group.addButton(btn, idx)
            self._nav_buttons.append(btn)
            side_layout.addWidget(btn)

        side_layout.addStretch()
        out_hdr = QLabel("Default Output")
        out_hdr.setObjectName("MutedLabel")
        self.sidebar_output_lbl = QLabel("")
        self.sidebar_output_lbl.setObjectName("MutedLabel")
        side_layout.addWidget(out_hdr)
        side_layout.addWidget(self.sidebar_output_lbl)

        # Right area: Stacked pages + floating higher-Z Toast banner
        content_wrap = QWidget()
        content_layout = QVBoxLayout(content_wrap)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)

        self.stack = QStackedWidget()
        self.explorer_page = ArchiveExplorerPage(
            self.archive_service, self.download_service, self.settings_service, self.history_service
        )
        self.downloads_page = DownloadsPage(self.download_service, self.settings_service)
        self.history_page = HistoryPage(self.history_service)
        self.diagnostics_page = DiagnosticsPage(self.diagnostics_service)
        self.settings_page = SettingsPage(self.settings_service)

        self.stack.addWidget(self.explorer_page)
        self.stack.addWidget(self.downloads_page)
        self.stack.addWidget(self.history_page)
        self.stack.addWidget(self.diagnostics_page)
        self.stack.addWidget(self.settings_page)
        content_layout.addWidget(self.stack, 1)

        # ToastBanner is parented to content_wrap (outside layout) so alerts float on higher Z-axis
        self.toast = ToastBanner(content_wrap)

        self.shell_splitter.addWidget(self.sidebar)
        self.shell_splitter.addWidget(content_wrap)
        self.shell_splitter.setStretchFactor(0, 0)
        self.shell_splitter.setStretchFactor(1, 1)
        outer.addWidget(self.shell_splitter, 1)

        # Status Bar
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_lbl = QLabel("Status: Ready | Active sessions: 0 | Aggregate speed: —")
        self.status_bar.addWidget(self.status_lbl, 1)

        self._update_sidebar_output()

    def _connect_signals(self) -> None:
        self._nav_group.idClicked.connect(self.navigate_to)
        self.help_btn.clicked.connect(self._show_help)
        self.quick_settings_btn.clicked.connect(lambda: self.navigate_to(self.PAGE_SETTINGS))
        self.quick_theme_combo.currentIndexChanged.connect(self._on_quick_theme_changed)

        self.explorer_page.archive_loaded.connect(self._on_archive_loaded)
        self.explorer_page.extraction_started.connect(self._on_extraction_started)
        self.explorer_page.notify.connect(self._show_toast)

        self.downloads_page.open_diagnostics_requested.connect(self._open_diagnostics_for_session)
        self.downloads_page.notify.connect(self._show_toast)

        self.history_page.reopen_url_requested.connect(self._reopen_from_history)
        self.history_page.attach_resume_requested.connect(self._attach_from_history)
        self.history_page.notify.connect(self._show_toast)

        self.diagnostics_page.notify.connect(self._show_toast)

        self.settings_page.theme_requested.connect(self._apply_theme_preference)
        self.settings_page.appearance_changed.connect(self._apply_appearance)
        self.settings_page.notify.connect(self._show_toast)
        self.settings_service.add_listener(self._on_settings_updated)
        self.theme_manager.theme_changed.connect(self._apply_theme_tokens)

        app = QApplication.instance()
        if app is not None and hasattr(app.styleHints(), "colorSchemeChanged"):
            app.styleHints().colorSchemeChanged.connect(self._on_system_scheme_changed)

    def _setup_shortcuts(self) -> None:
        QShortcut(QKeySequence("F1"), self, activated=self._show_help)
        QShortcut(QKeySequence("Ctrl+L"), self, activated=self._focus_url)
        QShortcut(QKeySequence("Ctrl+O"), self, activated=self._focus_url)
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self._focus_search)
        QShortcut(QKeySequence("Ctrl+E"), self, activated=self._shortcut_extract)
        QShortcut(QKeySequence("F5"), self, activated=self._shortcut_refresh)
        QShortcut(QKeySequence("Ctrl+1"), self, activated=lambda: self.navigate_to(self.PAGE_EXPLORER))
        QShortcut(QKeySequence("Ctrl+2"), self, activated=lambda: self.navigate_to(self.PAGE_DOWNLOADS))
        QShortcut(QKeySequence("Ctrl+3"), self, activated=lambda: self.navigate_to(self.PAGE_HISTORY))
        QShortcut(QKeySequence("Ctrl+4"), self, activated=lambda: self.navigate_to(self.PAGE_DIAGNOSTICS))
        QShortcut(QKeySequence("Ctrl+5"), self, activated=lambda: self.navigate_to(self.PAGE_SETTINGS))
        QShortcut(QKeySequence("Ctrl+A"), self, activated=self._shortcut_select_visible)
        QShortcut(QKeySequence("Ctrl+Shift+A"), self, activated=self._shortcut_clear_selection)
        QShortcut(QKeySequence("Space"), self, activated=self._shortcut_toggle_pause)

    def _shortcut_select_visible(self) -> None:
        if self.stack.currentIndex() == self.PAGE_EXPLORER and not self.explorer_page.url_input.hasFocus() and not self.explorer_page.search_input.hasFocus():
            self.explorer_page._select_visible()

    def _shortcut_clear_selection(self) -> None:
        if self.stack.currentIndex() == self.PAGE_EXPLORER:
            self.explorer_page._clear_selection()

    def _shortcut_toggle_pause(self) -> None:
        if self.stack.currentIndex() == self.PAGE_DOWNLOADS and not self.downloads_page.search_input.hasFocus():
            if self.downloads_page.pause_btn.isEnabled():
                self.downloads_page._pause_clicked()
            elif self.downloads_page.resume_btn.isEnabled():
                self.downloads_page._resume_clicked()

    def _show_help(self) -> None:
        HelpDialog(self).exec()

    def _focus_url(self) -> None:
        self.navigate_to(self.PAGE_EXPLORER)
        self.explorer_page.url_input.setFocus()
        self.explorer_page.url_input.selectAll()

    def _focus_search(self) -> None:
        if self.stack.currentIndex() == self.PAGE_DOWNLOADS:
            self.downloads_page.search_input.setFocus()
        elif self.stack.currentIndex() == self.PAGE_DIAGNOSTICS:
            self.diagnostics_page.log_search.setFocus()
        else:
            self.navigate_to(self.PAGE_EXPLORER)
            self.explorer_page.search_input.setFocus()

    def _shortcut_extract(self) -> None:
        if self.stack.currentIndex() == self.PAGE_EXPLORER and self.explorer_page.start_extract_btn.isEnabled():
            self.explorer_page._start_extraction()

    def _shortcut_refresh(self) -> None:
        if self.stack.currentIndex() == self.PAGE_HISTORY:
            self.history_page.refresh()
        elif self.stack.currentIndex() == self.PAGE_DIAGNOSTICS:
            self.diagnostics_page.refresh()

    @staticmethod
    def _short_label(text: str, max_len: int = 48) -> str:
        return text if len(text) <= max_len else text[: max_len - 3] + "…"

    def navigate_to(self, page_index: int) -> None:
        if 0 <= page_index < self.stack.count():
            self.stack.setCurrentIndex(page_index)
            btn = self._nav_group.button(page_index)
            if btn:
                btn.setChecked(True)
            names = ["Archive Explorer", "Downloads", "History", "Diagnostics", "Settings"]
            arc = self.explorer_page._current_archive
            prefix = f"{self._short_label(arc.display_name)} — " if arc else ""
            self.context_lbl.setText(f"{prefix}{names[page_index]}")
            if page_index == self.PAGE_DOWNLOADS:
                self.downloads_page.sync_from_service()
            elif page_index == self.PAGE_HISTORY:
                self.history_page.refresh()
            elif page_index == self.PAGE_DIAGNOSTICS:
                self.diagnostics_page.refresh()

    def _show_toast(self, message: str, level: str = "info") -> None:
        if self.settings_service.get_settings().notifications_enabled or level == "error":
            self.toast.show_message(message, level=level)

    def _on_archive_loaded(self, archive: ArchiveModel) -> None:
        self.diagnostics_service.set_current_archive(archive)
        self.context_lbl.setText(f"{self._short_label(archive.display_name)} — Archive Explorer")

    def _on_extraction_started(self, session_id: str) -> None:
        self.downloads_page.set_active_session(session_id)
        self.navigate_to(self.PAGE_DOWNLOADS)
        self._show_toast(f"Started extraction session {session_id}.", "info")

    def _open_diagnostics_for_session(self, session_id: str) -> None:
        self.diagnostics_page.set_session_filter(session_id)
        self.navigate_to(self.PAGE_DIAGNOSTICS)

    def _reopen_from_history(self, url: str) -> None:
        self.navigate_to(self.PAGE_EXPLORER)
        self.explorer_page.set_url_and_open(url)

    def _attach_from_history(self, url: str, rec: DownloadSessionRecord) -> None:
        self.navigate_to(self.PAGE_EXPLORER)
        self.explorer_page.set_url_and_open(url, attach_record=rec)

    def _on_settings_updated(self, _settings) -> None:
        self._update_sidebar_output()
        self.explorer_page.refresh_from_settings()

    def _update_sidebar_output(self) -> None:
        s = self.settings_service.get_settings()
        raw = s.default_output_dir
        avail = max(120, self.sidebar.width() - 28)
        elided = self.sidebar_output_lbl.fontMetrics().elidedText(raw, Qt.TextElideMode.ElideMiddle, avail)
        self.sidebar_output_lbl.setText(elided)
        self.sidebar_output_lbl.setToolTip(raw)

    def _on_quick_theme_changed(self, _idx: int) -> None:
        pref = str(self.quick_theme_combo.currentData())
        self._apply_theme_preference(pref)
        s = self.settings_service.get_settings()
        if s.theme != pref:
            s.theme = pref
            self.settings_service.update_settings(s)
            self.settings_page.load_from_service()

    def _apply_theme_preference(self, pref: str) -> None:
        app = QApplication.instance()
        if app is not None:
            self.theme_manager.apply(app, pref)
        idx = self.quick_theme_combo.findData(pref)
        if idx >= 0 and self.quick_theme_combo.currentIndex() != idx:
            self.quick_theme_combo.blockSignals(True)
            self.quick_theme_combo.setCurrentIndex(idx)
            self.quick_theme_combo.blockSignals(False)

    def _apply_appearance(self, pref: str, font_size_pt: int) -> None:
        app = QApplication.instance()
        if app is not None:
            self.theme_manager.apply(app, pref, font_size_pt=font_size_pt)

    def _on_system_scheme_changed(self, _scheme) -> None:
        if self.theme_manager.preference == "system":
            app = QApplication.instance()
            if app is not None:
                self.theme_manager.apply(app, "system")

    def _apply_theme_tokens(self, tokens: ThemeTokens) -> None:
        nav_icons = ["archive", "download", "history", "activity", "settings"]
        for btn, icon_name in zip(self._nav_buttons, nav_icons):
            btn.setIcon(get_themed_icon(icon_name, tokens.text_primary, 16))
        self.help_btn.setIcon(get_themed_icon("info", tokens.text_primary, 15))
        self.quick_settings_btn.setIcon(get_themed_icon("settings", tokens.text_primary, 15))

        self.explorer_page.apply_theme(tokens)
        self.downloads_page.apply_theme(tokens)
        self.history_page.apply_theme(tokens)
        self.diagnostics_page.apply_theme(tokens)
        self.settings_page.apply_theme(tokens)
        self._update_sidebar_output()

    def _flush_events(self) -> None:
        batch = self.event_bus.drain_batch(max_terminal=500, max_progress=500)
        if batch:
            self.downloads_page.handle_events(batch)
        active = self.download_service.active_session_count()
        bps = self.download_service.get_aggregate_speed_bps() if active else 0
        speed_txt = f"{human_size(bps)}/s" if bps > 0 else "—"
        state_txt = "Extracting" if active else "Ready"
        self.status_lbl.setText(f"Status: {state_txt} | Active sessions: {active} | Aggregate speed: {speed_txt}")
        dl_btn = self._nav_group.button(self.PAGE_DOWNLOADS)
        if dl_btn is not None:
            dl_btn.setText(f"Downloads ({active})" if active else "Downloads")
        if active:
            self.downloads_page.refresh_active_summary()

    def _resolve_conflict_from_worker(
        self, session_id: str, _entry_id: str, arc_path: str, dest_path: str
    ) -> tuple[str, bool]:
        if self._closing:
            return "skip", False
        result_box = {"action": "skip", "apply_all": False}
        done_event = threading.Event()
        self._conflict_bridge.prompt_requested.emit(arc_path, dest_path, session_id, result_box, done_event)
        while not done_event.is_set():
            if self._closing:
                return "skip", False
            done_event.wait(0.1)
        return str(result_box["action"]), bool(result_box["apply_all"])

    def _show_startup_recovery(self) -> None:
        dlg = RecoveryDialog(self._interrupted_sessions, self)
        if dlg.exec() and dlg.action == "history":
            self.navigate_to(self.PAGE_HISTORY)
            if dlg.selected_session_id:
                self.history_page.select_session(dlg.selected_session_id)

    def _restore_window_state(self) -> None:
        s = self.settings_service.get_settings()
        if not s.restore_workspace:
            return
        if s.window_geometry_b64:
            try:
                raw = base64.b64decode(s.window_geometry_b64.encode("ascii"))
                self.restoreGeometry(QByteArray(raw))
            except Exception:
                pass
        if s.sidebar_width >= 150:
            self.shell_splitter.setSizes([s.sidebar_width, max(600, self.width() - s.sidebar_width)])
        if len(s.explorer_splitter_sizes) == 3 and sum(s.explorer_splitter_sizes) > 100:
            self.explorer_page.main_splitter.setSizes(s.explorer_splitter_sizes)

    def _save_window_state(self) -> None:
        s = self.settings_service.get_settings()
        s.window_geometry_b64 = base64.b64encode(bytes(self.saveGeometry())).decode("ascii")
        sizes = self.shell_splitter.sizes()
        if sizes:
            s.sidebar_width = max(175, sizes[0])
        ex_sizes = self.explorer_page.main_splitter.sizes()
        if len(ex_sizes) == 3:
            s.explorer_splitter_sizes = ex_sizes
        self.settings_service.update_settings(s)

    def closeEvent(self, event: QCloseEvent) -> None:
        active = self.download_service.active_session_count()
        s = self.settings_service.get_settings()
        if active > 0 and s.confirm_exit_active:
            ans = QMessageBox.question(
                self,
                "Active Extractions Running",
                f"{active} extraction session(s) are still active.\n\n"
                "Do you want to cancel active workers safely, persist session state for recovery, and exit?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                event.ignore()
                return

        self._closing = True
        self._flush_timer.stop()
        clean = self.download_service.shutdown_all(wait_seconds=4.0)
        if not clean:
            ans = QMessageBox.warning(
                self,
                "Workers Still Stopping",
                "Some background workers did not finish within the shutdown timeout. "
                "Force-exiting now may leave incomplete temporary output.",
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            )
            if ans != QMessageBox.StandardButton.Discard:
                self._closing = False
                self._flush_timer.start()
                event.ignore()
                return
        self.archive_service.shutdown()
        self._save_window_state()
        event.accept()
