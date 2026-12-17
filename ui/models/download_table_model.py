"""QAbstractTableModel for Download Manager queue; updates only changed rows by entry_id."""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt

from backend.zip_reader import human_size
from models.events import StructuredEvent
from models.session import SessionFileRecord

_ACTIVE_STATUSES = frozenset({"downloading", "retrying", "paused"})
_TERMINAL_STATUSES = frozenset({"completed", "skipped", "failed", "cancelled", "conflict"})

_DISPLAY_STATUS = {
    "waiting": "Waiting",
    "queued": "Queued",
    "downloading": "Downloading",
    "paused": "Paused",
    "retrying": "Retrying",
    "completed": "Completed",
    "failed": "Failed",
    "cancelled": "Cancelled",
    "skipped": "Skipped",
    "conflict": "Conflict",
}


class DownloadTableModel(QAbstractTableModel):
    COLUMNS = (
        "File / Path",
        "Status",
        "Progress",
        "Output Bytes",
        "Retries",
        "Error Summary",
        "Timestamp",
    )

    COL_PATH = 0
    COL_STATUS = 1
    COL_PROGRESS = 2
    COL_BYTES = 3
    COL_RETRIES = 4
    COL_ERROR = 5
    COL_TIME = 6

    ENTRY_ID_ROLE = Qt.ItemDataRole.UserRole + 2

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._rows: list[SessionFileRecord] = []
        self._id_to_row: dict[str, int] = {}
        self._order_seq: int = 0
        self.last_status_changed: bool = False

    def _next_seq(self) -> int:
        self._order_seq += 1
        return self._order_seq

    def set_records(self, records: list[SessionFileRecord]) -> None:
        self.beginResetModel()
        self._rows = [SessionFileRecord.from_dict(r.to_dict()) for r in records]
        self._id_to_row = {r.entry_id: idx for idx, r in enumerate(self._rows)}
        max_seq = 0
        for r in self._rows:
            max_seq = max(max_seq, r.started_order, r.completed_order)
        self._order_seq = max_seq
        self.last_status_changed = True
        self.endResetModel()

    def clear_completed(self) -> int:
        """Remove completed/skipped rows from active display only; returns count removed."""
        remaining = [r for r in self._rows if r.status not in ("completed", "skipped")]
        removed = len(self._rows) - len(remaining)
        if removed > 0:
            self.beginResetModel()
            self._rows = remaining
            self._id_to_row = {r.entry_id: idx for idx, r in enumerate(self._rows)}
            self.endResetModel()
        return removed

    def apply_events(self, events: list[StructuredEvent]) -> int:
        """Apply a coalesced batch of events in-place, emitting dataChanged for affected rows only."""
        self.last_status_changed = False
        if not events:
            return 0
        touched_rows: set[int] = set()
        for ev in events:
            row = self._id_to_row.get(ev.entry_id)
            if row is None:
                continue
            rec = self._rows[row]
            old_status = rec.status
            if ev.event == "file_started":
                if rec.status not in ("completed", "skipped"):
                    rec.status = "downloading"
                    rec.started_at = rec.started_at or ev.timestamp
                    if not rec.started_order:
                        rec.started_order = self._next_seq()
            elif ev.event == "file_progress":
                # Ignore stale progress events if row already reached a terminal state
                if rec.status in ("completed", "skipped"):
                    continue
                rec.status = "downloading"
                if ev.bytes_written >= rec.bytes_written or rec.status != old_status:
                    rec.bytes_written = ev.bytes_written
                if ev.percentage is not None:
                    pct_f = float(ev.percentage)
                    if pct_f >= rec.percentage or rec.status != old_status:
                        rec.percentage = pct_f
                if not rec.started_order:
                    rec.started_order = self._next_seq()
            elif ev.event == "file_retrying":
                rec.status = "retrying"
                rec.retry_count = ev.retry_count
                rec.error_code = ev.error_code
                rec.error_message = ev.error_message
            elif ev.event == "file_completed":
                rec.status = "completed"
                rec.bytes_written = ev.bytes_written
                rec.percentage = 100.0
                rec.output_path = ev.output_path or rec.output_path
                rec.ended_at = ev.timestamp
                rec.error_code = ""
                rec.error_message = ""
                if not rec.started_order:
                    rec.started_order = self._next_seq()
                if not rec.completed_order:
                    rec.completed_order = self._next_seq()
            elif ev.event == "file_skipped":
                rec.status = "skipped"
                rec.percentage = 100.0
                rec.output_path = ev.output_path or rec.output_path
                rec.ended_at = ev.timestamp
                if not rec.completed_order:
                    rec.completed_order = self._next_seq()
            elif ev.event == "file_failed":
                rec.status = "conflict" if ev.status == "conflict" else "failed"
                rec.retry_count = ev.retry_count
                rec.error_code = ev.error_code
                rec.error_message = ev.error_message
                rec.output_path = ev.output_path or rec.output_path
                rec.ended_at = ev.timestamp
                if not rec.completed_order:
                    rec.completed_order = self._next_seq()
            elif ev.event == "destination_conflict":
                rec.status = "conflict"
                rec.output_path = ev.output_path or rec.output_path
            if rec.status != old_status:
                self.last_status_changed = True
            touched_rows.add(row)

        if not touched_rows:
            return 0

        # Emit dataChanged per contiguous run of affected rows (no full-table rebuild!)
        sorted_rows = sorted(touched_rows)
        run_start = run_end = sorted_rows[0]
        for r in sorted_rows[1:]:
            if r == run_end + 1:
                run_end = r
            else:
                self._emit_row_range(run_start, run_end)
                run_start = run_end = r
        self._emit_row_range(run_start, run_end)
        return len(touched_rows)

    def _emit_row_range(self, start_row: int, end_row: int) -> None:
        tl = self.index(start_row, self.COL_PATH)
        br = self.index(end_row, self.COL_TIME)
        self.dataChanged.emit(tl, br)

    def sync_session_state(self, session_files: dict[str, SessionFileRecord]) -> bool:
        """Sync session file records (progress, bytes, status, timestamps, ordering); returns True if any status changed."""
        touched: list[int] = []
        status_changed = False
        for eid, row in self._id_to_row.items():
            src = session_files.get(eid)
            if src is None:
                continue
            dst = self._rows[row]
            changed = (
                dst.status != src.status
                or dst.error_message != src.error_message
                or dst.error_code != src.error_code
                or dst.retry_count != src.retry_count
                or dst.bytes_written != src.bytes_written
                or abs(dst.percentage - src.percentage) >= 0.05
                or dst.started_at != src.started_at
                or dst.ended_at != src.ended_at
            )
            if changed:
                if dst.status != src.status:
                    status_changed = True
                dst.status = src.status
                dst.error_code = src.error_code
                dst.error_message = src.error_message
                dst.retry_count = src.retry_count
                dst.bytes_written = src.bytes_written
                dst.percentage = src.percentage
                dst.output_path = src.output_path
                dst.started_at = src.started_at
                dst.ended_at = src.ended_at
                if src.started_order:
                    dst.started_order = src.started_order
                elif dst.status in _ACTIVE_STATUSES and not dst.started_order:
                    dst.started_order = self._next_seq()
                if src.completed_order:
                    dst.completed_order = src.completed_order
                elif dst.status in _TERMINAL_STATUSES and not dst.completed_order:
                    dst.completed_order = self._next_seq()
                touched.append(row)

        if touched:
            run_start = run_end = touched[0]
            for r in touched[1:]:
                if r == run_end + 1:
                    run_end = r
                else:
                    self._emit_row_range(run_start, run_end)
                    run_start = run_end = r
            self._emit_row_range(run_start, run_end)
        return status_changed

    def record_at(self, row: int) -> Optional[SessionFileRecord]:
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.COLUMNS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.COLUMNS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        rec = self._rows[index.row()]
        col = index.column()

        if role == self.ENTRY_ID_ROLE:
            return rec.entry_id

        if col == self.COL_PROGRESS:
            if role == Qt.ItemDataRole.UserRole:
                return rec.percentage
            if role == Qt.ItemDataRole.UserRole + 1:
                return rec.status
            if role == Qt.ItemDataRole.DisplayRole:
                if 0.0 < rec.percentage < 100.0 and rec.status in _ACTIVE_STATUSES:
                    return f"{rec.percentage:.1f}%"
                return f"{rec.percentage:.0f}%"

        if role == Qt.ItemDataRole.TextAlignmentRole:
            if col in (self.COL_BYTES, self.COL_RETRIES):
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        if role == Qt.ItemDataRole.DisplayRole:
            if col == self.COL_PATH:
                return rec.path
            if col == self.COL_STATUS:
                return _DISPLAY_STATUS.get(rec.status, rec.status.title())
            if col == self.COL_BYTES:
                return f"{human_size(rec.bytes_written)} / {human_size(rec.expected_bytes)}"
            if col == self.COL_RETRIES:
                return str(rec.retry_count)
            if col == self.COL_ERROR:
                if rec.error_code and rec.error_message:
                    return f"[{rec.error_code}] {rec.error_message}"
                return rec.error_message or "—"
            if col == self.COL_TIME:
                ts = rec.ended_at or rec.started_at
                return ts.split("T")[-1][:8] if ts else "—"

        if role == Qt.ItemDataRole.ToolTipRole:
            if col == self.COL_ERROR and rec.error_message:
                return rec.error_message
            return rec.path

        return None


class DownloadFilterProxyModel(QSortFilterProxyModel):
    ACTIVE_FILTER_LABEL = "Active (Downloading / Retrying)"

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        # Avoid re-sorting jumping rows during rapid progress bursts (Spec §9.6).
        self.setDynamicSortFilter(False)
        self._status_filter = "All"
        self._search_text = ""
        self._user_sorted = False
        self._user_sort_column = 0
        self._user_sort_order = Qt.SortOrder.AscendingOrder

    def set_user_sort(self, active: bool, column: int = 0, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        self._user_sorted = active
        self._user_sort_column = column
        self._user_sort_order = order

    def set_filters(self, *, status_filter: Optional[str] = None, search_text: Optional[str] = None) -> None:
        if status_filter is not None:
            self._status_filter = status_filter
        if search_text is not None:
            self._search_text = search_text.strip().lower()
        self.refresh_filter_and_order()

    def refresh_filter_and_order(self) -> None:
        if hasattr(self, "beginFilterChange"):
            self.beginFilterChange()
            self.endFilterChange()
        else:
            self.invalidateFilter()
        if self._user_sorted:
            self.sort(self._user_sort_column, self._user_sort_order)
        else:
            self.sort(DownloadTableModel.COL_PATH, Qt.SortOrder.AscendingOrder)

    def lessThan(self, source_left: QModelIndex, source_right: QModelIndex) -> bool:
        model: DownloadTableModel = self.sourceModel()  # type: ignore[assignment]
        rl = model.record_at(source_left.row())
        rr = model.record_at(source_right.row())
        if rl is None or rr is None:
            return source_left.row() < source_right.row()

        if not self._user_sorted:
            # Keep active/started/completed views appending at bottom without displacing existing items,
            # and keep "All" strictly in fixed insertion order.
            if self._status_filter in ("Downloading", self.ACTIVE_FILTER_LABEL):
                kl = (rl.started_order or 10**9, source_left.row())
                kr = (rr.started_order or 10**9, source_right.row())
                return kl < kr
            if self._status_filter == "Completed":
                kl = (rl.completed_order or 10**9, source_left.row())
                kr = (rr.completed_order or 10**9, source_right.row())
                return kl < kr
            return source_left.row() < source_right.row()

        col = source_left.column()
        if col == DownloadTableModel.COL_PROGRESS:
            return (rl.percentage, source_left.row()) < (rr.percentage, source_right.row())
        if col == DownloadTableModel.COL_BYTES:
            return (rl.bytes_written, rl.expected_bytes, source_left.row()) < (rr.bytes_written, rr.expected_bytes, source_right.row())
        if col == DownloadTableModel.COL_RETRIES:
            return (rl.retry_count, source_left.row()) < (rr.retry_count, source_right.row())
        return super().lessThan(source_left, source_right)

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        model: DownloadTableModel = self.sourceModel()  # type: ignore[assignment]
        rec = model.record_at(source_row)
        if rec is None:
            return False
        if self._status_filter == self.ACTIVE_FILTER_LABEL:
            if rec.status not in _ACTIVE_STATUSES:
                return False
        elif self._status_filter != "All":
            if _DISPLAY_STATUS.get(rec.status, rec.status.title()) != self._status_filter:
                return False
        if self._search_text and self._search_text not in rec.path.lower():
            return False
        return True
