"""Diagnostics & Logs page with redacted report export."""
from __future__ import annotations

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFormLayout, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
    QSplitter, QTextEdit, QVBoxLayout, QWidget,
)

from backend.logger import LogRecordEntry, get_log_buffer
from backend.zip_reader import human_size
from services.diagnostics_service import DiagnosticsService
from ui.themes import ThemeTokens
from ui.themes.icons import get_themed_icon


class _LogBridge(QObject):
    entry_added = Signal(object)


class DiagnosticsPage(QWidget):
    notify = Signal(str, str)

    def __init__(self, diagnostics_service: DiagnosticsService, parent=None) -> None:
        super().__init__(parent)
        self.diagnostics_service = diagnostics_service
        self._selected_session_id = ""
        self._bridge = _LogBridge(self)
        self._bridge.entry_added.connect(self._on_new_log_entry)
        self._build_ui()
        get_log_buffer().add_listener(self._bridge.entry_added.emit)
        self.refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        top_bar = QHBoxLayout()
        self.refresh_btn = QPushButton("Refresh Diagnostics")
        self.export_btn = QPushButton("Export Redacted Report…")
        self.export_btn.setObjectName("PrimaryButton")
        top_bar.addWidget(QLabel("System, Connection, Archive & Extraction Diagnostics"))
        top_bar.addStretch()
        top_bar.addWidget(self.refresh_btn)
        top_bar.addWidget(self.export_btn)
        root.addLayout(top_bar)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setHandleWidth(5)

        # Top cards container
        cards_widget = QWidget()
        cards_row = QHBoxLayout(cards_widget)
        cards_row.setContentsMargins(0, 0, 0, 0)

        # Connection card
        conn_box = QGroupBox("Connection")
        conn_form = QFormLayout(conn_box)
        self.c_host = QLabel("—")
        self.c_status = QLabel("—")
        self.c_range = QLabel("—")
        self.c_latency = QLabel("—")
        self.c_etag = QLabel("—")
        conn_form.addRow("Host:", self.c_host)
        conn_form.addRow("HTTP Status:", self.c_status)
        conn_form.addRow("Range Support:", self.c_range)
        conn_form.addRow("Latency:", self.c_latency)
        conn_form.addRow("ETag:", self.c_etag)

        # Archive card
        arc_box = QGroupBox("Archive")
        arc_form = QFormLayout(arc_box)
        self.a_name = QLabel("—")
        self.a_parser = QLabel("—")
        self.a_zip64 = QLabel("—")
        self.a_cd = QLabel("—")
        self.a_fp = QLabel("—")
        arc_form.addRow("Archive:", self.a_name)
        arc_form.addRow("Parser:", self.a_parser)
        arc_form.addRow("ZIP64:", self.a_zip64)
        arc_form.addRow("CD Offset/Size:", self.a_cd)
        arc_form.addRow("Fingerprint:", self.a_fp)

        # Extraction + Bus card
        ext_box = QGroupBox("Extraction & Event Pipeline")
        ext_form = QFormLayout(ext_box)
        self.e_session = QLabel("—")
        self.e_workers = QLabel("—")
        self.e_counts = QLabel("—")
        self.e_bytes = QLabel("—")
        self.e_bus = QLabel("—")
        ext_form.addRow("Session / State:", self.e_session)
        ext_form.addRow("Workers / Policy:", self.e_workers)
        ext_form.addRow("Done / Failed:", self.e_counts)
        ext_form.addRow("Net / Output:", self.e_bytes)
        ext_form.addRow("Event Queue:", self.e_bus)

        cards_row.addWidget(conn_box, 1)
        cards_row.addWidget(arc_box, 1)
        cards_row.addWidget(ext_box, 1)
        splitter.addWidget(cards_widget)

        # Logs section
        logs_box = QGroupBox("Redacted Event & Application Logs")
        logs_layout = QVBoxLayout(logs_box)
        filter_row = QHBoxLayout()
        self.log_level_combo = QComboBox()
        self.log_level_combo.setMaxVisibleItems(10)
        self.log_level_combo.addItems(["ALL", "INFO", "WARNING", "ERROR"])
        self.log_search = QLineEdit()
        self.log_search.setPlaceholderText("Filter logs…")
        self.copy_logs_btn = QPushButton("Copy Logs")
        self.clear_logs_btn = QPushButton("Clear Buffer")
        filter_row.addWidget(QLabel("Level:"))
        filter_row.addWidget(self.log_level_combo)
        filter_row.addWidget(self.log_search, 1)
        filter_row.addWidget(self.copy_logs_btn)
        filter_row.addWidget(self.clear_logs_btn)
        logs_layout.addLayout(filter_row)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(3000)
        logs_layout.addWidget(self.log_view, 1)
        splitter.addWidget(logs_box)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)
        root.addWidget(splitter, 1)

        self.refresh_btn.clicked.connect(self.refresh)
        self.export_btn.clicked.connect(self._export_report)
        self.log_level_combo.currentTextChanged.connect(self._reload_logs)
        self.log_search.textChanged.connect(self._reload_logs)
        self.copy_logs_btn.clicked.connect(self._copy_logs)
        self.clear_logs_btn.clicked.connect(self._clear_logs)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        c = tokens.text_primary
        self.refresh_btn.setIcon(get_themed_icon("refresh", c, 15))
        self.export_btn.setIcon(get_themed_icon("save", tokens.accent_text, 15))
        self.copy_logs_btn.setIcon(get_themed_icon("copy", c, 15))
        self.clear_logs_btn.setIcon(get_themed_icon("trash", c, 15))

    def set_session_filter(self, session_id: str) -> None:
        self._selected_session_id = session_id
        self.refresh()

    def refresh(self) -> None:
        rep = self.diagnostics_service.get_report(self._selected_session_id)
        c = rep["connection"]
        self.c_host.setText(str(c["host"]))
        self.c_status.setText(str(c["http_status"]))
        self.c_range.setText(str(c["range_supported"]))
        self.c_latency.setText(str(c["latency_ms"]))
        self.c_etag.setText(str(c["etag"]))

        a = rep["archive"]
        self.a_name.setText(str(a["display_name"]))
        self.a_parser.setText(str(a["parser_strategy"]))
        self.a_zip64.setText(str(a["zip64"]))
        self.a_cd.setText(f"{a['cd_offset']} / {a['cd_size']}")
        self.a_fp.setText(str(a["cd_fingerprint"]))

        e = rep["extraction"]
        self.e_session.setText(f"{e['session_id']} ({e['state']})")
        self.e_workers.setText(f"{e['workers']} workers | policy: {e['conflict_policy']}")
        self.e_counts.setText(f"{e['completed_count']} done / {e['failed_count']} failed / {e['skipped_count']} skipped")
        self.e_bytes.setText(
            f"{human_size(e['network_bytes_received'])} net / {human_size(e['completed_output_bytes'])} out"
        )
        b = rep["event_bus"]
        self.e_bus.setText(
            f"pub={b['total_published']} coal={b['coalesced_progress_count']} "
            f"max_q={b['max_queue_depth']} flush={b['last_flush_duration_ms']}ms"
        )
        self._reload_logs()

    def _matches_filter(self, rec: LogRecordEntry) -> bool:
        lvl = self.log_level_combo.currentText()
        if lvl != "ALL" and rec.level != lvl:
            return False
        q = self.log_search.text().strip().lower()
        if q and q not in rec.message.lower() and q not in rec.error_code.lower():
            return False
        return True

    def _format_entry(self, rec: LogRecordEntry) -> str:
        code = f" [{rec.error_code}]" if rec.error_code else ""
        return f"{rec.timestamp} [{rec.level}]{code} {rec.message}"

    def _reload_logs(self) -> None:
        lines = [self._format_entry(r) for r in get_log_buffer().get_records() if self._matches_filter(r)]
        self.log_view.setPlainText("\n".join(lines))

    def _on_new_log_entry(self, rec: LogRecordEntry) -> None:
        if self._matches_filter(rec):
            self.log_view.appendPlainText(self._format_entry(rec))

    def _copy_logs(self) -> None:
        QApplication.clipboard().setText(self.log_view.toPlainText())
        self.notify.emit("Copied logs to clipboard.", "info")

    def _clear_logs(self) -> None:
        get_log_buffer().clear()
        self.log_view.clear()

    def _export_report(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Redacted Diagnostic Report",
            "zipopener-diagnostics.json",
            "JSON Files (*.json)",
        )
        if not path:
            return
        self.diagnostics_service.export_report(path, self._selected_session_id)
        self.notify.emit(f"Exported redacted diagnostic report to {path}", "success")
