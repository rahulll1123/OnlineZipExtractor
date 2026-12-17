"""Settings page with clean stacked labels, preset dropdowns (Ctrl+Click custom), and validated controls."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea,
    QTabWidget, QVBoxLayout, QWidget,
)

from models.settings import AppSettings, SETTING_SPECS
from services.settings_service import SettingsService
from ui.themes import LIGHT_TOKENS, ThemeTokens
from ui.themes.icons import get_themed_icon
from ui.widgets.loading_overlay import LoadingOverlay
from ui.widgets.preset_value_input import PresetValueInput


class SettingsPage(QWidget):
    theme_requested = Signal(str)
    appearance_changed = Signal(str, int)  # (theme_pref, font_size_pt)
    notify = Signal(str, str)

    def __init__(self, settings_service: SettingsService, parent=None) -> None:
        super().__init__(parent)
        self.settings_service = settings_service
        self._inputs: dict[str, PresetValueInput] = {}
        self._build_ui()
        self.load_from_service()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        # Active portable/user data directory banner
        data_card = QFrame()
        data_card.setObjectName("Card")
        data_layout = QHBoxLayout(data_card)
        data_layout.setContentsMargins(10, 8, 10, 8)
        self.data_location_lbl = QLabel("")
        self.data_location_lbl.setWordWrap(True)
        hint_lbl = QLabel("Tip: Ctrl+Click any preset dropdown to enter a custom value.")
        hint_lbl.setObjectName("MutedLabel")
        data_layout.addWidget(QLabel("<b>Active Data Directory:</b>"))
        data_layout.addWidget(self.data_location_lbl, 1)
        data_layout.addWidget(hint_lbl)
        root.addWidget(data_card)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # --- Tab 1: General ---
        gen_tab = QWidget()
        gen_form = QFormLayout(gen_tab)
        gen_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.theme_combo = QComboBox()
        self.theme_combo.setMaxVisibleItems(10)
        self.theme_combo.addItem("System (Follow OS)", "system")
        self.theme_combo.addItem("Light", "light")
        self.theme_combo.addItem("Dark", "dark")

        self.icon_style_combo = QComboBox()
        self.icon_style_combo.setMaxVisibleItems(10)
        self.icon_style_combo.addItem("Unicolor Theme SVG (Recommended)", "theme_svg")
        self.icon_style_combo.addItem("System / Windows Default Icons", "system_native")

        self.show_tree_cb = QCheckBox("Show folder hierarchy tree panel in Archive Explorer")
        self.font_size_input = self._preset_input("font_size_pt")
        self.ui_scale_input = self._preset_input("ui_scale_pct")
        self.restore_ws_cb = QCheckBox("Restore previous workspace on launch")
        self.notifications_cb = QCheckBox("Show non-blocking notifications")
        self.confirm_exit_cb = QCheckBox("Confirm before exit when active sessions are running")
        self.recent_limit_input = self._preset_input("max_recent_urls")
        self.clear_recent_btn = QPushButton("Clear Recent URL History")

        gen_form.addRow(self._label_with_meta("theme"), self.theme_combo)
        gen_form.addRow(self._label_with_meta("icon_style"), self.icon_style_combo)
        gen_form.addRow(self._label_with_meta("show_folder_tree"), self.show_tree_cb)
        gen_form.addRow(self._label_with_meta("font_size_pt"), self.font_size_input)
        gen_form.addRow(self._label_with_meta("ui_scale_pct"), self.ui_scale_input)
        gen_form.addRow(self._label_with_meta("restore_workspace"), self.restore_ws_cb)
        gen_form.addRow(self._label_with_meta("notifications_enabled"), self.notifications_cb)
        gen_form.addRow(self._label_with_meta("confirm_exit_active"), self.confirm_exit_cb)
        gen_form.addRow(self._label_with_meta("max_recent_urls"), self.recent_limit_input)
        gen_form.addRow("Recent history:", self.clear_recent_btn)
        self.tabs.addTab(gen_tab, "General")

        # --- Tab 2: Output ---
        out_tab = QWidget()
        out_form = QFormLayout(out_tab)
        out_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        dest_row = QHBoxLayout()
        self.default_dir_input = QLineEdit()
        self.browse_default_btn = QPushButton("Browse…")
        self.browse_default_btn.clicked.connect(self._browse_default_dir)
        dest_row.addWidget(self.default_dir_input, 1)
        dest_row.addWidget(self.browse_default_btn)

        self.use_zip_subfolder_cb = QCheckBox("Extract into <destination>/<archive_name>/ head folder")
        self.ask_dest_cb = QCheckBox("Prompt for destination before starting each session")
        self.preserve_struct_cb = QCheckBox("Preserve archive directory structure")
        self.empty_folders_cb = QCheckBox("Create selected empty folders")
        self.conflict_combo = QComboBox()
        self.conflict_combo.setMaxVisibleItems(10)
        self.conflict_combo.addItem("Ask before overwriting", "ask")
        self.conflict_combo.addItem("Skip existing files", "skip")
        self.conflict_combo.addItem("Rename new files", "rename")
        self.conflict_combo.addItem("Overwrite existing files", "overwrite")
        self.cleanup_temp_cb = QCheckBox("Delete temporary .part files on cancel or failure")
        self.open_on_done_cb = QCheckBox("Open output folder automatically after successful completion")
        self.low_disk_input = self._preset_input("low_disk_space_warn_mb")

        out_form.addRow(self._label_with_meta("default_output_dir"), dest_row)
        out_form.addRow(self._label_with_meta("use_archive_name_subfolder"), self.use_zip_subfolder_cb)
        out_form.addRow(self._label_with_meta("ask_destination_each_session"), self.ask_dest_cb)
        out_form.addRow(self._label_with_meta("preserve_folder_structure"), self.preserve_struct_cb)
        out_form.addRow(self._label_with_meta("create_empty_folders"), self.empty_folders_cb)
        out_form.addRow(self._label_with_meta("conflict_policy"), self.conflict_combo)
        out_form.addRow(self._label_with_meta("cleanup_temp_on_cancel"), self.cleanup_temp_cb)
        out_form.addRow(self._label_with_meta("open_output_on_complete"), self.open_on_done_cb)
        out_form.addRow(self._label_with_meta("low_disk_space_warn_mb"), self.low_disk_input)
        self.tabs.addTab(out_tab, "Output")

        # --- Tab 3: Performance ---
        perf_scroll = QScrollArea()
        perf_scroll.setWidgetResizable(True)
        perf_tab = QWidget()
        perf_layout = QVBoxLayout(perf_tab)

        # Quick Suggested Profiles bar
        prof_card = QFrame()
        prof_card.setObjectName("Card")
        prof_row = QHBoxLayout(prof_card)
        prof_row.setContentsMargins(10, 8, 10, 8)
        prof_row.addWidget(QLabel("<b>Suggested Profiles:</b>"))
        btn_balanced = QPushButton("Balanced (Recommended: 6 threads, 32 MB batch)")
        btn_fast = QPushButton("High-Speed Fiber (12 threads, 64 MB batch)")
        btn_gentle = QPushButton("Gentle / Low Bandwidth (3 threads, 16 MB batch)")
        btn_balanced.clicked.connect(lambda: self._apply_perf_profile(6, 32, 2048, 3, 0))
        btn_fast.clicked.connect(lambda: self._apply_perf_profile(12, 64, 4096, 3, 0))
        btn_gentle.clicked.connect(lambda: self._apply_perf_profile(3, 16, 1024, 5, 10))
        prof_row.addWidget(btn_balanced)
        prof_row.addWidget(btn_fast)
        prof_row.addWidget(btn_gentle)
        prof_row.addStretch()
        perf_layout.addWidget(prof_card)

        friendly_box = QGroupBox("Standard Performance Controls")
        friendly_form = QFormLayout(friendly_box)
        friendly_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.parallel_cb = QCheckBox("Enable parallel byte-range extraction")
        self.workers_input = self._preset_input("max_workers")
        self.batch_cb = QCheckBox("Pre-plan and batch adjacent small entries into fewer HTTP requests")
        self.speed_limit_input = self._preset_input("speed_limit_mb_s")
        friendly_form.addRow(self._label_with_meta("parallel_enabled"), self.parallel_cb)
        friendly_form.addRow(self._label_with_meta("max_workers"), self.workers_input)
        friendly_form.addRow(self._label_with_meta("batch_enabled"), self.batch_cb)
        friendly_form.addRow(self._label_with_meta("speed_limit_mb_s"), self.speed_limit_input)
        perf_layout.addWidget(friendly_box)

        adv_box = QGroupBox("Advanced Tuning Controls")
        adv_form = QFormLayout(adv_box)
        adv_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.batch_span_input = self._preset_input("max_batch_span_mb")
        self.chunk_kb_input = self._preset_input("chunk_size_kb")
        self.retries_input = self._preset_input("max_retries")
        self.conn_timeout_input = self._preset_input("connect_timeout_s")
        self.read_timeout_input = self._preset_input("read_timeout_s")
        self.spool_mb_input = self._preset_input("batch_memory_limit_mb")

        adv_form.addRow(self._label_with_meta("max_batch_span_mb"), self.batch_span_input)
        adv_form.addRow(self._label_with_meta("chunk_size_kb"), self.chunk_kb_input)
        adv_form.addRow(self._label_with_meta("max_retries"), self.retries_input)
        adv_form.addRow(self._label_with_meta("connect_timeout_s"), self.conn_timeout_input)
        adv_form.addRow(self._label_with_meta("read_timeout_s"), self.read_timeout_input)
        adv_form.addRow(self._label_with_meta("batch_memory_limit_mb"), self.spool_mb_input)
        perf_layout.addWidget(adv_box)
        perf_layout.addStretch()
        perf_scroll.setWidget(perf_tab)
        self.tabs.addTab(perf_scroll, "Performance")

        # --- Tab 4: Safety ---
        safe_tab = QWidget()
        safe_form = QFormLayout(safe_tab)
        safe_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.max_member_input = self._preset_input("max_member_output_gb")
        self.max_total_input = self._preset_input("max_total_output_gb")
        self.max_ratio_input = self._preset_input("max_compression_ratio")
        self.verify_crc_cb = QCheckBox("Verify CRC32 integrity before committing files")
        self.max_sessions_input = self._preset_input("max_concurrent_sessions")

        safe_form.addRow(self._label_with_meta("max_member_output_gb"), self.max_member_input)
        safe_form.addRow(self._label_with_meta("max_total_output_gb"), self.max_total_input)
        safe_form.addRow(self._label_with_meta("max_compression_ratio"), self.max_ratio_input)
        safe_form.addRow(self._label_with_meta("verify_crc"), self.verify_crc_cb)
        safe_form.addRow(self._label_with_meta("max_concurrent_sessions"), self.max_sessions_input)
        self.tabs.addTab(safe_tab, "Safety")

        # Bottom Save / Reset buttons
        btn_row = QHBoxLayout()
        self.validation_lbl = QLabel("")
        self.validation_lbl.setWordWrap(True)
        self.reset_btn = QPushButton("Reset to Defaults")
        self.save_btn = QPushButton("Save Settings")
        self.save_btn.setObjectName("PrimaryButton")
        btn_row.addWidget(self.validation_lbl, 1)
        btn_row.addWidget(self.reset_btn)
        btn_row.addWidget(self.save_btn)
        root.addLayout(btn_row)

        self.save_btn.clicked.connect(self.save_settings)
        self.reset_btn.clicked.connect(self.reset_defaults)
        self.clear_recent_btn.clicked.connect(self._clear_recent_urls)

        self._loading_overlay = LoadingOverlay(self, blur_target=self.tabs)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._loading_overlay.set_tokens(tokens)
        c = tokens.text_primary
        self.save_btn.setIcon(get_themed_icon("save", tokens.accent_text, 15))
        self.reset_btn.setIcon(get_themed_icon("refresh", c, 15))
        self.clear_recent_btn.setIcon(get_themed_icon("trash", c, 15))
        self.browse_default_btn.setIcon(get_themed_icon("folder", c, 15))

    def _label_with_meta(self, key: str) -> QWidget:
        spec = SETTING_SPECS[key]
        container = QWidget()
        vbox = QVBoxLayout(container)
        vbox.setContentsMargins(0, 2, 8, 2)
        vbox.setSpacing(1)

        title = QLabel(spec.label)
        meta_parts = [spec.scope]
        if spec.unit:
            meta_parts.append(spec.unit)
        if spec.min_val is not None and spec.max_val is not None:
            meta_parts.append(f"{spec.min_val}..{spec.max_val}")
        if spec.restart_required:
            meta_parts.append("Restart required")
        subtitle = QLabel(" • ".join(meta_parts))
        subtitle.setObjectName("MutedLabel")
        font = subtitle.font()
        font.setPointSize(max(7, font.pointSize() - 2))
        subtitle.setFont(font)

        vbox.addWidget(title)
        vbox.addWidget(subtitle)
        container.setToolTip(spec.description)
        return container

    def _preset_input(self, key: str) -> PresetValueInput:
        widget = PresetValueInput(SETTING_SPECS[key], self)
        self._inputs[key] = widget
        return widget

    def _apply_perf_profile(self, workers: int, span_mb: int, chunk_kb: int, retries: int, speed_mb: int) -> None:
        self.parallel_cb.setChecked(workers > 1)
        self.batch_cb.setChecked(True)
        self.workers_input.set_value(workers)
        self.batch_span_input.set_value(span_mb)
        self.chunk_kb_input.set_value(chunk_kb)
        self.retries_input.set_value(retries)
        self.speed_limit_input.set_value(speed_mb)
        self.notify.emit("Applied suggested performance profile (click Save Settings to persist).", "info")

    def load_from_service(self) -> None:
        paths = self.settings_service.paths
        loc = paths.location_description
        if not paths.is_portable and paths.fallback_reason:
            loc += f" (portable folder not writable: {paths.fallback_reason})"
        self.data_location_lbl.setText(loc)

        s = self.settings_service.get_settings()
        idx = self.theme_combo.findData(s.theme)
        if idx >= 0:
            self.theme_combo.setCurrentIndex(idx)
        iidx = self.icon_style_combo.findData(s.icon_style)
        if iidx >= 0:
            self.icon_style_combo.setCurrentIndex(iidx)
        self.show_tree_cb.setChecked(s.show_folder_tree)
        self.font_size_input.set_value(s.font_size_pt)
        self.ui_scale_input.set_value(s.ui_scale_pct)
        self.restore_ws_cb.setChecked(s.restore_workspace)
        self.notifications_cb.setChecked(s.notifications_enabled)
        self.confirm_exit_cb.setChecked(s.confirm_exit_active)
        self.recent_limit_input.set_value(s.max_recent_urls)

        self.default_dir_input.setText(s.default_output_dir)
        self.use_zip_subfolder_cb.setChecked(s.use_archive_name_subfolder)
        self.ask_dest_cb.setChecked(s.ask_destination_each_session)
        self.preserve_struct_cb.setChecked(s.preserve_folder_structure)
        self.empty_folders_cb.setChecked(s.create_empty_folders)
        cidx = self.conflict_combo.findData(s.conflict_policy)
        if cidx >= 0:
            self.conflict_combo.setCurrentIndex(cidx)
        self.cleanup_temp_cb.setChecked(s.cleanup_temp_on_cancel)
        self.open_on_done_cb.setChecked(s.open_output_on_complete)
        self.low_disk_input.set_value(s.low_disk_space_warn_mb)

        self.parallel_cb.setChecked(s.parallel_enabled)
        self.workers_input.set_value(s.max_workers)
        self.batch_cb.setChecked(s.batch_enabled)
        self.speed_limit_input.set_value(s.speed_limit_mb_s)
        self.batch_span_input.set_value(s.max_batch_span_mb)
        self.chunk_kb_input.set_value(s.chunk_size_kb)
        self.retries_input.set_value(s.max_retries)
        self.conn_timeout_input.set_value(s.connect_timeout_s)
        self.read_timeout_input.set_value(s.read_timeout_s)
        self.spool_mb_input.set_value(s.batch_memory_limit_mb)

        self.max_member_input.set_value(s.max_member_output_gb)
        self.max_total_input.set_value(s.max_total_output_gb)
        self.max_ratio_input.set_value(s.max_compression_ratio)
        self.verify_crc_cb.setChecked(s.verify_crc)
        self.max_sessions_input.set_value(s.max_concurrent_sessions)
        self.validation_lbl.setText("")

    def save_settings(self) -> None:
        current = self.settings_service.get_settings()
        updated = AppSettings(
            theme=str(self.theme_combo.currentData()),
            icon_style=str(self.icon_style_combo.currentData()),
            show_folder_tree=self.show_tree_cb.isChecked(),
            font_size_pt=self.font_size_input.value(),
            ui_scale_pct=self.ui_scale_input.value(),
            restore_workspace=self.restore_ws_cb.isChecked(),
            notifications_enabled=self.notifications_cb.isChecked(),
            confirm_exit_active=self.confirm_exit_cb.isChecked(),
            max_recent_urls=self.recent_limit_input.value(),
            default_output_dir=self.default_dir_input.text().strip(),
            use_archive_name_subfolder=self.use_zip_subfolder_cb.isChecked(),
            ask_destination_each_session=self.ask_dest_cb.isChecked(),
            preserve_folder_structure=self.preserve_struct_cb.isChecked(),
            create_empty_folders=self.empty_folders_cb.isChecked(),
            conflict_policy=str(self.conflict_combo.currentData()),
            cleanup_temp_on_cancel=self.cleanup_temp_cb.isChecked(),
            open_output_on_complete=self.open_on_done_cb.isChecked(),
            low_disk_space_warn_mb=self.low_disk_input.value(),
            parallel_enabled=self.parallel_cb.isChecked(),
            max_workers=self.workers_input.value(),
            batch_enabled=self.batch_cb.isChecked(),
            max_batch_span_mb=self.batch_span_input.value(),
            chunk_size_kb=self.chunk_kb_input.value(),
            speed_limit_mb_s=self.speed_limit_input.value(),
            max_retries=self.retries_input.value(),
            connect_timeout_s=self.conn_timeout_input.value(),
            read_timeout_s=self.read_timeout_input.value(),
            batch_memory_limit_mb=self.spool_mb_input.value(),
            max_member_output_gb=self.max_member_input.value(),
            max_total_output_gb=self.max_total_input.value(),
            max_compression_ratio=self.max_ratio_input.value(),
            verify_crc=self.verify_crc_cb.isChecked(),
            max_concurrent_sessions=self.max_sessions_input.value(),
            window_geometry_b64=current.window_geometry_b64,
            sidebar_width=current.sidebar_width,
            explorer_splitter_sizes=current.explorer_splitter_sizes,
            explorer_visible_columns=current.explorer_visible_columns,
            recent_urls=current.recent_urls,
        )
        self._loading_overlay.show_loading("Saving and applying settings…")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        QApplication.processEvents()
        try:
            errors = self.settings_service.update_settings(updated)
            if errors:
                self.validation_lbl.setText("; ".join(errors.values()))
                self.notify.emit("Settings validation failed. Check highlighted values.", "error")
                return
            scale_note = " Restart to apply GUI scale change." if updated.ui_scale_pct != current.ui_scale_pct else ""
            self.validation_lbl.setText(f"Settings saved.{scale_note}")
            self.theme_requested.emit(updated.theme)
            self.appearance_changed.emit(updated.theme, updated.font_size_pt)
            self.notify.emit(f"Settings saved and applied.{scale_note}", "success")
        finally:
            QApplication.restoreOverrideCursor()
            QTimer.singleShot(180, self._loading_overlay.hide_loading)

    def reset_defaults(self) -> None:
        ans = QMessageBox.question(
            self,
            "Reset Settings",
            "Reset all preferences back to safe defaults?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self._loading_overlay.show_loading("Resetting settings to defaults…")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        QApplication.processEvents()
        try:
            fresh = AppSettings()
            self.settings_service.update_settings(fresh)
            self.load_from_service()
            self.theme_requested.emit(fresh.theme)
            self.appearance_changed.emit(fresh.theme, fresh.font_size_pt)
            self.notify.emit("Settings reset to defaults.", "info")
        finally:
            QApplication.restoreOverrideCursor()
            QTimer.singleShot(180, self._loading_overlay.hide_loading)

    def _browse_default_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Choose Default Output Folder", self.default_dir_input.text())
        if chosen:
            self.default_dir_input.setText(chosen)

    def _clear_recent_urls(self) -> None:
        self.settings_service.clear_recent_urls()
        self.notify.emit("Cleared recent URL history.", "info")
