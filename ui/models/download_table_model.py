"""QAbstractTableModel for Download Manager queue; updates only changed rows by entry_id."""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt

from backend.zip_reader import human_size
from models.events import StructuredEvent
from models.session import SessionFileRecord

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

    def set_records(self, records: list[SessionFileRecord]) -> None:
        self.beginResetModel()
        self._rows = [SessionFileRecord.from_dict(r.to_dict()) for r in records]
        self._id_to_row = {r.entry_id: idx for idx, r in enumerate(self._rows)}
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
        if not events:
            return 0
        touched_rows: set[int] = set()
        for ev in events:
            row = self._id_to_row.get(ev.entry_id)
            if row is None:
                continue
            rec = self._rows[row]
            if ev.event == "file_started":
                rec.status = "downloading"
                rec.started_at = rec.started_at or ev.timestamp
            elif ev.event == "file_progress":
                rec.status = "downloading"
                rec.bytes_written = ev.bytes_written
                if ev.percentage is not None:
                    rec.percentage = float(ev.percentage)
            elif ev.event == "file_retrying":
                rec.status = "retrying"
                rec.retry_count = ev.retry_count
                rec.error_code = ev.error_code
                rec.error_message = ev.error_message
            elif ev.event == "file_completed":
                rec.status = "completed"
                rec.bytes_written = ev.bytes_written
                rec.percentage = 100.0
                rec.ended_at = ev.timestamp
                rec.error_code = ""
                rec.error_message = ""
            elif ev.event == "file_skipped":
                rec.status = "skipped"
                rec.percentage = 100.0
                rec.ended_at = ev.timestamp
            elif ev.event == "file_failed":
                rec.status = "conflict" if ev.status == "conflict" else "failed"
                rec.retry_count = ev.retry_count
                rec.error_code = ev.error_code
                rec.error_message = ev.error_message
                rec.ended_at = ev.timestamp
            elif ev.event == "destination_conflict":
                rec.status = "conflict"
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
        tl = self.index(start_row, self.COL_STATUS)
        br = self.index(end_row, self.COL_TIME)
        self.dataChanged.emit(tl, br)

    def sync_session_state(self, session_files: dict[str, SessionFileRecord]) -> None:
        """Sync non-progress session state changes (pause/resume/cancel/retry) per affected row."""
        touched: list[int] = []
        for eid, row in self._id_to_row.items():
            src = session_files.get(eid)
            if src is None:
                continue
            dst = self._rows[row]
            if (
                dst.status != src.status
                or dst.error_message != src.error_message
                or dst.retry_count != src.retry_count
            ):
                dst.status = src.status
                dst.error_code = src.error_code
                dst.error_message = src.error_message
                dst.retry_count = src.retry_count
                dst.bytes_written = src.bytes_written
                dst.percentage = src.percentage
                dst.started_at = src.started_at
                dst.ended_at = src.ended_at
                touched.append(row)
        for r in touched:
            self._emit_row_range(r, r)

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
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        # Avoid re-sorting jumping rows during rapid progress bursts (Spec §9.6).
        self.setDynamicSortFilter(False)
        self._status_filter = "All"
        self._search_text = ""

    def set_filters(self, *, status_filter: Optional[str] = None, search_text: Optional[str] = None) -> None:
        if status_filter is not None:
            self._status_filter = status_filter
        if search_text is not None:
            self._search_text = search_text.strip().lower()
        if hasattr(self, "beginFilterChange"):
            self.beginFilterChange()
            self.endFilterChange()
        else:
            self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        model: DownloadTableModel = self.sourceModel()  # type: ignore[assignment]
        rec = model.record_at(source_row)
        if rec is None:
            return False
        if self._status_filter != "All":
            if _DISPLAY_STATUS.get(rec.status, rec.status.title()) != self._status_filter:
                return False
        if self._search_text and self._search_text not in rec.path.lower():
            return False
        return True
