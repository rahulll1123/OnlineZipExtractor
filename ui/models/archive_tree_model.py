"""QAbstractItemModel for archive folder tree with partial-selection check states."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from PySide6.QtCore import QAbstractItemModel, QModelIndex, Qt, Signal
from PySide6.QtWidgets import QApplication, QStyle

from backend.zip_reader import human_size
from models.entry import ArchiveEntryModel


@dataclass
class FolderTreeNode:
    name: str
    path: str
    parent: Optional["FolderTreeNode"] = None
    row_in_parent: int = 0
    children: list["FolderTreeNode"] = field(default_factory=list)
    children_map: dict[str, "FolderTreeNode"] = field(default_factory=dict)
    descendant_entry_ids: list[str] = field(default_factory=list)
    file_count: int = 0
    total_size: int = 0


class ArchiveTreeModel(QAbstractItemModel):
    COLUMNS = ("Folder", "Files", "Size")
    FOLDER_PATH_ROLE = Qt.ItemDataRole.UserRole + 20

    folder_check_toggled = Signal(list, bool)  # (entry_ids, checked)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._root = FolderTreeNode(name="Archive", path="")
        self._checked_ids: set[str] = set()
        self._path_to_node: dict[str, FolderTreeNode] = {"": self._root}
        self._folder_icon = None

    def _get_folder_icon(self):
        if self._folder_icon is None:
            app = QApplication.instance()
            if app is not None:
                self._folder_icon = app.style().standardIcon(QStyle.StandardPixmap.SP_DirIcon)
        return self._folder_icon

    def set_entries(self, archive_name: str, entries: list[ArchiveEntryModel]) -> None:
        self.beginResetModel()
        self._root = FolderTreeNode(name=archive_name or "Archive", path="")
        self._path_to_node = {"": self._root}
        self._checked_ids = {e.entry_id for e in entries if e.checked}

        for entry in entries:
            clean = entry.filename.replace("\\", "/").rstrip("/")
            if not clean:
                continue
            parts = [p for p in clean.split("/") if p]
            if not parts:
                continue
            folder_parts = parts if entry.is_dir else parts[:-1]
            node = self._root
            self._root.descendant_entry_ids.append(entry.entry_id)
            if not entry.is_dir:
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
                child.descendant_entry_ids.append(entry.entry_id)
                if not entry.is_dir:
                    child.file_count += 1
                    child.total_size += entry.file_size
                node = child

        # Sort children alphabetically at each node
        stack = [self._root]
        while stack:
            cur = stack.pop()
            if cur.children:
                cur.children.sort(key=lambda n: n.name.lower())
                for i, c in enumerate(cur.children):
                    c.row_in_parent = i
                stack.extend(cur.children)

        self.endResetModel()

    def sync_checked_ids(self, checked_ids: set[str]) -> None:
        self._checked_ids = set(checked_ids)
        self._emit_all_checkstates(QModelIndex())

    def _emit_all_checkstates(self, parent_idx: QModelIndex) -> None:
        rows = self.rowCount(parent_idx)
        if rows > 0:
            self.dataChanged.emit(
                self.index(0, 0, parent_idx),
                self.index(rows - 1, 0, parent_idx),
                [Qt.ItemDataRole.CheckStateRole],
            )
            for r in range(rows):
                child = self.index(r, 0, parent_idx)
                if self.rowCount(child) > 0:
                    self._emit_all_checkstates(child)

    def index_for_path(self, folder_path: str) -> QModelIndex:
        norm = folder_path.replace("\\", "/").strip("/")
        node = self._path_to_node.get(norm)
        if node is None or node.parent is None:
            return self.index(0, 0) if self._root.descendant_entry_ids else QModelIndex()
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

    def _check_state_for_node(self, node: FolderTreeNode) -> Qt.CheckState:
        ids = node.descendant_entry_ids
        if not ids:
            return Qt.CheckState.Unchecked
        checked_count = sum(1 for eid in ids if eid in self._checked_ids)
        if checked_count == 0:
            return Qt.CheckState.Unchecked
        if checked_count == len(ids):
            return Qt.CheckState.Checked
        return Qt.CheckState.PartiallyChecked

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        node = self._node_for_index(index)
        col = index.column()

        if role == self.FOLDER_PATH_ROLE:
            return node.path

        if role == Qt.ItemDataRole.CheckStateRole and col == 0:
            return self._check_state_for_node(node)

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
        current = self._check_state_for_node(node)
        new_checked = current != Qt.CheckState.Checked
        if new_checked:
            self._checked_ids.update(node.descendant_entry_ids)
        else:
            self._checked_ids.difference_update(node.descendant_entry_ids)
        self.folder_check_toggled.emit(list(node.descendant_entry_ids), new_checked)
        self._emit_all_checkstates(QModelIndex())
        return True
