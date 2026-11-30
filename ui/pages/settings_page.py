"""Settings page exposing validated, backend-enforced General, Output, Performance, and Safety settings."""
from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea,
    QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from models.settings import AppSettings, SETTING_SPECS
from services.settings_service import SettingsService


class SettingsPage(QWidget):
    theme_requested = Signal(str)
    notify = Signal(str, str)

    def __init__(self, settings_service: SettingsService, parent=None) -> None:
        super().__init__(parent)
        self.settings_service = settings_service
        self._build_ui()
        self.load_from_service()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        # Active portable/user data directory banner (Spec §2.1)
        data_card = QFrame()
        data_card.setObjectName("Card")
        data_layout = QHBoxLayout(data_card)
        data_layout.setContentsMargins(10, 8, 10, 8)
        self.data_location_lbl = QLabel("")
        self.data_location_lbl.setWordWrap(True)
        data_layout.addWidget(QLabel("<b>Active Data Directory:</b>"))
        data_layout.addWidget(self.data_location_lbl, 1)
        root.addWidget(data_card)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # --- Tab 1: General ---
        gen_tab = QWidget()
        gen_form = QFormLayout(gen_tab)
        self.theme_combo = QComboBox()
        self.theme_combo.addItem("System (Follow OS)", "system")
        self.theme_combo.addItem("Light", "light")
        self.theme_combo.addItem("Dark", "dark")
        self.restore_ws_cb = QCheckBox("Restore previous workspace on launch")
        self.notifications_cb = QCheckBox("Show non-blocking notifications")
        self.confirm_exit_cb = QCheckBox("Confirm before exit when active sessions are running")
        self.recent_limit_spin = self._spin_from_spec("max_recent_urls")
        self.clear_recent_btn = QPushButton("Clear Recent URL History")

        gen_form.addRow(self._label_with_meta("theme"), self.theme_combo)
        gen_form.addRow(self._label_with_meta("restore_workspace"), self.restore_ws_cb)
        gen_form.addRow(self._label_with_meta("notifications_enabled"), self.notifications_cb)
        gen_form.addRow(self._label_with_meta("confirm_exit_active"), self.confirm_exit_cb)
        gen_form.addRow(self._label_with_meta("max_recent_urls"), self.recent_limit_spin)
        gen_form.addRow("Recent history:", self.clear_recent_btn)
        self.tabs.addTab(gen_tab, "General")

        # --- Tab 2: Output ---
        out_tab = QWidget()
        out_form = QFormLayout(out_tab)
        dest_row = QHBoxLayout()
        self.default_dir_input = QLineEdit()
        browse_btn = QPushButton("Browse…")
        browse_btn.clicked.connect(self._browse_default_dir)
        dest_row.addWidget(self.default_dir_input, 1)
        dest_row.addWidget(browse_btn)

        self.ask_dest_cb = QCheckBox("Prompt for destination before starting each session")
        self.preserve_struct_cb = QCheckBox("Preserve archive directory structure")
        self.empty_folders_cb = QCheckBox("Create selected empty folders")
        self.conflict_combo = QComboBox()
        self.conflict_combo.addItem("Ask before overwriting", "ask")
        self.conflict_combo.addItem("Skip existing files", "skip")
        self.conflict_combo.addItem("Rename new files", "rename")
        self.conflict_combo.addItem("Overwrite existing files", "overwrite")
        self.cleanup_temp_cb = QCheckBox("Delete temporary .part files on cancel or failure")
        self.open_on_done_cb = QCheckBox("Open output folder automatically after successful completion")
        self.low_disk_spin = self._spin_from_spec("low_disk_space_warn_mb")

        out_form.addRow(self._label_with_meta("default_output_dir"), dest_row)
        out_form.addRow(self._label_with_meta("ask_destination_each_session"), self.ask_dest_cb)
        out_form.addRow(self._label_with_meta("preserve_folder_structure"), self.preserve_struct_cb)
        out_form.addRow(self._label_with_meta("create_empty_folders"), self.empty_folders_cb)
        out_form.addRow(self._label_with_meta("conflict_policy"), self.conflict_combo)
        out_form.addRow(self._label_with_meta("cleanup_temp_on_cancel"), self.cleanup_temp_cb)
        out_form.addRow(self._label_with_meta("open_output_on_complete"), self.open_on_done_cb)
        out_form.addRow(self._label_with_meta("low_disk_space_warn_mb"), self.low_disk_spin)
        self.tabs.addTab(out_tab, "Output")

        # --- Tab 3: Performance ---
        perf_scroll = QScrollArea()
        perf_scroll.setWidgetResizable(True)
        perf_tab = QWidget()
        perf_layout = QVBoxLayout(perf_tab)

        friendly_box = QGroupBox("Standard Performance Controls")
        friendly_form = QFormLayout(friendly_box)
        self.parallel_cb = QCheckBox("Enable parallel byte-range extraction")
        self.workers_spin = self._spin_from_spec("max_workers")
        self.batch_cb = QCheckBox("Batch adjacent small entries into fewer HTTP requests")
        self.speed_limit_spin = self._spin_from_spec("speed_limit_mb_s")
        friendly_form.addRow(self._label_with_meta("parallel_enabled"), self.parallel_cb)
        friendly_form.addRow(self._label_with_meta("max_workers"), self.workers_spin)
        friendly_form.addRow(self._label_with_meta("batch_enabled"), self.batch_cb)
        friendly_form.addRow(self._label_with_meta("speed_limit_mb_s"), self.speed_limit_spin)
        perf_layout.addWidget(friendly_box)

        adv_box = QGroupBox("Advanced Tuning Controls")
        adv_form = QFormLayout(adv_box)
        self.batch_span_spin = self._spin_from_spec("max_batch_span_mb")
        self.chunk_kb_spin = self._spin_from_spec("chunk_size_kb")
        self.retries_spin = self._spin_from_spec("max_retries")
        self.conn_timeout_spin = self._spin_from_spec("connect_timeout_s")
        self.read_timeout_spin = self._spin_from_spec("read_timeout_s")
        self.spool_mb_spin = self._spin_from_spec("batch_memory_limit_mb")

        adv_form.addRow(self._label_with_meta("max_batch_span_mb"), self.batch_span_spin)
        adv_form.addRow(self._label_with_meta("chunk_size_kb"), self.chunk_kb_spin)
        adv_form.addRow(self._label_with_meta("max_retries"), self.retries_spin)
        adv_form.addRow(self._label_with_meta("connect_timeout_s"), self.conn_timeout_spin)
        adv_form.addRow(self._label_with_meta("read_timeout_s"), self.read_timeout_spin)
        adv_form.addRow(self._label_with_meta("batch_memory_limit_mb"), self.spool_mb_spin)
        perf_layout.addWidget(adv_box)
        perf_layout.addStretch()
        perf_scroll.setWidget(perf_tab)
        self.tabs.addTab(perf_scroll, "Performance")

        # --- Tab 4: Safety ---
        safe_tab = QWidget()
        safe_form = QFormLayout(safe_tab)
        self.max_member_spin = self._spin_from_spec("max_member_output_gb")
        self.max_total_spin = self._spin_from_spec("max_total_output_gb")
        self.max_ratio_spin = self._spin_from_spec("max_compression_ratio")
        self.verify_crc_cb = QCheckBox("Verify CRC32 integrity before committing files")
        self.max_sessions_spin = self._spin_from_spec("max_concurrent_sessions")

        safe_form.addRow(self._label_with_meta("max_member_output_gb"), self.max_member_spin)
        safe_form.addRow(self._label_with_meta("max_total_output_gb"), self.max_total_spin)
        safe_form.addRow(self._label_with_meta("max_compression_ratio"), self.max_ratio_spin)
        safe_form.addRow(self._label_with_meta("verify_crc"), self.verify_crc_cb)
        safe_form.addRow(self._label_with_meta("max_concurrent_sessions"), self.max_sessions_spin)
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

    def _label_with_meta(self, key: str) -> QLabel:
        spec = SETTING_SPECS[key]
        meta_parts = [spec.scope]
        if spec.unit:
            meta_parts.append(spec.unit)
        if spec.min_val is not None and spec.max_val is not None:
            meta_parts.append(f"{spec.min_val}..{spec.max_val}")
        lbl = QLabel(f"{spec.label}\n<small style='opacity:0.7'>({' • '.join(meta_parts)})</small>")
        lbl.setToolTip(spec.description)
        return lbl

    def _spin_from_spec(self, key: str) -> QSpinBox:
        spec = SETTING_SPECS[key]
        sb = QSpinBox()
        sb.setRange(int(spec.min_val), int(spec.max_val))
        if spec.unit:
            sb.setSuffix(f" {spec.unit}")
        sb.setToolTip(spec.description)
        return sb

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
        self.restore_ws_cb.setChecked(s.restore_workspace)
        self.notifications_cb.setChecked(s.notifications_enabled)
        self.confirm_exit_cb.setChecked(s.confirm_exit_active)
        self.recent_limit_spin.setValue(s.max_recent_urls)

        self.default_dir_input.setText(s.default_output_dir)
        self.ask_dest_cb.setChecked(s.ask_destination_each_session)
        self.preserve_struct_cb.setChecked(s.preserve_folder_structure)
        self.empty_folders_cb.setChecked(s.create_empty_folders)
        cidx = self.conflict_combo.findData(s.conflict_policy)
        if cidx >= 0:
            self.conflict_combo.setCurrentIndex(cidx)
        self.cleanup_temp_cb.setChecked(s.cleanup_temp_on_cancel)
        self.open_on_done_cb.setChecked(s.open_output_on_complete)
        self.low_disk_spin.setValue(s.low_disk_space_warn_mb)

        self.parallel_cb.setChecked(s.parallel_enabled)
        self.workers_spin.setValue(s.max_workers)
        self.batch_cb.setChecked(s.batch_enabled)
        self.speed_limit_spin.setValue(s.speed_limit_mb_s)
        self.batch_span_spin.setValue(s.max_batch_span_mb)
        self.chunk_kb_spin.setValue(s.chunk_size_kb)
        self.retries_spin.setValue(s.max_retries)
        self.conn_timeout_spin.setValue(s.connect_timeout_s)
        self.read_timeout_spin.setValue(s.read_timeout_s)
        self.spool_mb_spin.setValue(s.batch_memory_limit_mb)

        self.max_member_spin.setValue(s.max_member_output_gb)
        self.max_total_spin.setValue(s.max_total_output_gb)
        self.max_ratio_spin.setValue(s.max_compression_ratio)
        self.verify_crc_cb.setChecked(s.verify_crc)
        self.max_sessions_spin.setValue(s.max_concurrent_sessions)
        self.validation_lbl.setText("")

    def save_settings(self) -> None:
        current = self.settings_service.get_settings()
        updated = AppSettings(
            theme=str(self.theme_combo.currentData()),
            restore_workspace=self.restore_ws_cb.isChecked(),
            notifications_enabled=self.notifications_cb.isChecked(),
            confirm_exit_active=self.confirm_exit_cb.isChecked(),
            max_recent_urls=self.recent_limit_spin.value(),
            default_output_dir=self.default_dir_input.text().strip(),
            ask_destination_each_session=self.ask_dest_cb.isChecked(),
            preserve_folder_structure=self.preserve_struct_cb.isChecked(),
            create_empty_folders=self.empty_folders_cb.isChecked(),
            conflict_policy=str(self.conflict_combo.currentData()),
            cleanup_temp_on_cancel=self.cleanup_temp_cb.isChecked(),
            open_output_on_complete=self.open_on_done_cb.isChecked(),
            low_disk_space_warn_mb=self.low_disk_spin.value(),
            parallel_enabled=self.parallel_cb.isChecked(),
            max_workers=self.workers_spin.value(),
            batch_enabled=self.batch_cb.isChecked(),
            max_batch_span_mb=self.batch_span_spin.value(),
            chunk_size_kb=self.chunk_kb_spin.value(),
            speed_limit_mb_s=self.speed_limit_spin.value(),
            max_retries=self.retries_spin.value(),
            connect_timeout_s=self.conn_timeout_spin.value(),
            read_timeout_s=self.read_timeout_spin.value(),
            batch_memory_limit_mb=self.spool_mb_spin.value(),
            max_member_output_gb=self.max_member_spin.value(),
            max_total_output_gb=self.max_total_spin.value(),
            max_compression_ratio=self.max_ratio_spin.value(),
            verify_crc=self.verify_crc_cb.isChecked(),
            max_concurrent_sessions=self.max_sessions_spin.value(),
            window_geometry_b64=current.window_geometry_b64,
            sidebar_width=current.sidebar_width,
            explorer_splitter_sizes=current.explorer_splitter_sizes,
            recent_urls=current.recent_urls,
        )
        errors = self.settings_service.update_settings(updated)
        if errors:
            self.validation_lbl.setText("; ".join(errors.values()))
            self.notify.emit("Settings validation failed. Check highlighted values.", "error")
            return
        self.validation_lbl.setText("Settings saved.")
        self.theme_requested.emit(updated.theme)
        self.notify.emit("Settings saved and applied.", "success")

    def reset_defaults(self) -> None:
        ans = QMessageBox.question(
            self,
            "Reset Settings",
            "Reset all preferences back to safe defaults?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        fresh = AppSettings()
        self.settings_service.update_settings(fresh)
        self.load_from_service()
        self.theme_requested.emit(fresh.theme)
        self.notify.emit("Settings reset to defaults.", "info")

    def _browse_default_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Choose Default Output Folder", self.default_dir_input.text())
        if chosen:
            self.default_dir_input.setText(chosen)

    def _clear_recent_urls(self) -> None:
        self.settings_service.clear_recent_urls()
        self.notify.emit("Cleared recent URL history.", "info")
