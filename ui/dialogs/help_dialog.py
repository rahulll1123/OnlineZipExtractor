"""Help & Keyboard Shortcuts dialog accessible from the (i) info button."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPushButton, QTabWidget,
    QTableWidget, QTableWidgetItem, QHeaderView, QTextBrowser, QVBoxLayout, QWidget,
)


SHORTCUTS = [
    ("Ctrl + L / Ctrl + O", "Focus Archive URL input box (Archive Explorer)"),
    ("Enter (in URL box)", "Open and inspect remote ZIP archive"),
    ("Ctrl + F", "Focus filename/path search box"),
    ("Ctrl + A", "Select all visible files in current view"),
    ("Ctrl + Shift + A", "Clear selection across archive"),
    ("Ctrl + E", "Start extraction of selected entries"),
    ("Ctrl + 1 .. 5", "Switch between Explorer, Downloads, History, Diagnostics, Settings"),
    ("Space (in Downloads)", "Pause or Resume active download session"),
    ("F5", "Refresh History or Diagnostics view"),
    ("F1", "Open this Help & Shortcuts window"),
    ("Ctrl + Click (Settings)", "Switch any preset dropdown into custom numeric + unit input"),
]


class HelpDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("ZipOpener — Help & Keyboard Shortcuts")
        self.setMinimumSize(640, 480)

        layout = QVBoxLayout(self)
        tabs = QTabWidget()

        # Tab 1: Keyboard Shortcuts
        sc_tab = QWidget()
        sc_layout = QVBoxLayout(sc_tab)
        table = QTableWidget(len(SHORTCUTS), 2)
        table.setHorizontalHeaderLabels(["Shortcut", "Action"])
        table.setAlternatingRowColors(True)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for row, (key, desc) in enumerate(SHORTCUTS):
            table.setItem(row, 0, QTableWidgetItem(key))
            table.setItem(row, 1, QTableWidgetItem(desc))
        sc_layout.addWidget(table)
        tabs.addTab(sc_tab, "Keyboard Shortcuts")

        # Tab 2: Features & Tips
        guide = QTextBrowser()
        guide.setOpenExternalLinks(False)
        guide.setHtml(
            """
            <h3>ZipOpener Feature Guide</h3>
            <ul>
              <li><b>Selective Byte-Range Extraction:</b> Inspects the remote ZIP Central Directory first and downloads only the byte ranges needed for your selected files.</li>
              <li><b>Pre-Planned Smart Batching:</b> Before starting worker threads, nearby small files are sorted by archive offset and coalesced across small gaps into optimal HTTP Range requests while large files stream independently.</li>
              <li><b>Archive Head Folder &amp; Link Renewal:</b> By default, extractions go into <code>&lt;destination&gt;/&lt;zip_name&gt;/</code> (derived from HTTP <code>Content-Disposition</code> or URL). If a signed link expires mid-way, use <i>Attach Updated Link &amp; Resume</i> in History to validate the archive and reuse verified files already in that folder.</li>
              <li><b>Grouped History:</b> Repeated runs for the same link or archive fingerprint are grouped together in History. Deleting a history record never deletes extracted files on disk.</li>
              <li><b>Session Pause / Resume:</b> Workers write to temporary <code>.part</code> files and verify size + CRC32 before atomic commit. Unfinished files restart if a session is interrupted.</li>
              <li><b>Settings Presets &amp; Custom Values:</b> Choose a recommended preset from any dropdown, or <b>Ctrl+Click</b> any preset dropdown to type an exact value and pick units (KB/MB/GB or s/min).</li>
              <li><b>Safety Enforcement:</b> Path traversal attempts, encrypted entries, CRC mismatches, and entries exceeding your configured maximum output size are blocked by the backend.</li>
            </ul>
            """
        )
        tabs.addTab(guide, "Features & Guide")
        layout.addWidget(tabs, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        close_btn = QPushButton("Close")
        close_btn.setObjectName("PrimaryButton")
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)
