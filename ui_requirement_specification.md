# ZipOpener --- UI Requirements and Implementation Specification

**File:** `ui_requirement_specification.md`\
**Product:** ZipOpener\
**Document type:** UI, desktop architecture, performance, packaging and
integration requirements\
**Status:** Implementation baseline\
**Target:** Windows first; cross-platform architecture where practical\
**UI framework:** PySide6 + Qt Widgets\
**Packaging:** `pyside6-deploy` (Nuitka), standalone portable build as
primary; one-file build optional\
**Themes:** System, Light and Dark

------------------------------------------------------------------------

## 1. Purpose and scope

ZipOpener is a desktop application for browsing remote ZIP archives and
selectively extracting files without downloading the entire archive when
the remote server supports the required byte-range operations.

The UI must make the existing Python ZIP reader and downloader
accessible through a responsive, understandable and safe desktop
application. The UI must not require the end user to install Python, Qt,
Node.js, a browser runtime or other development dependencies.

This document defines:

-   Framework and packaging decisions.
-   Application layout and screens.
-   UI behavior and interaction requirements.
-   Large-list and high-frequency update performance requirements.
-   Threading and event-delivery rules.
-   Backend service boundaries and data contracts.
-   State, history, recovery and settings requirements.
-   Error, security and data-integrity requirements.
-   Testing and acceptance criteria.

This document is an implementation specification, not a claim that every
listed feature already exists in the backend. Existing functionality,
required backend extensions and proposed UI behavior are distinguished
throughout.

## 2. Product decisions

  -----------------------------------------------------------------------
  Area                                Decision
  ----------------------------------- -----------------------------------
  Platform                            Desktop application

  First target                        Windows 10/11, subject to
                                      dependency compatibility testing

  Future targets                      Linux and macOS, built and tested
                                      separately

  UI framework                        PySide6

  UI technology                       Qt Widgets, not Qt Quick/QML

  Theme                               System, Light and Dark

  Backend language                    Python

  Backend integration                 In-process Python service layer

  Primary distribution                Portable ZIP containing the
                                      executable and bundled
                                      runtime/dependencies

  Secondary distribution              Optional single-file executable

  Installer                           Not required for the first release

  User-installed runtime              None

  Network processing                  Background workers; never on the UI
                                      thread

  Large lists                         Qt model/view architecture; no
                                      widget-per-row implementation
  -----------------------------------------------------------------------

### 2.1 Meaning of portable / no external dependencies

The user should be able to extract the distribution ZIP to a writable
folder and launch `ZipOpener.exe` without separately installing Python,
PySide6, Qt, Node.js or the application's Python packages.

The application must bundle the runtime and required shared libraries.
This does not mean the executable has no dependencies internally; it
means those dependencies are shipped with the application rather than
installed separately by the user.

The application must not assume that it can write configuration,
history, cache or temporary files beside the executable. The portable
build should use a documented writable data directory strategy:

1.  Prefer a `data/` directory beside the executable when the
    distribution directory is writable.
2.  If it is not writable, use an application data directory under the
    user's profile.
3.  Clearly indicate the active data location in Settings.
4.  Never silently lose history because the portable directory is
    read-only.

A future installer build may use the standard per-user application data
location.

## 3. Framework selection and rationale

### 3.1 Selected framework: PySide6 + Qt Widgets

PySide6 is the official Qt binding for Python. It allows the UI and the
existing Python reader/downloader to run in one process, avoiding a
separate local web server and frontend-to-backend bridge.

Qt Widgets is selected over Qt Quick/QML for this application because
the product is primarily a data-heavy desktop utility: file tables,
folder trees, settings, status panels, logs and progress views.

The UI should use Qt's model/view architecture for the large archive
listing and download queue.

### 3.2 Why not Electron

Electron would add a Chromium runtime and Node.js application layer. It
is a valid option for web-first products, but it is not the preferred
choice for this Python-first utility where the primary goals are low
overhead, direct Python integration and compact desktop packaging.

### 3.3 Why not a React + Tauri frontend for the first implementation

Tauri can produce a modern desktop application, but the Python backend
would need a deliberate IPC or local service boundary, lifecycle
management and packaging coordination. This is additional architecture
without a necessary benefit for the first release.

Keep the backend service interfaces framework-neutral so a Tauri
frontend can be considered later if the product's UI needs change
substantially.

### 3.4 Why Qt Widgets instead of Qt Quick

Use Qt Widgets for:

-   `QMainWindow`, `QDockWidget`, `QSplitter`, `QStackedWidget`.
-   `QTreeView` and `QTableView`.
-   `QAbstractItemModel` and `QAbstractTableModel`.
-   `QSortFilterProxyModel`.
-   `QStyledItemDelegate`.
-   `QSettings` or a validated application settings service.
-   Qt signals/slots for worker-to-UI event delivery.

Do not use a separate `QWidget` for every file row. Do not use a
`QProgressBar` widget per file. Draw progress indicators in a delegate.

## 4. Packaging and distribution requirements

### 4.1 Primary build: portable directory distributed as ZIP

Build using `pyside6-deploy` in `standalone` mode (Nuitka-backed). The
resulting distribution should contain the application executable and its
required runtime files.

Suggested distribution:

``` text
ZipOpener-Portable/
├── ZipOpener.exe
├── _internal/                 # Or the exact dependency layout emitted by the build
├── assets/
│   ├── icons/
│   └── themes/
├── licenses/
│   └── THIRD_PARTY_NOTICES.txt
└── README-PORTABLE.txt
```

The actual Nuitka output layout must be preserved. Do not rename or move
runtime files unless the packaging test confirms the executable still
finds every dependency.

Compress the complete output directory into
`ZipOpener-Windows-x64-Portable.zip`.

User flow:

1.  Download ZIP.
2.  Extract to a folder.
3.  Run `ZipOpener.exe`.
4.  No setup wizard or external runtime installation.

### 4.2 Optional build: one-file executable

Provide a separate one-file build only after the portable build is
stable.

A one-file build may unpack bundled files to a temporary directory
during startup. It may start more slowly and can interact differently
with antivirus scanning and temporary-directory permissions. It must not
be described as inherently faster or smaller at runtime.

### 4.3 Build tool

Preferred deployment tool: `pyside6-deploy`, which uses Nuitka. Use its
generated deployment configuration as the source of truth for included
modules and Qt plugins.

Build modes:

-   Primary: `standalone`.
-   Optional: `onefile`.

Do not mix build environments or copy arbitrary Qt DLLs from a different
Qt/PySide installation.

### 4.4 Platform builds

Build each target on its target operating system. Do not promise one
Windows executable will run natively on Linux or macOS.

For Windows, test the packaged application on a clean machine or clean
Windows VM that does not have Python or Qt installed.

### 4.5 Licensing

Before distribution, audit PySide6/Qt and every bundled dependency.
Include required third-party license notices and comply with the
selected Qt/PySide licensing terms. The LGPL/GPL and commercial
licensing options have different obligations; distribution must be
reviewed before publishing a proprietary binary.

### 4.6 Packaging acceptance criteria

-   Launches on a clean supported Windows system without Python
    installed.
-   Launches without a separately installed Qt runtime.
-   All Qt platform plugins are included.
-   Icons, themes and other resources load from the packaged
    application.
-   Network requests and extraction work in the packaged build.
-   The app can write history/settings to the selected data directory.
-   The app works when installed/extracted in a path containing spaces.
-   The app handles a read-only application directory.
-   No development paths or local virtual-environment paths are
    required.
-   The portable ZIP includes license notices and usage instructions.

## 5. Application structure and navigation

Use a `QMainWindow` with:

-   Persistent sidebar navigation.
-   Top toolbar.
-   Central stacked page container.
-   Optional bottom status bar.
-   Non-blocking notifications.
-   Modal dialogs only for decisions requiring explicit user attention.

### 5.1 Main navigation

1.  Archive Explorer
2.  Downloads
3.  History
4.  Diagnostics
5.  Settings

### 5.2 Main window layout

``` text
┌────────────────────────────────────────────────────────────────────┐
│ ZipOpener        Current archive / page       Theme   Settings     │
├──────────────────┬─────────────────────────────────────────────────┤
│                  │                                                 │
│ Archive Explorer │               Active page                       │
│ Downloads        │                                                 │
│ History          │                                                 │
│ Diagnostics      │                                                 │
│ Settings         │                                                 │
│                  │                                                 │
│                  │                                                 │
│ Output location  │                                                 │
├──────────────────┴─────────────────────────────────────────────────┤
│ Status: Ready | Active sessions: 0 | Aggregate speed: —            │
└────────────────────────────────────────────────────────────────────┘
```

### 5.3 Window behavior

-   Resizable, with a sensible minimum size.
-   Remember last window size and position.
-   Restore sidebar width and splitter positions.
-   Support high-DPI displays and Windows display scaling.
-   Do not rely on fixed pixel coordinates for the complete layout.
-   Keep the main operations accessible with keyboard and mouse.
-   Show a confirmation before closing when active work exists.
-   Closing the window must not silently kill a worker while it is
    writing a file.

## 6. Theme and visual design

Support three appearance preferences:

-   System: follow the operating system preference where detectable.
-   Light.
-   Dark.

Theme changes must update all pages, dialogs, menus, tables, trees,
tooltips, progress indicators and notifications.

Use semantic design tokens rather than hard-coded colors in individual
widgets:

``` text
window_background
panel_background
surface_background
surface_hover
surface_selected
text_primary
text_secondary
border
accent
success
warning
error
progress_track
progress_fill
```

Requirements:

-   Maintain readable contrast.
-   Do not communicate state by color alone; include text or an icon.
-   Use consistent spacing, typography and icon sizing.
-   Avoid excessive animations.
-   Respect reduced-motion preferences where practical.
-   Do not use color-filled cards for every ordinary information block.
-   Keep dense data screens compact without making text unreadable.

## 7. Archive Explorer

This is the primary screen.

### 7.1 URL entry

Provide:

-   URL input.
-   Paste action.
-   Clear action.
-   Open archive action.
-   Recent URLs dropdown.
-   URL validation feedback.

Never expose credentials or signed query parameters in the visible URL
preview or logs by default.

### 7.2 Archive-open progress

Display distinct stages:

1.  Validating URL.
2.  Connecting to host.
3.  Checking server response.
4.  Checking byte-range behavior.
5.  Reading ZIP metadata.
6.  Building archive entry model.
7.  Ready or failed.

Use an indeterminate progress indicator when exact completion cannot be
calculated.

### 7.3 Archive summary

Display:

-   Archive display name.
-   Source host and safely shortened URL.
-   Archive size, only if known.
-   Total entry count.
-   File count.
-   Folder count.
-   ZIP64 detection.
-   Parser strategy used.
-   Range support status.
-   Last metadata validation time.
-   Archive state.

Unknown values must display as `Unknown` or `—`, never as zero.

### 7.4 File browser layout

Use a horizontal `QSplitter`:

-   Left: folder tree (`QTreeView`).
-   Right: file table (`QTableView`).
-   Optional details panel: docked or collapsible.

Folder tree requirements:

-   Expand/collapse.
-   Folder selection.
-   Select folder contents.
-   Indicate partial selection when only some descendants are selected.
-   Keyboard navigation.
-   Lazy population if required by very large trees.
-   Preserve selection when sorting/filtering where possible.

File table columns:

1.  Selection checkbox.
2.  Name.
3.  Uncompressed size.
4.  Compressed size.
5.  Compression ratio, only when valid.
6.  Type.
7.  Relative path.
8.  Status.

Actions:

-   Search filename/path.
-   Sort by supported columns.
-   Filter by extension/type.
-   Select all visible.
-   Select all archive entries.
-   Clear selection.
-   Invert selection.
-   Select by size range.
-   Select by file type.
-   Show selected only.
-   Copy path.
-   Open containing folder in tree.

### 7.5 Entry identity and duplicate handling

The original flat entry list is authoritative. The nested tree is a
view, not the source of truth.

Every archive entry must have a stable unique `entry_id`. Do not use
filename or path alone as a primary key because ZIP archives may contain
duplicate names or file/directory collisions.

Duplicate entries must remain visible and individually selectable. If
extraction to the same destination path would conflict, show the
conflict before writing.

### 7.6 File details

When a row is selected, show available metadata:

-   Full archive path.
-   Filename.
-   Uncompressed size.
-   Compressed size.
-   CRC32.
-   Compression method.
-   Directory/file flag.
-   Header offset and raw span in an advanced section.
-   Encryption flag only if the parser exposes it.
-   Selection state.
-   Any unsupported or unavailable fields.

Do not infer encryption, timestamps, permissions or other ZIP metadata
if the backend does not provide it.

### 7.7 Extraction setup

Before starting, show:

-   Destination directory.
-   Browse button.
-   Number of selected files.
-   Total expected uncompressed bytes, if known.
-   Existing destination conflicts, where they can be checked.
-   Folder structure behavior.
-   Empty-folder behavior.
-   Conflict policy.
-   Start extraction action.

Conflict policies:

-   Ask before overwriting (recommended default).
-   Skip existing files.
-   Rename new files.
-   Overwrite existing files (explicit opt-in).

The backend must enforce the chosen policy. A UI-only setting is not
sufficient.

## 8. Download Manager

### 8.1 Session summary

Show:

-   Session ID and archive name.
-   Session state.
-   Total selected entries.
-   Completed count.
-   Failed count.
-   Pending count.
-   Skipped count.
-   Expected output bytes.
-   Completed output bytes.
-   Aggregate speed.
-   Elapsed time.
-   ETA only when meaningful progress samples exist.

Use byte-weighted progress for the overall extraction progress. Also
show completed-file count because byte progress alone can be misleading
when many small files are involved.

### 8.2 Session controls

-   Pause.
-   Resume.
-   Cancel.
-   Retry failed.
-   Open destination.
-   View session log.
-   Clear completed items from the active view.

Clearing completed rows from the view must not delete output files or
history.

### 8.3 Per-file rows

Columns:

-   Filename/path.
-   Status.
-   Progress.
-   Output bytes written / expected bytes.
-   Retry count.
-   Error summary.
-   Optional start/end timestamp.

States:

-   Waiting.
-   Queued.
-   Downloading.
-   Paused.
-   Retrying.
-   Completed.
-   Failed.
-   Cancelled.
-   Skipped.
-   Conflict.

The UI may expose richer display states than the backend's persisted
states, but each display state must map to a real backend state/event.
Never invent a state based only on elapsed time or a visual animation.

### 8.4 Resume terminology

Do not call the current pause/resume behavior "byte-level resumable
extraction."

The current implementation uses session-level pause controls, writes
temporary `.part` files in write mode and removes partial output on
failure. Therefore, an interrupted file may need to restart.

Until durable partial-file continuation is implemented and verified,
label the feature as session pause/resume and explain that unfinished
members may restart.

True byte-level continuation is a separate future feature requiring
persisted partial data, validated range continuation, archive identity
checks, decompressor-state handling where applicable and safe final
verification.

## 9. Large archive and high-frequency UI performance

This section is a critical requirement.

The application must remain responsive while displaying large archive
listings and receiving frequent progress events from many files.

### 9.1 Required Qt architecture

Use:

-   `QTreeView` for folder hierarchy.
-   `QTableView` for archive entries and download queue.
-   `QAbstractItemModel` for tree data.
-   `QAbstractTableModel` for flat file/download data.
-   `QSortFilterProxyModel` for sorting and filtering.
-   `QStyledItemDelegate` for progress bars, status labels and compact
    cell rendering.
-   `QSplitter` for adjustable panels.

Do not create one `QWidget`, `QProgressBar`, button or label per file
row.

Do not rebuild the entire model after every progress callback.

### 9.2 Data model separation

Keep backend state in plain Python data models or service-owned
structures. The Qt model should expose only the fields required for
rendering and interaction.

Maintain stable row/entry IDs. Do not rely on row index as identity
because sorting and filtering can change row positions.

Maintain a mapping:

``` text
entry_id -> current source-model row
```

Update only affected rows and roles.

### 9.3 Batch progress event handling

The downloader may produce many updates in a short period. The UI must
not process every low-level network chunk as a separate repaint.

Implement an event buffer:

1.  Worker threads emit structured progress events.
2.  Events are delivered to a thread-safe queue or queued Qt signal.
3.  A UI-thread timer drains the queue at a controlled interval.
4.  Coalesce repeated progress events for the same `entry_id`.
5.  Apply the newest known progress state to each affected row.
6.  Emit model `dataChanged` for only the affected rows and roles.
7.  Allow important state transitions (failed/completed/cancelled) to be
    delivered promptly.

Suggested initial tuning values (must be benchmarked):

  Parameter                                                            Initial target
  ----------------------------------------- -----------------------------------------
  Progress flush interval                                                       50 ms
  Maximum normal UI progress refresh rate                           20 updates/second
  Event coalescing                                       Latest progress per entry ID
  Target visible/update set                                             500 file rows
  Normal progress update                                            Changed rows only
  State transition                            Prompt, not delayed behind long batches
  UI-thread work per flush                        Keep short; split oversized batches

A 50 ms timer is an initial tuning choice, not a guaranteed performance
result. Benchmark on the target hardware and adjust.

### 9.4 200--500 file update scenario

Acceptance target:

-   Display at least 500 download rows without creating 500 independent
    row widgets.
-   Accept bursts of progress events affecting 200--500 distinct files.
-   Coalesce repeated events for the same file.
-   Update only changed model rows.
-   Keep sorting/filtering functional.
-   Keep pause, resume, cancel and navigation responsive.
-   Do not freeze the UI while a batch is processed.
-   Do not allow progress events to grow into an unbounded memory queue.

The benchmark must simulate both: - One event per file in a burst. -
Repeated progress events for many files over time.

Measure: - UI responsiveness. - Event queue depth. - Event-to-display
latency. - CPU use. - Memory growth. - Time spent in each UI flush. -
Dropped/coalesced progress event count.

Do not promise "lag free" based on framework choice alone. The
architecture and measured performance are what establish responsiveness.

### 9.5 Backpressure and event coalescing

Progress events are replaceable: if five updates arrive for the same
file before the next UI flush, the UI generally needs only the newest
progress value.

Terminal events are not replaceable: completion, failure, cancellation
and conflict events must not be discarded.

Use separate handling or priority for: - High-frequency progress. -
State transitions. - Warnings/errors. - Session-level summary metrics.

Bound the event queue. If producers outpace the UI, coalesce progress
events rather than allowing unbounded queue growth.

### 9.6 Sorting and filtering

Sorting/filtering must not cause a full rebuild of backend state.

Use a proxy model. Preserve selection by stable `entry_id`, not by row
index.

For rapidly changing progress columns, avoid automatically resorting on
every progress update unless the user explicitly requests it. A
frequently changing sort key can make rows jump continuously.

### 9.7 Large archive listing

-   Do not create all row widgets.
-   Avoid expensive icon generation per row.
-   Cache file type icons.
-   Avoid recalculating folder aggregates on every progress event.
-   Build the tree in a worker or in bounded chunks if it is expensive.
-   Keep the flat entry collection authoritative.
-   Use lazy tree expansion if archive metadata volume makes eager tree
    creation too expensive.
-   Keep search and sorting off the UI thread if their cost becomes
    measurable.
-   Avoid loading file contents merely to populate the listing.

## 10. Threading and application lifecycle

### 10.1 UI thread rules

All widget and Qt model mutations must occur on the UI thread.

Network requests, ZIP parsing, extraction, CRC calculations, filesystem
scans and expensive sorting must not run directly in UI event handlers.

### 10.2 Worker integration

The current downloader uses background worker threads and a thread pool.
Integrate it through a service layer.

Workers may: - Fetch remote ranges. - Parse archive metadata. - Extract
files. - Verify CRC and output size. - Write temporary output. - Report
progress and state.

Workers must not: - Directly modify widgets. - Directly mutate Qt models
from worker threads. - Open UI dialogs. - Block waiting for a user
decision without a defined asynchronous interaction protocol.

### 10.3 UI event delivery

Use Qt signals/slots with queued delivery or a thread-safe queue drained
by a UI-thread timer.

Every event should include: - Event type. - Session ID. - Entry ID where
relevant. - Timestamp. - Structured payload. - Optional error code.

### 10.4 Shutdown

On close: - If no work is active, close normally. - If work is active,
show clear options. - Do not abruptly terminate threads while they are
writing files. - Request cancellation/shutdown through the service
layer. - Wait for workers only within a controlled shutdown strategy. -
Persist session state before exit. - Record interrupted sessions for
recovery on next launch.

The application must have a defined force-exit behavior for unresponsive
workers, with a warning about possible incomplete output.

## 11. History and recovery

History is separate from temporary downloader state.

Store: - Session ID. - Archive identity. - Protected source URL or a
redacted URL plus secure secret handling. - Archive display name. -
Destination. - Creation and update timestamps. - Selection. -
Performance configuration snapshot. - Per-entry results. - Session
status. - Aggregate progress. - Error summary.

On startup: 1. Load saved sessions. 2. Identify sessions that were
active at shutdown. 3. Mark them interrupted. 4. Validate completed
output files before reuse. 5. Revalidate archive identity before
trusting old state. 6. Offer recovery, retry or start-new-session
actions.

Never assume a saved `completed` flag proves the output file exists or
is correct.

Deleting a history record must not delete extracted files. Deleting
session state and deleting output files must be separate actions with
confirmation.

## 12. Settings

### 12.1 General

-   Theme: System / Light / Dark.
-   Restore previous workspace.
-   Notifications.
-   Confirm before exit when work is active.
-   Recent URL history.
-   Clear recent URL history.

### 12.2 Output

-   Default output folder.
-   Ask for destination each session.
-   Preserve folder structure.
-   Empty folder behavior.
-   Conflict policy.
-   Temporary file cleanup policy.
-   Open output folder after completion.
-   Low disk-space warning.

### 12.3 Performance

Expose friendly controls first and advanced controls separately:

-   Parallel extraction enabled.
-   Maximum workers.
-   Batch mode enabled.
-   Maximum batch span.
-   Chunk size.
-   Speed limit.
-   Retry attempts.
-   Connection timeout.
-   Read timeout.
-   Memory-related limits, if they are real enforced backend controls.

Every setting must have: - Type. - Unit. - Default. - Valid range. -
Validation message. - Scope (global or per-session). - Whether it
applies to existing sessions. - Whether restart is required.

Do not display a setting that the backend ignores.

### 12.4 Safety

-   Maximum output size per file.
-   Maximum total selected output size.
-   Reject unsafe paths.
-   Warn about suspicious compression ratios.
-   CRC verification.
-   Overwrite confirmation.
-   Archive identity validation.
-   Optional session concurrency cap.

Backend enforcement is mandatory. UI validation alone is not a security
boundary.

## 13. Diagnostics and error handling

### 13.1 Diagnostic sections

-   Connection: HTTP status, range support, latency, redirects and host.
-   Archive: parser, ZIP/ZIP64 details, metadata validation and
    unsupported features.
-   Extraction: workers, retries, verification and per-file errors.
-   Logs: timestamped events, filtering, search, copy and export.

### 13.2 User-facing errors

Map backend exceptions and conditions to stable error codes and
actionable messages.

Examples: - Expired link: request a fresh link. - Forbidden: check
access or authorization. - Not found: verify URL. - Rate limited: wait
and retry. - Range unsupported: explain the limitation. - Invalid ZIP:
verify the source file. - Unsupported compression: identify the affected
entry. - CRC mismatch: do not mark output complete. - Output limit: stop
safely and explain the limit. - Unsafe path: block the entry. - Disk
write failure: check destination permissions and space.

Raw tracebacks must not be the primary user-facing message. Keep
technical details in an expandable panel or diagnostic report.

### 13.3 Privacy

Never include authorization headers, cookies, passwords or signed URL
query parameters in ordinary logs or exported reports.

Provide a redacted diagnostic report by default.

## 14. Backend integration boundary

The UI must not directly own downloader internals or import worker
implementation details into page widgets.

Create an application service layer:

``` text
UI
 └── Application Services
      ├── ArchiveService
      ├── DownloadService
      ├── HistoryService
      ├── SettingsService
      └── DiagnosticsService
           ├── Existing ZIP reader
           ├── Existing downloader
           └── Persistence / logging
```

### 14.1 Proposed service operations

These are proposed service APIs, not claims about current public
functions.

``` text
ArchiveService
  open_archive(url)
  get_archive_info(archive_id)
  get_entries(archive_id, query, filters)
  get_tree(archive_id)
  close_archive(archive_id)

DownloadService
  create_session(request)
  start_session(session_id)
  pause_session(session_id)
  resume_session(session_id)
  cancel_session(session_id)
  retry_failed(session_id)
  get_session(session_id)

HistoryService
  list_sessions()
  get_session_history(session_id)
  delete_history(session_id)

SettingsService
  get_settings()
  update_settings(settings)

DiagnosticsService
  get_report(session_id)
  export_report(session_id)
```

Preserve existing backend public function calls and callback signatures
when refactoring. Add adapters around them rather than silently breaking
callers.

### 14.2 Structured event format

Example:

``` json
{
  "event": "file_progress",
  "session_id": "session-id",
  "entry_id": "entry-id",
  "path": "folder/file.bin",
  "status": "downloading",
  "bytes_written": 5242880,
  "expected_bytes": 10485760,
  "percentage": 50.0,
  "speed_bytes_per_second": null,
  "timestamp": "ISO-8601 timestamp"
}
```

Other event types: - `archive_open_started` - `archive_open_completed` -
`archive_open_failed` - `session_created` - `session_started` -
`session_paused` - `session_resumed` - `session_cancelled` -
`session_completed` - `file_started` - `file_progress` -
`file_completed` - `file_failed` - `file_retrying` - `file_skipped` -
`destination_conflict` - `warning` - `diagnostic`

Use stable error codes and validated event models.

### 14.3 Compatibility

Existing downloader callbacks: -
`on_progress(filename, percentage, message)` - `on_status(message)` -
`on_done(had_errors)`

Keep them operational for existing callers. Add structured events
through an adapter or additional callback interface. Do not change
existing callback signatures unless all call sites are deliberately
migrated and tested.

## 15. Data accuracy and integrity

### 15.1 Archive identity

A URL alone is not a reliable archive identity. The content at a URL can
change or expire.

Where available, store and compare: - ETag. - Last-Modified. - Content
length. - Central-directory metadata fingerprint. - Source host and
protected URL identity.

If identity cannot be verified, do not silently reuse old completed-file
state.

### 15.2 Entry identity

Use a stable unique entry ID based on archive entry identity, such as
the central-directory entry index plus validated metadata. Do not use
filename alone.

### 15.3 Completion rule

A file is complete only after: 1. Required data has been received. 2.
Decompression has completed. 3. Output size has been checked. 4. CRC32
has been checked when available/required. 5. Destination conflict policy
has been applied. 6. Temporary output has been committed successfully.
7. Final output path has been validated.

### 15.4 Progress values

Keep these separate: - Network bytes received. - Compressed bytes
processed. - Decompressed bytes written. - Completed output bytes. -
Expected selected output bytes.

Do not use compressed network bytes as a substitute for extracted output
bytes.

If expected total size is unknown, use indeterminate progress rather
than a guessed percentage.

## 16. Security requirements

-   Treat remote archive metadata and file contents as untrusted.
-   Reject path traversal and unsafe destination paths.
-   Do not execute extracted files.
-   Do not automatically preview arbitrary content.
-   Enforce output size limits in the backend.
-   Verify CRC and output size before marking complete.
-   Apply destination conflict policy atomically where possible.
-   Do not leak signed URLs or credentials.
-   Validate all UI settings again in the backend.
-   Handle malformed ZIP metadata without crashing the UI.
-   Bound memory use for event queues, archive models and preview
    features.

## 17. Recommended project structure

The exact existing backend module names can be retained. This is a
target organization, not a requirement to rename the user's current
files.

``` text
ZipOpener/
├── app/
│   ├── main.py
│   ├── bootstrap.py
│   └── application.py
├── ui/
│   ├── main_window.py
│   ├── navigation/
│   ├── pages/
│   │   ├── archive_explorer/
│   │   ├── downloads/
│   │   ├── history/
│   │   ├── diagnostics/
│   │   └── settings/
│   ├── models/
│   │   ├── archive_tree_model.py
│   │   ├── archive_table_model.py
│   │   └── download_table_model.py
│   ├── delegates/
│   │   ├── progress_delegate.py
│   │   └── status_delegate.py
│   ├── dialogs/
│   └── themes/
├── services/
│   ├── archive_service.py
│   ├── download_service.py
│   ├── history_service.py
│   ├── settings_service.py
│   └── diagnostics_service.py
├── backend/
│   ├── zip_reader.py
│   └── downloader.py
├── models/
│   ├── archive.py
│   ├── entry.py
│   ├── session.py
│   ├── events.py
│   └── settings.py
├── persistence/
│   ├── state_store.py
│   └── history_store.py
├── resources/
│   ├── icons/
│   └── themes/
├── tests/
│   ├── ui/
│   ├── services/
│   ├── performance/
│   └── packaging/
├── licenses/
├── pyproject.toml
├── pysidedeploy.spec
└── README.md
```

Do not duplicate existing backend modules merely to match this example.
Keep the current implementation intact behind adapters until a tested
refactor is planned.

## 18. Testing strategy

### 18.1 Functional tests

-   Open a valid remote ZIP.
-   Open ZIP64 archive.
-   Handle range-supported and range-unsupported servers.
-   Handle expired, forbidden, missing and rate-limited URLs.
-   Browse files and folders.
-   Search and sort.
-   Select individual files and folders.
-   Extract selected files.
-   Pause, resume and cancel.
-   Retry failed entries.
-   Handle destination conflicts.
-   Verify CRC and output size.
-   Persist and reload history.
-   Recover interrupted sessions.
-   Switch themes.

### 18.2 Performance tests

Build a deterministic synthetic archive fixture with: - 500 entries. -
5,000 entries. - A larger stress fixture selected based on available
test memory.

Build a progress-event simulator that generates: - A burst affecting 200
distinct file rows. - A burst affecting 500 distinct file rows. -
Repeated updates to the same 200--500 entries. - Mixed progress and
terminal events.

Measure: - Time to populate the model. - Time to apply a batch. - UI
event latency. - Event queue depth. - Memory usage. - CPU usage. -
Responsiveness of controls during updates. - Sorting/filtering
responsiveness.

Initial performance goals (validate on documented reference hardware): -
500 visible rows without per-row widgets. - Progress changes coalesced
and applied in bounded batches. - No unbounded event queue growth. - No
full table rebuild per progress event. - Pause/cancel/navigation remain
responsive during progress bursts.

Do not use arbitrary performance numbers as guarantees. Record the
hardware, OS, Python/PySide6 versions, archive fixture and event rate
for every benchmark.

### 18.3 Packaging tests

-   Clean Windows VM without Python.
-   No installed Qt.
-   Portable ZIP extracted to a path with spaces.
-   Portable ZIP extracted to a non-system drive.
-   Read-only application folder.
-   Writable user data fallback.
-   Missing network.
-   Firewall/proxy restrictions.
-   Application shutdown during active work.
-   Relaunch and session recovery.

## 19. Implementation phases

### Phase 1 --- Desktop foundation

-   PySide6 application shell.
-   Navigation.
-   Theme system.
-   Settings storage.
-   Logging.
-   Packaging proof-of-concept.

### Phase 2 --- Archive Explorer

-   URL workflow.
-   Archive metadata service.
-   Tree model.
-   Table model.
-   Search, sort and selection.
-   Duplicate-entry-safe IDs.

### Phase 3 --- Extraction setup

-   Destination selection.
-   Conflict policy.
-   Selection summary.
-   Backend validation.

### Phase 4 --- Download Manager

-   Session controls.
-   Per-file table.
-   Structured events.
-   Event coalescing.
-   Progress delegates.
-   Performance benchmark.

### Phase 5 --- History and recovery

-   Persistent session records.
-   Output validation.
-   Archive identity validation.
-   Interrupted-session workflow.

### Phase 6 --- Diagnostics and safety

-   Error mapping.
-   Diagnostic export.
-   URL redaction.
-   Safety settings.
-   Output and path validation.

### Phase 7 --- Release packaging

-   Standalone Nuitka build.
-   Portable ZIP.
-   Optional one-file build.
-   Clean-machine tests.
-   License and dependency audit.

## 20. Release acceptance checklist

### Framework and packaging

-   [ ] PySide6 + Qt Widgets is used.
-   [ ] No embedded browser runtime is required.
-   [ ] Portable ZIP is the primary distribution.
-   [ ] User does not need Python or Qt installed.
-   [ ] Clean-machine Windows test passes.
-   [ ] Required Qt plugins and libraries are bundled.
-   [ ] License notices are included.

### UI performance

-   [ ] Archive and download lists use Qt models/views.
-   [ ] No widget-per-file rows.
-   [ ] 500 visible download rows are supported.
-   [ ] 200--500 file progress bursts are coalesced.
-   [ ] Only affected rows are updated.
-   [ ] Terminal events are never lost.
-   [ ] Event queue is bounded.
-   [ ] UI controls remain responsive under load.
-   [ ] Performance is benchmarked and recorded.

### Archive Explorer

-   [ ] Remote archive open stages are visible.
-   [ ] Unknown values are not shown as zero.
-   [ ] File/folder browsing works.
-   [ ] Search and sorting work.
-   [ ] Duplicate entries remain distinct.
-   [ ] Selection is stable across sorting/filtering.
-   [ ] Extraction preview is accurate.

### Extraction

-   [ ] Destination is shown before start.
-   [ ] Conflict policy is enforced by backend.
-   [ ] Unsafe paths are rejected.
-   [ ] Output size and CRC are checked.
-   [ ] Completion is reported only after commit.
-   [ ] Pause/resume terminology is accurate.
-   [ ] Failures have actionable messages.

### History and settings

-   [ ] History survives restart.
-   [ ] Interrupted sessions are identified.
-   [ ] Completed output is revalidated.
-   [ ] History deletion does not delete extracted files.
-   [ ] Theme preference persists.
-   [ ] Performance settings are validated and applied.

### Diagnostics and privacy

-   [ ] Logs have timestamps and useful error codes.
-   [ ] Diagnostic export redacts secrets.
-   [ ] Raw tracebacks are not the primary error UI.
-   [ ] Credentials and signed URLs are not exposed by default.

## 21. Non-negotiable implementation rules

1.  Use PySide6 with Qt Widgets for the first desktop implementation.
2.  Use `QTableView`/`QTreeView` and custom models for large
    collections.
3.  Never create a widget for every file row.
4.  Never mutate Qt widgets or models from worker threads.
5.  Never rebuild the entire table for a progress event.
6.  Coalesce high-frequency progress updates by stable entry ID.
7.  Never drop terminal state transitions.
8.  Never allow an unbounded progress event queue.
9.  Never treat filename alone as an entry identifier.
10. Never treat URL alone as archive identity.
11. Never mark a file complete before verification and commit.
12. Never silently overwrite an existing destination.
13. Never display unknown data as a verified value.
14. Never claim byte-level resume unless it is actually implemented.
15. Never expose credentials or signed URL parameters in logs.
16. Never display settings that the backend does not enforce.
17. Keep the backend independent of the UI framework.
18. Preserve existing backend public calls through adapters and
    compatibility tests.

## 22. Technical references

Use current official documentation during implementation:

-   Qt for Python / PySide6: https://doc.qt.io/qtforpython-6/
-   PySide6 deployment: https://doc.qt.io/qtforpython-6/deployment/
-   `pyside6-deploy`:
    https://doc.qt.io/qtforpython-6/deployment/deployment-pyside6-deploy.html
-   Qt model/view programming:
    https://doc.qt.io/qt-6/model-view-programming.html
-   Qt licensing: https://doc.qt.io/qt-6/licensing.html

Framework and packaging details can change between Qt releases. Pin and
test a known compatible Python, PySide6 and deployment-tool version for
each release.

------------------------------------------------------------------------

**Final decision:** Build ZipOpener using **PySide6 + Qt Widgets**, with
**Nuitka through `pyside6-deploy`**, distributing a **standalone
portable ZIP** first and a **one-file executable** only as an optional
secondary build. The large-list UI must use Qt's model/view architecture
and batched/coalesced progress updates.
