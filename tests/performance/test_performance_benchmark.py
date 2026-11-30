"""Performance benchmark tests for large archive listings & 200-500 file event bursts."""
from __future__ import annotations

import platform
import sys
import time
import tracemalloc

import PySide6

from backend.zip_reader import ZipEntry
from models.entry import ArchiveEntryModel
from models.events import StructuredEvent
from models.session import SessionFileRecord
from services.event_bus import EventCoalescingBus
from ui.models.archive_table_model import ArchiveFilterProxyModel, ArchiveTableModel
from ui.models.archive_tree_model import ArchiveTreeModel
from ui.models.download_table_model import DownloadFilterProxyModel, DownloadTableModel


def _synthetic_entries(count: int) -> list[ArchiveEntryModel]:
    entries = []
    for i in range(count):
        folder = f"group_{i // 50}/sub_{i % 10}"
        raw = ZipEntry(
            filename=f"{folder}/file_{i:05d}.bin",
            file_size=1024 * (1 + (i % 500)),
            compress_size=512 * (1 + (i % 500)),
            crc32=(0x100000 + i) & 0xFFFFFFFF,
            is_dir=False,
            header_offset=i * 1024,
            raw_span=900,
            compress_type=8,
            entry_index=i,
            flags=0,
        )
        entries.append(ArchiveEntryModel.from_zip_entry(raw, i))
    return entries


def test_large_archive_listing_500_and_5000_entries(qapp):
    for count in (500, 5000):
        entries = _synthetic_entries(count)
        table_model = ArchiveTableModel()
        proxy = ArchiveFilterProxyModel()
        proxy.setSourceModel(table_model)
        tree_model = ArchiveTreeModel()

        t0 = time.perf_counter()
        table_model.set_entries(entries)
        tree_model.set_entries(f"synthetic_{count}.zip", entries)
        populate_ms = (time.perf_counter() - t0) * 1000.0

        t1 = time.perf_counter()
        proxy.set_filters(search_text="file_001")
        filter_ms = (time.perf_counter() - t1) * 1000.0

        assert table_model.rowCount() == count
        assert populate_ms < 2500.0, f"Populating {count} entries took {populate_ms:.1f}ms"
        assert filter_ms < 500.0, f"Filtering {count} entries took {filter_ms:.1f}ms"
        print(
            f"\n[Archive Benchmark] count={count} os={platform.system()} python={sys.version.split()[0]} "
            f"pyside6={PySide6.__version__} populate_ms={populate_ms:.2f} filter_ms={filter_ms:.2f}"
        )


def test_500_row_progress_burst_coalescing_and_terminal_preservation(qapp):
    tracemalloc.start()
    bus = EventCoalescingBus(max_progress_slots=5000, max_terminal_events=20000)
    records = [
        SessionFileRecord(
            entry_id=f"e-{i}",
            path=f"dir/file_{i:04d}.bin",
            name=f"file_{i:04d}.bin",
            status="downloading",
            expected_bytes=10_000_000,
        )
        for i in range(500)
    ]
    model = DownloadTableModel()
    proxy = DownloadFilterProxyModel()
    proxy.setSourceModel(model)
    model.set_records(records)

    data_changed_calls = []
    model.dataChanged.connect(lambda tl, br, _r=None: data_changed_calls.append((tl.row(), br.row())))

    # Burst: 20 repeated progress updates across all 500 distinct files = 10,000 progress events
    # plus 100 terminal file_completed events!
    t_pub_start = time.perf_counter()
    for step in range(1, 21):
        pct = step * 4.5
        for i in range(500):
            bus.publish(
                StructuredEvent(
                    event="file_progress",
                    session_id="bench-ses",
                    entry_id=f"e-{i}",
                    path=f"dir/file_{i:04d}.bin",
                    status="downloading",
                    bytes_written=int(10_000_000 * (pct / 100.0)),
                    expected_bytes=10_000_000,
                    percentage=pct,
                )
            )
    for i in range(100):
        bus.publish(
            StructuredEvent(
                event="file_completed",
                session_id="bench-ses",
                entry_id=f"e-{i}",
                path=f"dir/file_{i:04d}.bin",
                status="completed",
                bytes_written=10_000_000,
                expected_bytes=10_000_000,
                percentage=100.0,
            )
        )
    pub_ms = (time.perf_counter() - t_pub_start) * 1000.0

    metrics_before_flush = bus.metrics()
    # Queue remained strictly bounded: 400 still-downloading progress slots (100 completed removed stale progress), 9,500 coalesced!
    assert metrics_before_flush.current_progress_depth == 400
    assert metrics_before_flush.coalesced_progress_count == 9500
    assert metrics_before_flush.current_terminal_depth == 100
    assert metrics_before_flush.dropped_progress_count == 0

    t_flush_start = time.perf_counter()
    batch = bus.drain_batch(max_terminal=500, max_progress=500)
    applied = model.apply_events(batch)
    flush_ms = (time.perf_counter() - t_flush_start) * 1000.0

    _cur, peak_mem = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert applied == 500
    assert bus.pending_count() == 0
    # Verify all 100 terminal completion events survived and updated the first 100 rows!
    for i in range(100):
        assert model.record_at(i).status == "completed"
        assert model.record_at(i).percentage == 100.0
    # Remaining 400 rows received latest progress (90.0%)
    assert model.record_at(499).percentage == 90.0
    assert flush_ms < 500.0, f"Applying 500 coalesced updates took {flush_ms:.1f}ms"
    print(
        f"\n[Burst Benchmark] events=10100 coalesced={metrics_before_flush.coalesced_progress_count} "
        f"max_q={metrics_before_flush.max_queue_depth} pub_ms={pub_ms:.2f} flush_ms={flush_ms:.2f} "
        f"peak_kb={peak_mem / 1024:.1f} dataChanged_emissions={len(data_changed_calls)}"
    )
