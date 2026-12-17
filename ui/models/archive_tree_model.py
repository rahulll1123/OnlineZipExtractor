"""QAbstractItemModel for archive folder tree with O(N) cached partial-selection check states."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from PySide6.QtCore import QAbstractItemModel, QModelIndex, Qt, Signal
from PySide6.QtWidgets import QApplication, QStyle

from backend.zip_reader import human_size
from models.entry import ArchiveEntryModel
from ui.themes.icons import get_themed_icon


@dataclass
class FolderTreeNode:
    name: str
    path: str
    parent: Optional["FolderTreeNode"] = None
    row_in_parent: int = 0
    children: list["FolderTreeNode"] = field(default_factory=list)
    children_map: dict[str, "FolderTreeNode"] = field(default_factory=dict)
    direct_entry_ids: list[str] = field(default_factory=list)
    descendant_entry_ids: list[str] = field(default_factory=list)
    file_count: int = 0
    total_size: int = 0
    cached_check_state: Qt.CheckState = Qt.CheckState.Unchecked


class ArchiveTreeModel(QAbstractItemModel):
    COLUMNS = ("Folder", "Files", "Size")
    FOLDER_PATH_ROLE = Qt.ItemDataRole.UserRole + 20

    folder_check_toggled = Signal(list, bool)  # (entry_ids, checked)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._root = FolderTreeNode(name="Archive", path="")
        self._checked_ids: set[str] = set()
        self._path_to_node: dict[str, FolderTreeNode] = {"": self._root}
        self._all_nodes: list[FolderTreeNode] = [self._root]
        self._folder_icon = None
        self._icon_style = "theme_svg"
        self._color_hex = "#94A3B8"

    def set_icon_appearance(self, icon_style: str, color_hex: str) -> None:
        if icon_style != self._icon_style or color_hex.lower() != self._color_hex.lower():
            self._icon_style = icon_style
            self._color_hex = color_hex
            self._folder_icon = None
            if self._root.children or self._root.descendant_entry_ids:
                self.dataChanged.emit(self.index(0, 0), self.index(0, 0), [Qt.ItemDataRole.DecorationRole])
                for node in self._all_nodes:
                    if node.children:
                        p_idx = self.createIndex(node.row_in_parent, 0, node)
                        self.dataChanged.emit(
                            self.index(0, 0, p_idx),
                            self.index(len(node.children) - 1, 0, p_idx),
                            [Qt.ItemDataRole.DecorationRole],
                        )

    def _get_folder_icon(self):
        if self._folder_icon is None:
            if self._icon_style == "theme_svg":
                self._folder_icon = get_themed_icon("folder", self._color_hex, 16)
            else:
                app = QApplication.instance()
                if app is not None:
                    self._folder_icon = app.style().standardIcon(QStyle.StandardPixmap.SP_DirIcon)
        return self._folder_icon

    def set_entries(self, archive_name: str, entries: list[ArchiveEntryModel]) -> None:
        self.beginResetModel()
        self._root = FolderTreeNode(name=archive_name or "Archive", path="")
        self._path_to_node = {"": self._root}
        self._checked_ids = {e.entry_id for e in entries if e.checked and not e.is_dir}

        for entry in entries:
            clean = entry.filename.replace("\\", "/").rstrip("/")
            if not clean:
                continue
            parts = [p for p in clean.split("/") if p]
            if not parts:
                continue
            folder_parts = parts if entry.is_dir else parts[:-1]
            node = self._root
            if not entry.is_dir:
                self._root.descendant_entry_ids.append(entry.entry_id)
                self._root.file_count += 1
                self._root.total_size += entry.file_size
            for idx, part in enumerate(folder_parts):
                sub_path = "/".join(folder_parts[: idx + 1])
                child = node.children_map.get(part)
                if child is None:
                    child = FolderTreeNode(
                        name=part,
                        path=sub_path,
                        parent=node,
                        row_in_parent=len(node.children),
                    )
                    node.children_map[part] = child
                    node.children.append(child)
                    self._path_to_node[sub_path] = child
                if not entry.is_dir:
                    child.descendant_entry_ids.append(entry.entry_id)
                    child.file_count += 1
                    child.total_size += entry.file_size
                node = child
            if not entry.is_dir:
                node.direct_entry_ids.append(entry.entry_id)

        # Sort children alphabetically and build bottom-up traversal list
        ordered: list[FolderTreeNode] = []
        stack = [self._root]
        while stack:
            cur = stack.pop()
            ordered.append(cur)
            if cur.children:
                cur.children.sort(key=lambda n: n.name.lower())
                for i, c in enumerate(cur.children):
                    c.row_in_parent = i
                stack.extend(cur.children)
        self._all_nodes = ordered
        self._recompute_cached_states()
        self.endResetModel()

    def _recompute_cached_states(self) -> None:
        """O(total_files + total_folders) bottom-up check-state refresh."""
        checked = self._checked_ids
        # Reverse pre-order guarantees children are evaluated before parents
        counts: dict[int, tuple[int, int]] = {}  # id(node) -> (checked_cnt, total_cnt)
        for node in reversed(self._all_nodes):
            c_cnt = sum(1 for eid in node.direct_entry_ids if eid in checked)
            t_cnt = len(node.direct_entry_ids)
            for child in node.children:
                cc, ct = counts[id(child)]
                c_cnt += cc
                t_cnt += ct
            counts[id(node)] = (c_cnt, t_cnt)
            if t_cnt == 0 or c_cnt == 0:
                node.cached_check_state = Qt.CheckState.Unchecked
            elif c_cnt == t_cnt:
                node.cached_check_state = Qt.CheckState.Checked
            else:
                node.cached_check_state = Qt.CheckState.PartiallyChecked

    def sync_checked_ids(self, checked_ids: set[str]) -> None:
        self._checked_ids = set(checked_ids)
        self._recompute_cached_states()
        # Notify view cleanly with single top-level range update per visible parent
        if self._root.children or self._root.descendant_entry_ids:
            root_idx = self.index(0, 0)
            self.dataChanged.emit(root_idx, root_idx, [Qt.ItemDataRole.CheckStateRole])
            for node in self._all_nodes:
                if node.children:
                    p_idx = self.createIndex(node.row_in_parent, 0, node)
                    self.dataChanged.emit(
                        self.index(0, 0, p_idx),
                        self.index(len(node.children) - 1, 0, p_idx),
                        [Qt.ItemDataRole.CheckStateRole],
                    )

    def index_for_path(self, folder_path: str) -> QModelIndex:
        norm = folder_path.replace("\\", "/").strip("/")
        node = self._path_to_node.get(norm)
        if node is None or node.parent is None:
            return self.index(0, 0) if (self._root.descendant_entry_ids or self._root.children) else QModelIndex()
        return self.createIndex(node.row_in_parent, 0, node)

    def _node_for_index(self, index: QModelIndex) -> FolderTreeNode:
        if index.isValid():
            ptr = index.internalPointer()
            if isinstance(ptr, FolderTreeNode):
                return ptr
        return self._root

    def index(self, row: int, column: int, parent: QModelIndex = QModelIndex()) -> QModelIndex:
        if not self.hasIndex(row, column, parent):
            return QModelIndex()
        if not parent.isValid():
            if row == 0:
                return self.createIndex(0, column, self._root)
            return QModelIndex()
        parent_node = self._node_for_index(parent)
        if 0 <= row < len(parent_node.children):
            return self.createIndex(row, column, parent_node.children[row])
        return QModelIndex()

    def parent(self, index: QModelIndex) -> QModelIndex:
        if not index.isValid():
            return QModelIndex()
        node = self._node_for_index(index)
        if node is self._root or node.parent is None:
            return QModelIndex()
        p = node.parent
        return self.createIndex(p.row_in_parent, 0, p)

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.column() > 0:
            return 0
        if not parent.isValid():
            return 1 if (self._root.descendant_entry_ids or self._root.children) else 0
        return len(self._node_for_index(parent).children)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return len(self.COLUMNS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.COLUMNS[section]
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlags:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.column() == 0:
            return base | Qt.ItemFlag.ItemIsUserCheckable
        return base

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        node = self._node_for_index(index)
        col = index.column()

        if role == self.FOLDER_PATH_ROLE:
            return node.path

        if role == Qt.ItemDataRole.CheckStateRole and col == 0:
            return node.cached_check_state

        if role == Qt.ItemDataRole.DecorationRole and col == 0:
            return self._get_folder_icon()

        if role == Qt.ItemDataRole.TextAlignmentRole and col in (1, 2):
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return node.name
            if col == 1:
                return f"{node.file_count:,}"
            if col == 2:
                return human_size(node.total_size)

        if role == Qt.ItemDataRole.ToolTipRole:
            return node.path or node.name
        return None

    def setData(self, index: QModelIndex, value, role: int = Qt.ItemDataRole.EditRole) -> bool:
        if not index.isValid() or index.column() != 0 or role != Qt.ItemDataRole.CheckStateRole:
            return False
        node = self._node_for_index(index)
        new_checked = node.cached_check_state != Qt.CheckState.Checked
        if new_checked:
            self._checked_ids.update(node.descendant_entry_ids)
        else:
            self._checked_ids.difference_update(node.descendant_entry_ids)
        self.folder_check_toggled.emit(list(node.descendant_entry_ids), new_checked)
        self._recompute_cached_states()
        self.sync_checked_ids(self._checked_ids)
        return True
