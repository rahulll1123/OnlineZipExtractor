"""Archive Explorer page: URL opening, 7-stage progress, tree+table browser, async preflight, attach-resume."""
from __future__ import annotations

import concurrent.futures
import os
from typing import Optional

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame,
    QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QMenu, QMessageBox, QPushButton, QSplitter, QTableView,
    QTextEdit, QToolButton, QTreeView, QVBoxLayout, QWidget,
)

from backend.errors import MappedError
from backend.security import validate_http_url
from backend.zip_reader import human_size
from models.archive import ArchiveModel
from models.entry import ArchiveEntryModel
from models.session import DownloadSessionRecord
from services.archive_service import ArchiveService
from services.download_service import DownloadService, PreflightResult, resolve_archive_destination
from services.history_service import HistoryService
from services.settings_service import SettingsService
from ui.delegates.status_delegate import StatusDelegate
from ui.dialogs.size_range_dialog import SizeRangeDialog
from ui.models.archive_table_model import ArchiveFilterProxyModel, ArchiveTableModel
from ui.models.archive_tree_model import ArchiveTreeModel
from ui.themes import LIGHT_TOKENS, ThemeTokens
from ui.themes.icons import get_themed_icon
from ui.widgets.loading_overlay import LoadingOverlay

_OPEN_STAGES = [
    ("validating_url", "1. Validating URL"),
    ("connecting", "2. Connecting"),
    ("checking_response", "3. Server Response"),
    ("checking_range", "4. Byte-Range Check"),
    ("reading_metadata", "5. Reading Metadata"),
    ("building_model", "6. Building Model"),
    ("ready", "7. Ready"),
]


class _WorkerBridge(QObject):
    stage_changed = Signal(str, str)
    opened = Signal(object)
    failed = Signal(object)
    preflight_done = Signal(object)


class ArchiveExplorerPage(QWidget):
    extraction_started = Signal(str)  # emits session_id
    archive_loaded = Signal(object)   # emits ArchiveModel
    notify = Signal(str, str)         # (message, level)

    def __init__(
        self,
        archive_service: ArchiveService,
        download_service: DownloadService,
        settings_service: SettingsService,
        history_service: Optional[HistoryService] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.archive_service = archive_service
        self.download_service = download_service
        self.settings_service = settings_service
        self.history_service = history_service
        self._current_archive: Optional[ArchiveModel] = None
        self._pending_attach_record: Optional[DownloadSessionRecord] = None
        self._matched_history_record: Optional[DownloadSessionRecord] = None
        self._tokens: ThemeTokens = LIGHT_TOKENS
        self._preflight_pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="Preflight")

        self._bridge = _WorkerBridge(self)
        self._bridge.stage_changed.connect(self._on_open_stage)
        self._bridge.opened.connect(self._on_archive_opened)
        self._bridge.failed.connect(self._on_archive_open_failed)
        self._bridge.preflight_done.connect(self._on_preflight_done)

        self._table_model = ArchiveTableModel(self)
        self._proxy_model = ArchiveFilterProxyModel(self)
        self._proxy_model.setSourceModel(self._table_model)
        self._tree_model = ArchiveTreeModel(self)
        self._status_delegate = StatusDelegate(self, self._tokens)

        self._build_ui()
        self._connect_signals()
        self.refresh_from_settings()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        # 1. URL Entry Card
        url_card = QFrame()
        url_card.setObjectName("Card")
        url_layout = QVBoxLayout(url_card)
        url_layout.setContentsMargins(10, 10, 10, 10)
        url_layout.setSpacing(6)

        url_row = QHBoxLayout()
        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText("Enter remote ZIP URL (https://example.com/archive.zip)…")
        self.url_input.setMinimumWidth(260)
        self.paste_btn = QPushButton("Paste")
        self.clear_btn = QPushButton("Clear")
        self.recent_combo = QComboBox()
        self.recent_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.recent_combo.setMinimumContentsLength(16)
        self.recent_combo.setMinimumWidth(160)
        self.recent_combo.setMaximumWidth(230)
        self.recent_combo.setMaxVisibleItems(10)
        self.open_btn = QPushButton("Open Archive")
        self.open_btn.setObjectName("PrimaryButton")

        url_row.addWidget(QLabel("Archive URL:"))
        url_row.addWidget(self.url_input, 2)
        url_row.addWidget(self.paste_btn)
        url_row.addWidget(self.clear_btn)
        url_row.addWidget(self.recent_combo)
        url_row.addWidget(self.open_btn)
        url_layout.addLayout(url_row)

        self.url_feedback = QLabel("")
        self.url_feedback.setObjectName("MutedLabel")
        self.url_feedback.setVisible(False)
        url_layout.addWidget(self.url_feedback)

        # Resume / Attach Banner when matching prior history exists
        self.attach_banner = QFrame()
        self.attach_banner.setObjectName("Card")
        att_layout = QHBoxLayout(self.attach_banner)
        att_layout.setContentsMargins(8, 6, 8, 6)
        self.attach_lbl = QLabel("")
        self.attach_lbl.setWordWrap(True)
        self.attach_btn = QPushButton("Attach Folder & Select Unfinished")
        self.attach_btn.setObjectName("PrimaryButton")
        attach_dismiss = QPushButton("Dismiss")
        attach_dismiss.clicked.connect(lambda: self.attach_banner.setVisible(False))
        att_layout.addWidget(self.attach_lbl, 1)
        att_layout.addWidget(self.attach_btn)
        att_layout.addWidget(attach_dismiss)
        self.attach_banner.setVisible(False)
        url_layout.addWidget(self.attach_banner)

        # Error card with expandable details
        self.error_panel = QFrame()
        self.error_panel.setObjectName("Card")
        err_layout = QVBoxLayout(self.error_panel)
        err_layout.setContentsMargins(8, 8, 8, 8)
        err_top = QHBoxLayout()
        self.error_title_lbl = QLabel("")
        self.error_title_lbl.setWordWrap(True)
        self.error_details_btn = QPushButton("Technical Details")
        self.error_details_btn.setCheckable(True)
        err_dismiss = QPushButton("Dismiss")
        err_dismiss.clicked.connect(lambda: self.error_panel.setVisible(False))
        err_top.addWidget(self.error_title_lbl, 1)
        err_top.addWidget(self.error_details_btn)
        err_top.addWidget(err_dismiss)
        err_layout.addLayout(err_top)
        self.error_detail_text = QTextEdit()
        self.error_detail_text.setReadOnly(True)
        self.error_detail_text.setMaximumHeight(90)
        self.error_detail_text.setVisible(False)
        self.error_details_btn.toggled.connect(self.error_detail_text.setVisible)
        err_layout.addWidget(self.error_detail_text)
        self.error_panel.setVisible(False)
        url_layout.addWidget(self.error_panel)

        root.addWidget(url_card)

        # 2. Archive Summary Strip (2 balanced rows, zero clipping)
        summary_card = QFrame()
        summary_card.setObjectName("Card")
        sum_grid = QGridLayout(summary_card)
        sum_grid.setContentsMargins(10, 6, 10, 6)
        sum_grid.setHorizontalSpacing(16)
        sum_grid.setVerticalSpacing(3)
        self.sum_name = QLabel("<b>No archive loaded</b>")
        self.sum_host = QLabel("Host: —")
        self.sum_size = QLabel("Size: Unknown")
        self.sum_counts = QLabel("Files: —")
        self.sum_zip64 = QLabel("ZIP64: Unknown")
        self.sum_parser = QLabel("Parser: —")
        self.sum_range = QLabel("Range: Unknown")
        self.sum_validated = QLabel("Validated: —")
        for lbl in (
            self.sum_name, self.sum_host, self.sum_size, self.sum_counts,
            self.sum_zip64, self.sum_parser, self.sum_range, self.sum_validated,
        ):
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        sum_grid.addWidget(self.sum_name, 0, 0)
        sum_grid.addWidget(self.sum_host, 0, 1)
        sum_grid.addWidget(self.sum_size, 0, 2)
        sum_grid.addWidget(self.sum_counts, 0, 3)
        sum_grid.addWidget(self.sum_zip64, 1, 0)
        sum_grid.addWidget(self.sum_parser, 1, 1)
        sum_grid.addWidget(self.sum_range, 1, 2)
        sum_grid.addWidget(self.sum_validated, 1, 3)
        sum_grid.setColumnStretch(0, 2)
        sum_grid.setColumnStretch(1, 2)
        sum_grid.setColumnStretch(2, 1)
        sum_grid.setColumnStretch(3, 1)
        root.addWidget(summary_card)

        # 3. Two-row Browser Toolbar (wide search bar + clean selection actions; columns via header right-click)
        filter_row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search filename or relative path…")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setMinimumWidth(260)
        self.ext_combo = QComboBox()
        self.ext_combo.setMaxVisibleItems(10)
        self.ext_combo.setMinimumWidth(110)
        self.ext_combo.addItem("All Types")
        self.selected_only_cb = QCheckBox("Show Selected Only")
        self.clear_folder_filter_btn = QPushButton("All Folders")
        self.clear_folder_filter_btn.setToolTip("Show files across the entire archive")
        self.details_toggle_btn = QPushButton("Details")
        self.details_toggle_btn.setCheckable(True)
        self.details_toggle_btn.setChecked(True)

        filter_row.addWidget(self.search_input, 3)
        filter_row.addWidget(self.ext_combo)
        filter_row.addWidget(self.selected_only_cb)
        filter_row.addWidget(self.clear_folder_filter_btn)
        filter_row.addWidget(self.details_toggle_btn)
        root.addLayout(filter_row)

        actions_row = QHBoxLayout()
        self.sel_visible_btn = QPushButton("Select Visible")
        self.sel_all_btn = QPushButton("Select All")
        self.sel_clear_btn = QPushButton("Clear")
        self.sel_invert_btn = QPushButton("Invert")

        self.more_sel_btn = QToolButton()
        self.more_sel_btn.setText("More Actions")
        self.more_sel_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.more_sel_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        more_menu = QMenu(self.more_sel_btn)
        more_menu.addAction("Select by Size Range…", self._select_by_size_range)
        more_menu.addAction("Select by File Type…", self._select_by_file_type)
        more_menu.addSeparator()
        more_menu.addAction("Copy Selected Entry Path", self._copy_focused_path)
        more_menu.addAction("Open Containing Folder in Tree", self._open_containing_folder)
        self.more_sel_btn.setMenu(more_menu)

        # Header right-click menu for Windows Explorer-style column toggling
        self._columns_menu = QMenu(self)
        self._column_actions: dict[int, QAction] = {}
        self._toggleable_columns = [
            (ArchiveTableModel.COL_SIZE, "Uncompressed"),
            (ArchiveTableModel.COL_CSIZE, "Compressed"),
            (ArchiveTableModel.COL_RATIO, "Ratio"),
            (ArchiveTableModel.COL_TYPE, "Type"),
            (ArchiveTableModel.COL_PATH, "Relative Path"),
            (ArchiveTableModel.COL_STATUS, "Status"),
        ]
        for col_idx, col_name in self._toggleable_columns:
            act = QAction(col_name, self._columns_menu)
            act.setCheckable(True)
            act.setChecked(True)
            act.toggled.connect(lambda checked, c=col_idx: self._on_column_toggled(c, checked))
            self._columns_menu.addAction(act)
            self._column_actions[col_idx] = act

        self.col_hint_lbl = QLabel("Tip: Right-click column headers to show/hide columns")
        self.col_hint_lbl.setObjectName("MutedLabel")

        actions_row.addWidget(self.sel_visible_btn)
        actions_row.addWidget(self.sel_all_btn)
        actions_row.addWidget(self.sel_clear_btn)
        actions_row.addWidget(self.sel_invert_btn)
        actions_row.addWidget(self.more_sel_btn)
        actions_row.addStretch()
        actions_row.addWidget(self.col_hint_lbl)
        root.addLayout(actions_row)

        # 4. Horizontal Splitter: Folder Tree | File Table | File Details
        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_splitter.setHandleWidth(5)

        self.tree_view = QTreeView()
        self.tree_view.setModel(self._tree_model)
        self.tree_view.setMinimumWidth(210)
        self.tree_view.setAlternatingRowColors(True)
        self.tree_view.setUniformRowHeights(True)
        self.tree_view.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.tree_view.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree_view.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tree_view.header().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)

        self.table_view = QTableView()
        self.table_view.setModel(self._proxy_model)
        self.table_view.setSortingEnabled(True)
        self.table_view.setAlternatingRowColors(True)
        self.table_view.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table_view.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.table_view.verticalHeader().setVisible(False)
        self.table_view.verticalHeader().setDefaultSectionSize(26)
        self.table_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table_view.setItemDelegateForColumn(ArchiveTableModel.COL_STATUS, self._status_delegate)

        hdr = self.table_view.horizontalHeader()
        hdr.setSectionsMovable(True)
        hdr.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        hdr.customContextMenuRequested.connect(self._on_header_context_menu)
        hdr.setSectionResizeMode(ArchiveTableModel.COL_CHECK, QHeaderView.ResizeMode.Fixed)
        self.table_view.setColumnWidth(ArchiveTableModel.COL_CHECK, 32)
        hdr.setSectionResizeMode(ArchiveTableModel.COL_NAME, QHeaderView.ResizeMode.Interactive)
        self.table_view.setColumnWidth(ArchiveTableModel.COL_NAME, 210)
        hdr.setSectionResizeMode(ArchiveTableModel.COL_PATH, QHeaderView.ResizeMode.Stretch)

        # Details Panel
        self.details_panel = QFrame()
        self.details_panel.setObjectName("Card")
        self.details_panel.setMinimumWidth(230)
        det_layout = QVBoxLayout(self.details_panel)
        det_layout.setContentsMargins(10, 10, 10, 10)
        det_title = QLabel("File Details")
        det_title.setObjectName("SectionTitle")
        det_layout.addWidget(det_title)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        self.det_path = QLabel("—")
        self.det_path.setWordWrap(True)
        self.det_name = QLabel("—")
        self.det_size = QLabel("—")
        self.det_csize = QLabel("—")
        self.det_crc = QLabel("—")
        self.det_method = QLabel("—")
        self.det_kind = QLabel("—")
        self.det_enc = QLabel("Unavailable")
        self.det_sel = QLabel("—")
        for lbl in (
            self.det_path, self.det_name, self.det_size, self.det_csize,
            self.det_crc, self.det_method, self.det_kind, self.det_enc, self.det_sel,
        ):
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("Path:", self.det_path)
        form.addRow("Name:", self.det_name)
        form.addRow("Uncompressed:", self.det_size)
        form.addRow("Compressed:", self.det_csize)
        form.addRow("CRC32:", self.det_crc)
        form.addRow("Compression:", self.det_method)
        form.addRow("Kind:", self.det_kind)
        form.addRow("Encrypted:", self.det_enc)
        form.addRow("Selection:", self.det_sel)
        det_layout.addLayout(form)

        self.adv_toggle = QPushButton("Advanced Metadata ▾")
        self.adv_toggle.setCheckable(True)
        det_layout.addWidget(self.adv_toggle)
        self.adv_box = QWidget()
        adv_form = QFormLayout(self.adv_box)
        self.det_offset = QLabel("—")
        self.det_span = QLabel("—")
        self.det_entry_id = QLabel("—")
        adv_form.addRow("Header offset:", self.det_offset)
        adv_form.addRow("Raw span:", self.det_span)
        adv_form.addRow("Entry ID:", self.det_entry_id)
        self.adv_box.setVisible(False)
        self.adv_toggle.toggled.connect(self.adv_box.setVisible)
        det_layout.addWidget(self.adv_box)
        det_layout.addStretch()

        self.main_splitter.addWidget(self.tree_view)
        self.main_splitter.addWidget(self.table_view)
        self.main_splitter.addWidget(self.details_panel)
        self.main_splitter.setStretchFactor(0, 2)
        self.main_splitter.setStretchFactor(1, 5)
        self.main_splitter.setStretchFactor(2, 2)
        root.addWidget(self.main_splitter, 1)

        # 5. Extraction Setup Panel (balanced 3-row layout — never clips at 1024px)
        extract_box = QGroupBox("Extraction Setup")
        ex_layout = QVBoxLayout(extract_box)
        ex_layout.setContentsMargins(10, 12, 10, 8)
        ex_layout.setSpacing(5)

        row1 = QHBoxLayout()
        row1.setSpacing(6)
        self.dest_input = QLineEdit()
        self.dest_browse_btn = QPushButton("Browse…")
        self.conflict_combo = QComboBox()
        self.conflict_combo.setMaxVisibleItems(10)
        self.conflict_combo.addItem("Ask before overwriting", "ask")
        self.conflict_combo.addItem("Skip existing files", "skip")
        self.conflict_combo.addItem("Rename new files", "rename")
        self.conflict_combo.addItem("Overwrite existing files", "overwrite")

        row1.addWidget(QLabel("Destination:"))
        row1.addWidget(self.dest_input, 1)
        row1.addWidget(self.dest_browse_btn)
        row1.addWidget(QLabel("Conflict policy:"))
        row1.addWidget(self.conflict_combo)
        ex_layout.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(12)
        self.use_subfolder_cb = QCheckBox("Archive name head folder")
        self.use_subfolder_cb.setToolTip("Extract inside a subfolder named after the ZIP archive (e.g. ArchiveName/)")
        self.preserve_struct_cb = QCheckBox("Preserve folders")
        self.empty_folders_cb = QCheckBox("Create empty folders")
        self.selection_summary_lbl = QLabel("Selected: 0 files (0.0 B)")

        row2.addWidget(self.use_subfolder_cb)
        row2.addWidget(self.preserve_struct_cb)
        row2.addWidget(self.empty_folders_cb)
        row2.addStretch()
        row2.addWidget(self.selection_summary_lbl)
        ex_layout.addLayout(row2)

        row3 = QHBoxLayout()
        row3.setSpacing(8)
        self.effective_dest_lbl = QLabel("")
        self.effective_dest_lbl.setObjectName("MutedLabel")
        self.preflight_lbl = QLabel("")
        self.preflight_lbl.setObjectName("MutedLabel")
        self.check_conflicts_btn = QPushButton("Check Conflicts")
        self.start_extract_btn = QPushButton("Start Extraction")
        self.start_extract_btn.setObjectName("PrimaryButton")
        self.start_extract_btn.setEnabled(False)

        row3.addWidget(self.effective_dest_lbl)
        row3.addWidget(self.preflight_lbl, 1)
        row3.addWidget(self.check_conflicts_btn)
        row3.addWidget(self.start_extract_btn)
        ex_layout.addLayout(row3)

        root.addWidget(extract_box)

        # Higher-Z circular loading overlay (zero layout shift)
        self._loading_overlay = LoadingOverlay(self, blur_target=self.main_splitter)

    def _connect_signals(self) -> None:
        self.paste_btn.clicked.connect(self._paste_url)
        self.clear_btn.clicked.connect(self._clear_url)
        self.open_btn.clicked.connect(self._open_clicked)
        self.url_input.returnPressed.connect(self._open_clicked)
        self.url_input.textChanged.connect(self._on_url_text_changed)
        self.recent_combo.activated.connect(self._on_recent_selected)
        self.attach_btn.clicked.connect(self._apply_matched_history_attachment)

        self.search_input.textChanged.connect(self._apply_filters)
        self.ext_combo.currentTextChanged.connect(self._apply_filters)
        self.selected_only_cb.toggled.connect(self._apply_filters)
        self.clear_folder_filter_btn.clicked.connect(lambda: self._set_folder_filter(""))

        self.sel_visible_btn.clicked.connect(self._select_visible)
        self.sel_all_btn.clicked.connect(self._select_all)
        self.sel_clear_btn.clicked.connect(self._clear_selection)
        self.sel_invert_btn.clicked.connect(self._invert_selection)
        self.details_toggle_btn.toggled.connect(self._on_details_toggled)

        self.tree_view.clicked.connect(self._on_tree_clicked)
        self._tree_model.folder_check_toggled.connect(self._on_tree_check_toggled)
        self._table_model.selection_changed.connect(self._on_model_selection_changed)
        self.table_view.selectionModel().currentRowChanged.connect(self._on_table_current_changed)
        self.table_view.customContextMenuRequested.connect(self._on_table_context_menu)

        self.dest_browse_btn.clicked.connect(self._browse_destination)
        self.check_conflicts_btn.clicked.connect(self._run_async_preflight)
        self.start_extract_btn.clicked.connect(self._start_extraction)
        self.dest_input.textChanged.connect(self._update_effective_dest_label)
        self.use_subfolder_cb.toggled.connect(self._update_effective_dest_label)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._status_delegate.set_tokens(tokens)
        self._loading_overlay.set_tokens(tokens)
        s = self.settings_service.get_settings()
        self._table_model.set_icon_appearance(s.icon_style, tokens.text_secondary)
        self._tree_model.set_icon_appearance(s.icon_style, tokens.text_secondary)

        c = tokens.text_primary
        self.paste_btn.setIcon(get_themed_icon("clipboard", c, 15))
        self.clear_btn.setIcon(get_themed_icon("x", c, 15))
        self.open_btn.setIcon(get_themed_icon("link", tokens.accent_text, 15))
        self.clear_folder_filter_btn.setIcon(get_themed_icon("folder", c, 15))
        self.details_toggle_btn.setIcon(get_themed_icon("panel-right", c, 15))
        self.sel_visible_btn.setIcon(get_themed_icon("check-square", c, 15))
        self.sel_all_btn.setIcon(get_themed_icon("check", c, 15))
        self.sel_clear_btn.setIcon(get_themed_icon("x", c, 15))
        self.sel_invert_btn.setIcon(get_themed_icon("invert", c, 15))
        self.dest_browse_btn.setIcon(get_themed_icon("folder-open", c, 15))
        self.check_conflicts_btn.setIcon(get_themed_icon("shield-check", c, 15))
        self.start_extract_btn.setIcon(get_themed_icon("download", tokens.accent_text, 15))
        self.table_view.viewport().update()

    def _on_details_toggled(self, visible: bool) -> None:
        self.details_panel.setVisible(visible)
        if visible:
            sizes = self.main_splitter.sizes()
            if len(sizes) == 3 and sizes[2] < 200:
                total = max(800, sum(sizes))
                t_w = sizes[0] if self.tree_view.isVisible() else 0
                d_w = 250
                self.main_splitter.setSizes([t_w, max(350, total - t_w - d_w), d_w])

    def _on_header_context_menu(self, pos) -> None:
        self._columns_menu.exec(self.table_view.horizontalHeader().mapToGlobal(pos))

    def _on_column_toggled(self, col_idx: int, visible: bool) -> None:
        self.table_view.setColumnHidden(col_idx, not visible)
        self._adjust_column_stretch()
        # Persist visible column names
        s = self.settings_service.get_settings()
        s.explorer_visible_columns = [
            name for idx, name in self._toggleable_columns
            if self._column_actions[idx].isChecked()
        ]
        self.settings_service.update_settings(s)

    def _apply_visible_columns(self, visible_names: list[str]) -> None:
        visible_set = set(visible_names)
        for col_idx, col_name in self._toggleable_columns:
            show = col_name in visible_set
            act = self._column_actions[col_idx]
            act.blockSignals(True)
            act.setChecked(show)
            act.blockSignals(False)
            self.table_view.setColumnHidden(col_idx, not show)
        self._adjust_column_stretch()

    def _adjust_column_stretch(self) -> None:
        hdr = self.table_view.horizontalHeader()
        if not self.table_view.isColumnHidden(ArchiveTableModel.COL_PATH):
            hdr.setSectionResizeMode(ArchiveTableModel.COL_NAME, QHeaderView.ResizeMode.Interactive)
            hdr.setSectionResizeMode(ArchiveTableModel.COL_PATH, QHeaderView.ResizeMode.Stretch)
        else:
            hdr.setSectionResizeMode(ArchiveTableModel.COL_NAME, QHeaderView.ResizeMode.Stretch)

    def refresh_from_settings(self) -> None:
        s = self.settings_service.get_settings()
        if not self.dest_input.text().strip():
            self.dest_input.setText(s.default_output_dir)
        idx = self.conflict_combo.findData(s.conflict_policy)
        if idx >= 0:
            self.conflict_combo.setCurrentIndex(idx)
        self.use_subfolder_cb.setChecked(s.use_archive_name_subfolder)
        self.preserve_struct_cb.setChecked(s.preserve_folder_structure)
        self.empty_folders_cb.setChecked(s.create_empty_folders)
        self.tree_view.setVisible(s.show_folder_tree)
        self._table_model.set_icon_appearance(s.icon_style, self._tokens.text_secondary)
        self._tree_model.set_icon_appearance(s.icon_style, self._tokens.text_secondary)
        self._apply_visible_columns(s.explorer_visible_columns)
        self._reload_recent_combo()
        self._update_effective_dest_label()

    def _reload_recent_combo(self) -> None:
        s = self.settings_service.get_settings()
        self.recent_combo.blockSignals(True)
        self.recent_combo.clear()
        self.recent_combo.addItem("Recent URLs…", None)
        for item in s.recent_urls:
            label = f"{item.get('display_name', '')} — {item.get('display_url', '')}"
            if len(label) > 80:
                label = label[:77] + "…"
            if item.get("requires_fresh_url") == "1":
                label += " (re-enter signed URL)"
            self.recent_combo.addItem(label, item)
        self.recent_combo.blockSignals(False)

    def set_url_and_open(self, url: str, attach_record: Optional[DownloadSessionRecord] = None) -> None:
        self._pending_attach_record = attach_record
        self.url_input.setText(url)
        self._open_clicked()

    def _on_recent_selected(self, idx: int) -> None:
        data = self.recent_combo.itemData(idx)
        if not isinstance(data, dict):
            return
        if data.get("requires_fresh_url") == "1" or not data.get("url"):
            self.notify.emit(
                "This recent link had credentials or signed parameters that were not stored. Paste a fresh URL.",
                "warning",
            )
            return
        self.url_input.setText(data["url"])

    def _paste_url(self) -> None:
        clip = QApplication.clipboard().text()
        if clip:
            self.url_input.setText(clip.strip())

    def _clear_url(self) -> None:
        self.url_input.clear()
        self.url_feedback.setVisible(False)

    def _open_clicked(self) -> None:
        url = self.url_input.text().strip()
        ok, norm, err = validate_http_url(url)
        if not ok:
            self.url_feedback.setText(err)
            self.url_feedback.setVisible(True)
            return
        self.error_panel.setVisible(False)
        self.attach_banner.setVisible(False)
        self.open_btn.setEnabled(False)
        self._loading_overlay.show_loading("1. Validating URL…")
        self.archive_service.open_archive(
            norm,
            on_stage=self._bridge.stage_changed.emit,
            on_success=self._bridge.opened.emit,
            on_error=self._bridge.failed.emit,
        )

    def _on_url_text_changed(self, text: str) -> None:
        if not text.strip():
            self.url_feedback.setVisible(False)
            return
        ok, _norm, err = validate_http_url(text)
        self.url_feedback.setVisible(not ok)
        self.url_feedback.setText(err if not ok else "")

    def _on_open_stage(self, stage_key: str, msg: str) -> None:
        stage_map = dict(_OPEN_STAGES)
        label = stage_map.get(stage_key, stage_key)
        self._loading_overlay.update_message(f"{label} — {msg}")

    def _on_archive_opened(self, archive: ArchiveModel) -> None:
        self._current_archive = archive
        self._loading_overlay.hide_loading()
        self.open_btn.setEnabled(True)
        self._reload_recent_combo()

        disp = archive.display_name if len(archive.display_name) <= 44 else archive.display_name[:41] + "…"
        self.sum_name.setText(f"<b>{disp}</b>")
        self.sum_name.setToolTip(archive.display_name)
        self.sum_host.setText(f"Host: {archive.host or '—'}")
        self.sum_host.setToolTip(archive.source_url_redacted)
        self.sum_size.setText(
            f"Size: {human_size(archive.archive_size) if archive.archive_size is not None else 'Unknown'}"
        )
        self.sum_counts.setText(
            f"Files: {archive.file_count:,} ({archive.folder_count:,} folders)"
        )
        z64 = "Yes" if archive.zip64 is True else ("No" if archive.zip64 is False else "Unknown")
        self.sum_zip64.setText(f"ZIP64: {z64}")
        self.sum_parser.setText(f"Parser: {archive.parser_strategy}")
        rng = (
            "Supported (206)" if archive.range_supported is True
            else ("Not supported" if archive.range_supported is False else "Unknown")
        )
        self.sum_range.setText(f"Range: {rng}")
        raw_t = archive.validated_at.split("T")[-1]
        clean_t = raw_t.split("+", 1)[0].split("-", 1)[0].rstrip("Z")
        self.sum_validated.setText(f"Validated: {clean_t}")
        self.sum_validated.setToolTip(archive.validated_at)

        self._table_model.set_entries(archive.entries)
        self._tree_model.set_entries(disp, archive.entries)
        self.tree_view.expandToDepth(0)

        # Populate extension filter ONLY with file types that actually exist in this archive (no folders)
        exts = sorted({e.extension for e in archive.entries if not e.is_dir and e.extension})
        self.ext_combo.blockSignals(True)
        self.ext_combo.clear()
        self.ext_combo.addItem("All Types")
        for ext in exts:
            self.ext_combo.addItem(ext)
        self.ext_combo.blockSignals(False)

        self._proxy_model.set_filters(search_text="", extension_filter="All Types", folder_prefix="", selected_only=False)
        self._update_effective_dest_label()
        self._on_model_selection_changed()

        # Check explicit history attach request or matching prior session
        if self._pending_attach_record is not None:
            rec = self._pending_attach_record
            self._pending_attach_record = None
            self._matched_history_record = rec
            self._apply_matched_history_attachment()
        elif self.history_service is not None:
            matches = self.history_service.find_matching_sessions(archive.identity, archive.display_name)
            incomplete = [m for m in matches if m.state != "completed" or m.failed_count > 0]
            if incomplete:
                self._matched_history_record = incomplete[0]
                rec = incomplete[0]
                self.attach_lbl.setText(
                    f"Matching prior session found ({rec.completed_count}/{rec.total_selected} completed) "
                    f"in <b>{rec.destination_dir}</b>."
                )
                self.attach_banner.setVisible(True)

        self.archive_loaded.emit(archive)
        if archive.warnings:
            self.notify.emit("; ".join(archive.warnings), "warning")
        else:
            self.notify.emit(f"Opened {disp} ({archive.file_count:,} files).", "success")

    def _apply_matched_history_attachment(self) -> None:
        rec = self._matched_history_record
        arc = self._current_archive
        if rec is None or arc is None:
            return
        self.attach_banner.setVisible(False)
        self.dest_input.setText(rec.destination_dir)
        # Re-select entries from that session (prioritizing unfinished/failed, or full set so verified files reuse)
        unfinished_ids = {
            eid for eid, f in rec.files.items()
            if f.status != "completed"
        }
        target_ids = unfinished_ids or set(rec.selected_entry_ids)
        valid_ids = {e.entry_id for e in arc.entries if not e.is_dir}
        to_select = target_ids & valid_ids
        if not to_select:
            # Fallback by path if entry_ids changed across re-pack
            unfinished_paths = {f.path for f in rec.files.values() if f.status != "completed"}
            to_select = {e.entry_id for e in arc.entries if not e.is_dir and e.filename in unfinished_paths}
        if to_select:
            self._bulk_set_checked_ids(to_select, "Attaching prior session selection…")
        self.notify.emit(
            f"Attached destination {rec.destination_dir} with {len(to_select):,} unfinished file(s) selected.",
            "info",
        )

    def _on_archive_open_failed(self, mapped: MappedError) -> None:
        self._loading_overlay.hide_loading()
        self.open_btn.setEnabled(True)
        self._pending_attach_record = None
        self.error_title_lbl.setText(f"<b>[{mapped.code}] {mapped.title}:</b> {mapped.message}")
        self.error_detail_text.setPlainText(mapped.detail or mapped.message)
        self.error_details_btn.setChecked(False)
        self.error_panel.setVisible(True)
        self.notify.emit(f"{mapped.title}: {mapped.message}", "error")

    def _apply_filters(self) -> None:
        self._proxy_model.set_filters(
            search_text=self.search_input.text(),
            extension_filter=self.ext_combo.currentText(),
            selected_only=self.selected_only_cb.isChecked(),
        )

    def _set_folder_filter(self, folder_path: str) -> None:
        self._proxy_model.set_filters(folder_prefix=folder_path)
        self.clear_folder_filter_btn.setText("All Folders" if not folder_path else f"Folder: {folder_path} (Clear)")

    def _on_tree_clicked(self, index) -> None:
        folder_path = index.data(ArchiveTreeModel.FOLDER_PATH_ROLE) or ""
        self._set_folder_filter(folder_path)

    def _on_tree_check_toggled(self, entry_ids: list[str], checked: bool) -> None:
        if len(entry_ids) > 300:
            self._run_with_busy_indicator(
                f"Updating selection for {len(entry_ids):,} file(s)…",
                lambda: self._table_model.set_entries_checked(entry_ids, checked),
            )
        else:
            self._table_model.set_entries_checked(entry_ids, checked)

    def _run_with_busy_indicator(self, label: str, fn) -> None:
        self._loading_overlay.show_loading(label)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        QApplication.processEvents()
        try:
            fn()
        finally:
            QApplication.restoreOverrideCursor()
            self._loading_overlay.hide_loading()
            QApplication.processEvents()

    def _bulk_set_checked_ids(self, ids: set[str], label: str) -> None:
        if len(ids) > 300 or self._table_model.rowCount() > 1000:
            self._run_with_busy_indicator(label, lambda: self._table_model.set_checked_ids(ids))
        else:
            self._table_model.set_checked_ids(ids)

    def _effective_destination_dir(self) -> str:
        raw = self.dest_input.text().strip()
        if not raw:
            return ""
        head = self._current_archive.head_folder_name if self._current_archive else ""
        return resolve_archive_destination(raw, head, self.use_subfolder_cb.isChecked())

    def _update_effective_dest_label(self) -> None:
        eff = self._effective_destination_dir()
        if eff and self._current_archive and self.use_subfolder_cb.isChecked():
            tail = os.path.basename(eff)
            short_tail = tail if len(tail) <= 28 else f"{tail[:16]}…{tail[-9:]}"
            self.effective_dest_lbl.setText(f"Output → …/{short_tail}")
            self.effective_dest_lbl.setToolTip(f"Effective output folder: {eff}")
        else:
            self.effective_dest_lbl.setText("")
            self.effective_dest_lbl.setToolTip(eff)

    def _on_model_selection_changed(self) -> None:
        # Fast O(N) in-memory updates ONLY (never touch disk on selection change!)
        checked = self._table_model.checked_ids()
        self._tree_model.sync_checked_ids(checked)
        selected_entries = self._table_model.checked_entries()
        file_entries = [e for e in selected_entries if not e.is_dir]
        total_bytes = sum(e.file_size for e in file_entries)
        self.selection_summary_lbl.setText(
            f"Selected: {len(file_entries):,} file(s) — {human_size(total_bytes)}"
        )
        self.start_extract_btn.setEnabled(bool(selected_entries) and self._current_archive is not None)
        if selected_entries:
            self.preflight_lbl.setText("Ready (click Check Conflicts to scan disk)")
        else:
            self.preflight_lbl.setText("")

    def _on_table_current_changed(self, current, _prev) -> None:
        if not current.isValid():
            return
        src = self._proxy_model.mapToSource(current)
        entry = self._table_model.entry_at(src.row())
        if entry is None:
            return
        self.det_path.setText(entry.filename)
        self.det_name.setText(entry.name)
        self.det_size.setText("—" if entry.is_dir else human_size(entry.file_size))
        self.det_csize.setText("—" if entry.is_dir else human_size(entry.compress_size))
        self.det_crc.setText(f"0x{entry.crc32:08X}")
        self.det_method.setText(entry.compress_method_name)
        self.det_kind.setText("Directory" if entry.is_dir else f"File ({entry.extension})")
        self.det_enc.setText(
            "Unavailable" if entry.is_encrypted is None else ("Yes" if entry.is_encrypted else "No")
        )
        self.det_sel.setText("Selected" if entry.entry_id in self._table_model.checked_ids() else "Not selected")
        self.det_offset.setText(f"{entry.header_offset:,}")
        self.det_span.setText(f"{entry.raw_span:,} bytes")
        self.det_entry_id.setText(entry.entry_id)

    def _visible_entry_ids(self) -> list[str]:
        ids: list[str] = []
        proxy = self._proxy_model
        model = self._table_model
        for row in range(proxy.rowCount()):
            src_row = proxy.mapToSource(proxy.index(row, 0)).row()
            entry = model.entry_at(src_row)
            if entry is not None:
                ids.append(entry.entry_id)
        return ids

    def _select_visible(self) -> None:
        def _do():
            ids = self._visible_entry_ids()
            self._table_model.set_entries_checked(ids, True)
        if self._proxy_model.rowCount() > 300:
            self._run_with_busy_indicator(f"Selecting {self._proxy_model.rowCount():,} visible file(s)…", _do)
        else:
            _do()

    def _select_all(self) -> None:
        if self._current_archive:
            file_ids = {e.entry_id for e in self._current_archive.entries if not e.is_dir}
            self._bulk_set_checked_ids(file_ids, f"Selecting all {len(file_ids):,} file(s)…")

    def _clear_selection(self) -> None:
        self._bulk_set_checked_ids(set(), "Clearing selection…")

    def _invert_selection(self) -> None:
        if not self._current_archive:
            return
        def _do():
            cur = self._table_model.checked_ids()
            visible = set(self._visible_entry_ids())
            new_checked = set(cur)
            for eid in visible:
                if eid in new_checked:
                    new_checked.remove(eid)
                else:
                    new_checked.add(eid)
            self._table_model.set_checked_ids(new_checked)
        if self._proxy_model.rowCount() > 300:
            self._run_with_busy_indicator("Inverting visible selection…", _do)
        else:
            _do()

    def _select_by_size_range(self) -> None:
        if not self._current_archive:
            return
        dlg = SizeRangeDialog(self)
        if dlg.exec():
            lo, hi = dlg.bounds_bytes()
            matching = [
                e.entry_id for e in self._current_archive.entries
                if not e.is_dir and e.file_size >= lo and (hi is None or e.file_size <= hi)
            ]
            if len(matching) > 300:
                self._run_with_busy_indicator(
                    f"Selecting {len(matching):,} matching file(s)…",
                    lambda: self._table_model.set_entries_checked(matching, True),
                )
            else:
                self._table_model.set_entries_checked(matching, True)

    def _select_by_file_type(self) -> None:
        if not self._current_archive:
            return
        exts = sorted({e.extension for e in self._current_archive.entries if not e.is_dir})
        if not exts:
            return
        choice, ok = QInputDialog.getItem(self, "Select by File Type", "Extension / Type:", exts, 0, False)
        if ok and choice:
            matching = [
                e.entry_id for e in self._current_archive.entries
                if not e.is_dir and e.extension == choice
            ]
            if len(matching) > 300:
                self._run_with_busy_indicator(
                    f"Selecting {len(matching):,} {choice} file(s)…",
                    lambda: self._table_model.set_entries_checked(matching, True),
                )
            else:
                self._table_model.set_entries_checked(matching, True)

    def _focused_entry(self) -> Optional[ArchiveEntryModel]:
        cur = self.table_view.currentIndex()
        if not cur.isValid():
            return None
        src = self._proxy_model.mapToSource(cur)
        return self._table_model.entry_at(src.row())

    def _copy_focused_path(self) -> None:
        entry = self._focused_entry()
        if entry:
            QApplication.clipboard().setText(entry.filename)
            self.notify.emit(f"Copied path: {entry.filename}", "info")

    def _open_containing_folder(self) -> None:
        entry = self._focused_entry()
        if not entry:
            return
        folder = entry.parent_dir
        idx = self._tree_model.index_for_path(folder)
        if idx.isValid():
            self.tree_view.setCurrentIndex(idx)
            self.tree_view.scrollTo(idx)
            self._set_folder_filter(folder)

    def _on_table_context_menu(self, pos) -> None:
        menu = QMenu(self)
        menu.addAction("Copy Path", self._copy_focused_path)
        menu.addAction("Open Containing Folder in Tree", self._open_containing_folder)
        menu.exec(self.table_view.viewport().mapToGlobal(pos))

    def _browse_destination(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Select Destination Folder", self.dest_input.text())
        if chosen:
            self.dest_input.setText(chosen)

    def _run_async_preflight(self) -> None:
        if self._current_archive is None:
            return
        selected = self._table_model.checked_entries()
        if not selected:
            self.preflight_lbl.setText("")
            return
        arc = self._current_archive
        dest = self._effective_destination_dir()
        preserve = self.preserve_struct_cb.isChecked()
        empty_dirs = self.empty_folders_cb.isChecked()
        self.preflight_lbl.setText(f"Checking conflicts for {len(selected):,} file(s)…")
        self.check_conflicts_btn.setEnabled(False)

        def _work():
            res = self.download_service.check_preflight(
                arc, selected, dest,
                preserve_structure=preserve,
                create_empty_folders=empty_dirs,
            )
            self._bridge.preflight_done.emit(res)

        self._preflight_pool.submit(_work)

    def _on_preflight_done(self, res: PreflightResult) -> None:
        self.check_conflicts_btn.setEnabled(True)
        parts: list[str] = []
        if res.errors:
            parts.append(f"Blocked: {res.errors[0]}")
        if res.destination_conflicts:
            parts.append(f"{len(res.destination_conflicts):,} existing destination conflict(s)")
        if res.duplicate_collisions:
            parts.append(f"{len(res.duplicate_collisions):,} duplicate path collision(s)")
        if res.warnings:
            parts.append(res.warnings[0])
        self.preflight_lbl.setText(" | ".join(parts) if parts else "No destination conflicts found")

    def _start_extraction(self) -> None:
        if self._current_archive is None:
            return
        selected = self._table_model.checked_entries()
        if not selected:
            return
        # If create_empty_folders is checked, include directory entries belonging to selected folders or all dirs
        if self.empty_folders_cb.isChecked():
            selected_ids = {e.entry_id for e in selected}
            selected_dirs = [e for e in self._current_archive.entries if e.is_dir and e.entry_id not in selected_ids]
            selected = list(selected) + selected_dirs

        s = self.settings_service.get_settings()
        base_dest = self.dest_input.text().strip()
        if s.ask_destination_each_session or not base_dest:
            chosen = QFileDialog.getExistingDirectory(self, "Confirm Extraction Destination", base_dest or s.default_output_dir)
            if not chosen:
                return
            base_dest = chosen
            self.dest_input.setText(base_dest)

        dest = resolve_archive_destination(
            base_dest,
            self._current_archive.head_folder_name,
            self.use_subfolder_cb.isChecked(),
        )

        preserve = self.preserve_struct_cb.isChecked()
        empty_dirs = self.empty_folders_cb.isChecked()
        policy = str(self.conflict_combo.currentData() or "ask")

        res_box: dict[str, PreflightResult] = {}
        self._run_with_busy_indicator(
            f"Checking destination & preparing {len(selected):,} item(s)…",
            lambda: res_box.__setitem__(
                "res",
                self.download_service.check_preflight(
                    self._current_archive, selected, dest,
                    preserve_structure=preserve, create_empty_folders=empty_dirs,
                ),
            ),
        )
        res = res_box["res"]
        if not res.ok:
            QMessageBox.warning(self, "Cannot Start Extraction", "\n".join(res.errors))
            return

        if res.destination_conflicts or res.duplicate_collisions or res.warnings:
            summary_lines = []
            if res.destination_conflicts:
                summary_lines.append(
                    f"• {len(res.destination_conflicts):,} file(s) already exist at destination (Policy: {policy})."
                )
            if res.duplicate_collisions:
                summary_lines.append(
                    f"• {len(res.duplicate_collisions):,} selected entry(ies) map to the same output path."
                )
            for w in res.warnings:
                summary_lines.append(f"• {w}")
            summary_lines.append(f"\nDestination: {dest}\nProceed with extraction?")
            ans = QMessageBox.question(
                self,
                "Confirm Extraction",
                "\n".join(summary_lines),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return

        rec_url = ""
        for item in s.recent_urls:
            if item.get("display_url") == self._current_archive.source_url_redacted and item.get("url"):
                rec_url = item["url"]
                break

        try:
            session = self.download_service.create_session(
                self._current_archive,
                [e.entry_id for e in selected],
                dest,
                conflict_policy=policy,
                preserve_folder_structure=preserve,
                create_empty_folders=empty_dirs,
                recoverable_url=rec_url,
            )
            self.download_service.start_session(session.session_id)
            self.extraction_started.emit(session.session_id)
        except Exception as exc:
            QMessageBox.critical(self, "Extraction Error", str(exc))
