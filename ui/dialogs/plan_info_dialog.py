"""Dialog inspecting network thread probing, batching decisions, and per-thread file assignments."""
from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from backend.zip_reader import human_size
from ui.themes import LIGHT_TOKENS, ThemeTokens
from ui.themes.icons import get_themed_icon, icon_name_for_extension


class PlanInfoDialog(QDialog):
    """Tree inspector showing Threads -> Batches (with child files) / Single requests and single-thread rationale."""

    def __init__(
        self,
        archive_name: str,
        session_id: str,
        plan: dict[str, Any],
        tokens: Optional[ThemeTokens] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._plan = dict(plan or {})
        self._tokens = tokens or LIGHT_TOKENS
        self.setWindowTitle(f"Batch & Thread Execution Plan — {archive_name} ({session_id})")
        self.setMinimumSize(860, 560)
        self.resize(980, 660)
        self._build_ui()
        self._populate()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # Summary Card
        summary_card = QFrame()
        summary_card.setObjectName("Card")
        s_layout = QGridLayout(summary_card)
        s_layout.setContentsMargins(12, 10, 12, 10)
        s_layout.setHorizontalSpacing(18)
        s_layout.setVerticalSpacing(6)

        self.lbl_threads = QLabel()
        self.lbl_probe = QLabel()
        self.lbl_requests = QLabel()
        self.lbl_limits = QLabel()
        self.lbl_probe.setWordWrap(True)

        s_layout.addWidget(self.lbl_threads, 0, 0)
        s_layout.addWidget(self.lbl_requests, 0, 1)
        s_layout.addWidget(self.lbl_limits, 1, 0)
        s_layout.addWidget(self.lbl_probe, 1, 1)
        root.addWidget(summary_card)

        # Single-thread / Thread-count explanation box
        self.reason_card = QFrame()
        self.reason_card.setObjectName("Card")
        r_layout = QVBoxLayout(self.reason_card)
        r_layout.setContentsMargins(12, 8, 12, 8)
        r_layout.setSpacing(4)
        self.reason_title = QLabel()
        self.reason_body = QLabel()
        self.reason_body.setWordWrap(True)
        r_layout.addWidget(self.reason_title)
        r_layout.addWidget(self.reason_body)
        root.addWidget(self.reason_card)

        # Controls Row
        ctrl_row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setPlaceholderText("Filter tree by filename, batch ID, or thread…")
        self.expand_btn = QPushButton("Expand All")
        self.collapse_btn = QPushButton("Collapse All")
        self.close_btn = QPushButton("Close")

        c = self._tokens.text_primary
        self.expand_btn.setIcon(get_themed_icon("folder-open", c, 15))
        self.collapse_btn.setIcon(get_themed_icon("folder", c, 15))
        self.close_btn.setIcon(get_themed_icon("x", c, 15))

        ctrl_row.addWidget(self.search_input, 1)
        ctrl_row.addWidget(self.expand_btn)
        ctrl_row.addWidget(self.collapse_btn)
        root.addLayout(ctrl_row)

        # Tree: Thread (1 entry) -> Batch (1 entry) -> Files (children) | Single File
        self.tree = QTreeWidget()
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setIndentation(22)
        self.tree.setHeaderLabels([
            "Thread / Batch / File",
            "Kind",
            "Files",
            "Wire Span / Compressed",
            "Uncompressed",
            "Byte Range & Planning Reason",
        ])
        hdr = self.tree.header()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.setColumnWidth(1, 105)
        self.tree.setColumnWidth(2, 65)
        self.tree.setColumnWidth(3, 145)
        self.tree.setColumnWidth(4, 110)
        self.tree.setColumnWidth(5, 290)
        root.addWidget(self.tree, 1)

        footer = QHBoxLayout()
        tip = QLabel("Hierarchy: Thread → Batch (1 entry containing all grouped files as children) or Individual File Request.")
        tip.setObjectName("MutedLabel")
        footer.addWidget(tip, 1)
        footer.addWidget(self.close_btn)
        root.addLayout(footer)

        self.expand_btn.clicked.connect(self.tree.expandAll)
        self.collapse_btn.clicked.connect(self._collapse_to_batches)
        self.close_btn.clicked.connect(self.accept)
        self.search_input.textChanged.connect(self._apply_filter)

    def _collapse_to_batches(self) -> None:
        self.tree.collapseAll()
        # Keep Thread nodes expanded so Batch & Single entries stay immediately visible
        for i in range(self.tree.topLevelItemCount()):
            self.tree.topLevelItem(i).setExpanded(True)

    def _populate(self) -> None:
        p = self._plan
        if not p:
            self.lbl_threads.setText("<b>Execution plan is not yet available for this session.</b>")
            self.reason_card.setVisible(False)
            return

        cfg_workers = int(p.get("configured_max_workers", 1) or 1)
        net_allowed = int(p.get("network_allowed_workers", cfg_workers) or 1)
        eff_workers = int(p.get("effective_workers", 1) or 1)
        probe = p.get("network_probe") or {}
        latency = probe.get("latency_ms", 0.0)

        self.lbl_threads.setText(
            f"<b>Threads Used:</b> {eff_workers} "
            f"(Network allows: {net_allowed}, Configured max: {cfg_workers})"
        )
        self.lbl_requests.setText(
            f"<b>HTTP Requests:</b> {p.get('http_requests', 0)} "
            f"({p.get('batched_requests', 0)} batched, {p.get('single_requests', 0)} single, "
            f"<b>{p.get('requests_saved', 0)}</b> saved for {p.get('total_files', 0)} files)"
        )
        self.lbl_limits.setText(
            f"<b>Batching:</b> {'On' if p.get('batching_enabled', True) else 'Off'} | "
            f"Effective cap: {human_size(int(p.get('effective_batch_bytes', 0) or 0))} | "
            f"Max gap: {human_size(int(p.get('max_gap_bytes', 0) or 0))} | "
            f"Large file > {human_size(int(p.get('large_file_threshold', 0) or 0))}"
        )
        probe_msg = probe.get("reason") or "Network probe info unavailable."
        lat_txt = f" ({latency:.0f} ms)" if latency else ""
        self.lbl_probe.setText(f"<b>Network Probe{lat_txt}:</b> {probe_msg}")

        single_reasons = list(p.get("single_thread_reasons") or [])
        plan_notes = list(p.get("plan_notes") or [])
        if eff_workers <= 1:
            self.reason_title.setText("<b>Why This Session Runs Single-Threaded (1 Thread):</b>")
            if not single_reasons:
                single_reasons = ["Only 1 concurrent execution stream was scheduled for the selected files."]
            self.reason_body.setText("\n".join(f"• {r}" for r in single_reasons))
            self.reason_card.setVisible(True)
        elif plan_notes:
            self.reason_title.setText("<b>Thread Allocation Notes:</b>")
            self.reason_body.setText("\n".join(f"• {n}" for n in plan_notes))
            self.reason_card.setVisible(True)
        else:
            self.reason_card.setVisible(False)

        c = self._tokens.text_primary
        muted_c = self._tokens.text_secondary
        accent_c = self._tokens.accent

        self.tree.clear()
        for t_info in p.get("threads", []):
            t_idx = t_info.get("thread_index", 1)
            t_jobs = t_info.get("jobs", [])
            t_files = t_info.get("file_count", 0)
            t_wire = int(t_info.get("wire_bytes", 0) or 0)
            t_uncomp = int(t_info.get("uncompressed_bytes", 0) or 0)

            thread_item = QTreeWidgetItem([
                f"Thread {t_idx}",
                "Thread",
                f"{t_files:,}",
                human_size(t_wire),
                human_size(t_uncomp),
                f"{len(t_jobs)} HTTP request(s) assigned via LPT load balancing",
            ])
            thread_item.setIcon(0, get_themed_icon("sliders", accent_c, 15))
            font = thread_item.font(0)
            font.setBold(True)
            thread_item.setFont(0, font)
            self.tree.addTopLevelItem(thread_item)

            for job in t_jobs:
                kind = job.get("kind", "single")
                job_id = job.get("job_id", "job")
                files = job.get("files", [])
                r_start = int(job.get("range_start", 0) or 0)
                r_end = int(job.get("range_end", 0) or 0)
                wire_span = int(job.get("wire_span", 0) or 0)
                uncomp = int(job.get("uncompressed_bytes", 0) or 0)
                reason = job.get("reason", "")

                if kind == "batch":
                    batch_label = f"{job_id} — {len(files)} batched file(s)"
                    job_item = QTreeWidgetItem([
                        batch_label,
                        "Batch Request",
                        f"{len(files):,}",
                        human_size(wire_span),
                        human_size(uncomp),
                        f"bytes={r_start:,}-{r_end:,} | {reason}",
                    ])
                    job_item.setIcon(0, get_themed_icon("archive", c, 15))
                    job_item.setToolTip(5, f"Range bytes={r_start}-{r_end}\n{reason}")
                    b_font = job_item.font(0)
                    b_font.setBold(True)
                    job_item.setFont(0, b_font)
                    thread_item.addChild(job_item)

                    for f in files:
                        fpath = f.get("path", "")
                        ext = fpath.rsplit(".", 1)[-1].upper() if "." in fpath.rsplit("/", 1)[-1] else ""
                        f_off = int(f.get("header_offset", 0) or 0)
                        f_span = int(f.get("raw_span", 0) or 0)
                        f_comp = int(f.get("compress_size", 0) or 0)
                        f_size = int(f.get("file_size", 0) or 0)
                        child = QTreeWidgetItem([
                            fpath,
                            "Batched File",
                            "1",
                            human_size(f_comp or f_span),
                            human_size(f_size),
                            f"bytes={f_off:,}-{max(f_off, f_off + f_span - 1):,}",
                        ])
                        child.setIcon(0, get_themed_icon(icon_name_for_extension(ext, False), muted_c, 14))
                        child.setToolTip(0, fpath)
                        job_item.addChild(child)
                else:
                    f = files[0] if files else {}
                    fpath = f.get("path", job_id)
                    ext = fpath.rsplit(".", 1)[-1].upper() if "." in fpath.rsplit("/", 1)[-1] else ""
                    job_item = QTreeWidgetItem([
                        fpath,
                        "Single Request",
                        "1",
                        human_size(wire_span),
                        human_size(uncomp),
                        f"bytes={r_start:,}-{r_end:,} | {reason}",
                    ])
                    job_item.setIcon(0, get_themed_icon(icon_name_for_extension(ext, False), c, 15))
                    job_item.setToolTip(0, fpath)
                    job_item.setToolTip(5, f"Range bytes={r_start}-{r_end}\n{reason}")
                    thread_item.addChild(job_item)

            thread_item.setExpanded(True)

        # Expand threads + batches cleanly if small/medium, otherwise threads expanded with collapsed large batches
        if p.get("total_files", 0) <= 150:
            self.tree.expandAll()

    def _apply_filter(self, text: str) -> None:
        query = text.strip().lower()
        for i in range(self.tree.topLevelItemCount()):
            t_item = self.tree.topLevelItem(i)
            t_match = not query or query in t_item.text(0).lower()
            any_job_visible = False
            for j in range(t_item.childCount()):
                j_item = t_item.child(j)
                j_text_match = query in j_item.text(0).lower() or query in j_item.text(5).lower()
                if j_item.childCount() > 0:
                    any_file_visible = False
                    for k in range(j_item.childCount()):
                        f_item = j_item.child(k)
                        f_vis = t_match or j_text_match or (query in f_item.text(0).lower())
                        f_item.setHidden(not f_vis)
                        if f_vis:
                            any_file_visible = True
                    j_vis = t_match or j_text_match or any_file_visible
                    j_item.setHidden(not j_vis)
                    if query and any_file_visible:
                        j_item.setExpanded(True)
                    if j_vis:
                        any_job_visible = True
                else:
                    j_vis = t_match or j_text_match
                    j_item.setHidden(not j_vis)
                    if j_vis:
                        any_job_visible = True
            t_item.setHidden(not (t_match or any_job_visible))
            if query and any_job_visible:
                t_item.setExpanded(True)
