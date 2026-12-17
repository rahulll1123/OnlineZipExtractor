"""QAbstractTableModel and QSortFilterProxyModel for remote ZIP entries."""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QStyle

from backend.zip_reader import human_size
from models.entry import ArchiveEntryModel
from ui.themes.icons import get_themed_icon, icon_name_for_extension


class ExtensionIconCache:
    """Cached icons per file extension supporting theme_svg and system_native modes."""

    def __init__(self) -> None:
        self._cache: dict[tuple[str, str, str], QIcon] = {}
        self._icon_style: str = "theme_svg"
        self._color_hex: str = "#94A3B8"

    def configure(self, icon_style: str, color_hex: str) -> None:
        if icon_style != self._icon_style or color_hex.lower() != self._color_hex.lower():
            self._icon_style = icon_style
            self._color_hex = color_hex
            self._cache.clear()

    def get(self, ext: str, is_dir: bool) -> QIcon:
        key = (self._icon_style, self._color_hex, "__DIR__" if is_dir else ext.upper())
        icon = self._cache.get(key)
        if icon is not None:
            return icon
        if self._icon_style == "theme_svg":
            svg_name = icon_name_for_extension(ext, is_dir)
            icon = get_themed_icon(svg_name, self._color_hex, 16)
        else:
            app = QApplication.instance()
            if app is not None:
                style = app.style()
                std = QStyle.StandardPixmap.SP_DirIcon if is_dir else QStyle.StandardPixmap.SP_FileIcon
                icon = style.standardIcon(std)
            else:
                icon = QIcon()
        self._cache[key] = icon
        return icon


class ArchiveTableModel(QAbstractTableModel):
    COLUMNS = (
        "",
        "Name",
        "Uncompressed",
        "Compressed",
        "Ratio",
        "Type",
        "Relative Path",
        "Status",
    )

    COL_CHECK = 0
    COL_NAME = 1
    COL_SIZE = 2
    COL_CSIZE = 3
    COL_RATIO = 4
    COL_TYPE = 5
    COL_PATH = 6
    COL_STATUS = 7

    ENTRY_ID_ROLE = Qt.ItemDataRole.UserRole + 10
    SORT_VALUE_ROLE = Qt.ItemDataRole.UserRole + 11

    selection_changed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._entries: list[ArchiveEntryModel] = []
        self._id_to_row: dict[str, int] = {}
        self._checked_ids: set[str] = set()
        self._icon_cache = ExtensionIconCache()

    def set_icon_appearance(self, icon_style: str, color_hex: str) -> None:
        self._icon_cache.configure(icon_style, color_hex)
        if self._entries:
            self.dataChanged.emit(
                self.index(0, self.COL_NAME),
                self.index(len(self._entries) - 1, self.COL_NAME),
                [Qt.ItemDataRole.DecorationRole],
            )

    def set_entries(self, entries: list[ArchiveEntryModel]) -> None:
        self.beginResetModel()
        self._entries = list(entries)
        self._id_to_row = {e.entry_id: idx for idx, e in enumerate(self._entries)}
        self._checked_ids = {e.entry_id for e in self._entries if e.checked}
        self.endResetModel()
        self.selection_changed.emit()

    def entry_at(self, row: int) -> Optional[ArchiveEntryModel]:
        if 0 <= row < len(self._entries):
            return self._entries[row]
        return None

    def row_for_entry_id(self, entry_id: str) -> int:
        return self._id_to_row.get(entry_id, -1)

    def checked_ids(self) -> set[str]:
        return set(self._checked_ids)

    def checked_entries(self) -> list[ArchiveEntryModel]:
        return [e for e in self._entries if e.entry_id in self._checked_ids]

    def set_checked_ids(self, ids: set[str]) -> None:
        changed_rows: list[int] = []
        for idx, entry in enumerate(self._entries):
            should = entry.entry_id in ids
            if entry.checked != should:
                entry.checked = should
                changed_rows.append(idx)
        self._checked_ids = {e.entry_id for e in self._entries if e.checked}
        if changed_rows:
            top = self.index(min(changed_rows), self.COL_CHECK)
            bot = self.index(max(changed_rows), self.COL_CHECK)
            self.dataChanged.emit(top, bot, [Qt.ItemDataRole.CheckStateRole])
        self.selection_changed.emit()

    def set_entries_checked(self, entry_ids: list[str], checked: bool) -> None:
        target = set(entry_ids)
        changed_rows: list[int] = []
        for eid in target:
            row = self._id_to_row.get(eid)
            if row is not None:
                entry = self._entries[row]
                if entry.checked != checked:
                    entry.checked = checked
                    if checked:
                        self._checked_ids.add(eid)
                    else:
                        self._checked_ids.discard(eid)
                    changed_rows.append(row)
        if changed_rows:
            top = self.index(min(changed_rows), self.COL_CHECK)
            bot = self.index(max(changed_rows), self.COL_CHECK)
            self.dataChanged.emit(top, bot, [Qt.ItemDataRole.CheckStateRole])
        self.selection_changed.emit()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._entries)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.COLUMNS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.COLUMNS[section]
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlags:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.column() == self.COL_CHECK:
            return base | Qt.ItemFlag.ItemIsUserCheckable
        return base

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        entry = self._entries[index.row()]
        col = index.column()

        if role == self.ENTRY_ID_ROLE:
            return entry.entry_id

        if role == Qt.ItemDataRole.CheckStateRole and col == self.COL_CHECK:
            return Qt.CheckState.Checked if entry.entry_id in self._checked_ids else Qt.CheckState.Unchecked

        if role == Qt.ItemDataRole.DecorationRole and col == self.COL_NAME:
            return self._icon_cache.get(entry.extension, entry.is_dir)

        if role == self.SORT_VALUE_ROLE:
            if col == self.COL_CHECK:
                return 1 if entry.entry_id in self._checked_ids else 0
            if col == self.COL_NAME:
                return (0 if entry.is_dir else 1, entry.name.lower())
            if col == self.COL_SIZE:
                return -1 if entry.file_size is None else entry.file_size
            if col == self.COL_CSIZE:
                return -1 if entry.compress_size is None else entry.compress_size
            if col == self.COL_RATIO:
                return -9999.0 if entry.compression_ratio is None else entry.compression_ratio
            if col == self.COL_TYPE:
                return entry.extension.lower()
            if col == self.COL_PATH:
                return entry.filename.lower()
            if col == self.COL_STATUS:
                return "Encrypted" if entry.is_encrypted else entry.status

        if role == Qt.ItemDataRole.TextAlignmentRole:
            if col in (self.COL_SIZE, self.COL_CSIZE, self.COL_RATIO):
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if col == self.COL_CHECK:
                return int(Qt.AlignmentFlag.AlignCenter)

        if role == Qt.ItemDataRole.DisplayRole:
            if col == self.COL_CHECK:
                return ""
            if col == self.COL_NAME:
                return entry.name
            if col == self.COL_SIZE:
                return "—" if entry.is_dir else (human_size(entry.file_size) if entry.file_size is not None else "Unknown")
            if col == self.COL_CSIZE:
                return "—" if entry.is_dir else (human_size(entry.compress_size) if entry.compress_size is not None else "Unknown")
            if col == self.COL_RATIO:
                return f"{entry.compression_ratio:.1f}%" if entry.compression_ratio is not None else "—"
            if col == self.COL_TYPE:
                return entry.extension
            if col == self.COL_PATH:
                return entry.filename
            if col == self.COL_STATUS:
                return "Encrypted" if entry.is_encrypted else entry.status

        if role == Qt.ItemDataRole.ToolTipRole:
            return entry.filename

        return None

    def setData(self, index: QModelIndex, value, role: int = Qt.ItemDataRole.EditRole) -> bool:
        if not index.isValid() or index.column() != self.COL_CHECK or role != Qt.ItemDataRole.CheckStateRole:
            return False
        entry = self._entries[index.row()]
        checked = Qt.CheckState(value) == Qt.CheckState.Checked
        if entry.checked == checked:
            return False
        entry.checked = checked
        if checked:
            self._checked_ids.add(entry.entry_id)
        else:
            self._checked_ids.discard(entry.entry_id)
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
        self.selection_changed.emit()
        return True


class ArchiveFilterProxyModel(QSortFilterProxyModel):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._search_text = ""
        self._extension_filter = ""
        self._folder_prefix = ""
        self._selected_only = False
        self._show_folders = False  # File table shows files only by default; folders live in the tree
        self.setSortRole(ArchiveTableModel.SORT_VALUE_ROLE)

    def set_filters(
        self,
        *,
        search_text: Optional[str] = None,
        extension_filter: Optional[str] = None,
        folder_prefix: Optional[str] = None,
        selected_only: Optional[bool] = None,
        show_folders: Optional[bool] = None,
    ) -> None:
        if search_text is not None:
            self._search_text = search_text.strip().lower()
        if extension_filter is not None:
            self._extension_filter = "" if extension_filter == "All Types" else extension_filter.strip().upper()
        if folder_prefix is not None:
            self._folder_prefix = folder_prefix.strip().replace("\\", "/").strip("/")
        if selected_only is not None:
            self._selected_only = selected_only
        if show_folders is not None:
            self._show_folders = show_folders
        if hasattr(self, "beginFilterChange"):
            self.beginFilterChange()
            self.endFilterChange()
        else:
            self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        model: ArchiveTableModel = self.sourceModel()  # type: ignore[assignment]
        entry = model.entry_at(source_row)
        if entry is None:
            return False
        if not self._show_folders and entry.is_dir:
            return False
        if self._selected_only and not entry.checked:
            return False
        if self._extension_filter and entry.extension.upper() != self._extension_filter:
            return False
        if self._folder_prefix:
            norm = entry.filename.replace("\\", "/").rstrip("/")
            if norm != self._folder_prefix and not norm.startswith(self._folder_prefix + "/"):
                return False
        if self._search_text and self._search_text not in entry.filename.lower():
            return False
        return True

    def lessThan(self, source_left: QModelIndex, source_right: QModelIndex) -> bool:
        lv = source_left.data(ArchiveTableModel.SORT_VALUE_ROLE)
        rv = source_right.data(ArchiveTableModel.SORT_VALUE_ROLE)
        if lv is None or rv is None:
            return super().lessThan(source_left, source_right)
        try:
            return lv < rv
        except TypeError:
            return str(lv) < str(rv)
