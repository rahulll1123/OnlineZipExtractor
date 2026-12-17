"""Functional tests for backend, adapters, services, safety, conflict policy, and history."""
from __future__ import annotations

import json
import os
import zipfile

import pytest

from backend.downloader import DownloadSession
from backend.logger import get_log_buffer
from backend.security import redact_url
from backend.zip_reader import (
    ArchiveExpiredError,
    ArchiveForbiddenError,
    ArchiveNotFoundError,
    RateLimitError,
    inspect_remote_zip,
    list_remote_zip,
)
from models.archive import ArchiveModel
from persistence.history_store import HistoryStore
from persistence.paths import resolve_data_paths
from persistence.settings_store import SettingsStore
from services.archive_service import ArchiveService
from services.diagnostics_service import DiagnosticsService
from services.download_service import DownloadService
from services.event_bus import EventCoalescingBus
from services.history_service import HistoryService
from services.settings_service import SettingsService
from tests.conftest import build_zip64_synthetic_bytes, build_zip_bytes


def _wait_session_done(service: DownloadService, session_id: str, timeout: float = 10.0):
    backend = service._backends[session_id]
    assert backend.wait(timeout=timeout), "Session did not finish in time"


def test_open_zip_and_zip64_and_http_errors(range_server):
    zip_data = build_zip_bytes([
        ("folder/", b"", zipfile.ZIP_STORED),
        ("folder/hello.txt", b"Hello remote zip!" * 100, zipfile.ZIP_DEFLATED),
        ("folder/sub/raw.bin", b"0123456789" * 50, zipfile.ZIP_STORED),
    ])
    z64_data = build_zip64_synthetic_bytes()

    url_ok = range_server.add_route("/sample.zip", zip_data, etag='"v1"', last_modified="Mon, 01 Jan 2026 00:00:00 GMT")
    url_64 = range_server.add_route("/zip64.zip", z64_data, etag='"z64"')
    url_410 = range_server.add_route("/expired.zip", status=410)
    url_403 = range_server.add_route("/forbidden.zip", status=403)
    url_404 = range_server.add_route("/missing.zip", status=404)
    url_429 = range_server.add_route("/ratelimit.zip", status=429)

    # Legacy API compatibility
    legacy_entries = list_remote_zip(url_ok)
    assert len(legacy_entries) == 3

    # Stage-emitting inspection API
    stages: list[str] = []
    insp = inspect_remote_zip(url_ok + "?sig=supersecret&token=abc", on_stage=lambda k, _m: stages.append(k))
    assert "connecting" in stages
    assert "reading_metadata" in stages
    assert "ready" in stages
    assert insp.range_supported is True
    assert insp.zip64 is False
    assert insp.etag == '"v1"'
    assert "supersecret" not in insp.source_url_redacted

    # Verify logs did not leak secret token
    log_text = "\n".join(r.message for r in get_log_buffer().get_records())
    assert "supersecret" not in log_text

    # ZIP64
    insp64 = inspect_remote_zip(url_64)
    assert insp64.zip64 is True
    assert insp64.file_count == 2

    # HTTP errors
    with pytest.raises(ArchiveExpiredError):
        inspect_remote_zip(url_410)
    with pytest.raises(ArchiveForbiddenError):
        inspect_remote_zip(url_403)
    with pytest.raises(ArchiveNotFoundError):
        inspect_remote_zip(url_404)
    with pytest.raises(RateLimitError):
        inspect_remote_zip(url_429)


def test_range_unsupported_server_handled_safely(range_server):
    # Small archive on a 200-only server still inspects within safety limit;
    # DownloadSession must refuse 200-only server during member extraction!
    zip_data = build_zip_bytes([("a.txt", b"abc" * 50, zipfile.ZIP_DEFLATED)])
    url_200 = range_server.add_route("/norange.zip", zip_data, range_supported=False)
    insp = inspect_remote_zip(url_200)
    assert insp.range_supported is False


def test_extraction_conflict_policies_safety_and_history(range_server, tmp_path):
    zip_data = build_zip_bytes([
        ("docs/", b"", zipfile.ZIP_STORED),
        ("docs/a.txt", b"Alpha content", zipfile.ZIP_DEFLATED),
        ("docs/b.txt", b"Beta content", zipfile.ZIP_STORED),
        ("../../evil.txt", b"bad", zipfile.ZIP_STORED),
    ])
    url = range_server.add_route("/pack.zip", zip_data, etag='"etag-1"')

    data_dir = tmp_path / "app_data"
    out_dir = tmp_path / "output"
    paths = resolve_data_paths(str(data_dir))
    bus = EventCoalescingBus()
    settings_svc = SettingsService(paths, SettingsStore(paths.settings_file))
    history_store = HistoryStore(paths.history_file)
    history_svc = HistoryService(history_store)
    dl_svc = DownloadService(paths, settings_svc, history_store, bus)
    diag_svc = DiagnosticsService(paths, dl_svc, bus)

    insp = inspect_remote_zip(url)
    archive = ArchiveModel.from_inspection("arc-1", url, insp)
    diag_svc.set_current_archive(archive)

    # Pre-create destination file to test conflict policies
    (out_dir / "docs").mkdir(parents=True, exist_ok=True)
    (out_dir / "docs" / "a.txt").write_text("EXISTING", encoding="utf-8")

    # 1. Policy "ask" without resolver MUST NOT overwrite existing file
    rec_ask = dl_svc.create_session(
        archive,
        [e.entry_id for e in archive.entries if e.name in ("a.txt", "b.txt")],
        str(out_dir),
        conflict_policy="ask",
    )
    dl_svc.start_session(rec_ask.session_id)
    _wait_session_done(dl_svc, rec_ask.session_id)
    assert (out_dir / "docs" / "a.txt").read_text(encoding="utf-8") == "EXISTING"
    assert (out_dir / "docs" / "b.txt").read_text(encoding="utf-8") == "Beta content"
    assert dl_svc.get_session(rec_ask.session_id).failed_count == 1

    # 2. Policy "rename" creates docs/a (1).txt
    rec_ren = dl_svc.create_session(
        archive,
        [e.entry_id for e in archive.entries if e.name == "a.txt"],
        str(out_dir),
        conflict_policy="rename",
    )
    dl_svc.start_session(rec_ren.session_id)
    _wait_session_done(dl_svc, rec_ren.session_id)
    assert (out_dir / "docs" / "a.txt").read_text(encoding="utf-8") == "EXISTING"
    assert (out_dir / "docs" / "a (1).txt").read_text(encoding="utf-8") == "Alpha content"

    # 3. Unsafe traversal path rejected by preflight AND backend
    evil_entries = [e for e in archive.entries if "evil" in e.filename]
    preflight = dl_svc.check_preflight(
        archive, evil_entries, str(out_dir), preserve_structure=True, create_empty_folders=False
    )
    assert not preflight.ok
    rec_evil = dl_svc.create_session(
        archive, [evil_entries[0].entry_id], str(out_dir), conflict_policy="overwrite"
    )
    dl_svc.start_session(rec_evil.session_id)
    _wait_session_done(dl_svc, rec_evil.session_id)
    assert dl_svc.get_session(rec_evil.session_id).failed_count == 1

    # 4. History output validation detects deleted output file
    val_ok = history_svc.validate_session_outputs(rec_ren.session_id)
    assert val_ok.verified_complete == 1
    (out_dir / "docs" / "a (1).txt").unlink()
    val_missing = history_svc.validate_session_outputs(rec_ren.session_id)
    assert val_missing.missing_or_mismatch == 1

    # 5. Deleting history record does NOT delete extracted output files
    history_svc.delete_history(rec_ask.session_id)
    assert (out_dir / "docs" / "b.txt").exists()

    # 6. Export redacted diagnostic report
    report_path = tmp_path / "diag.json"
    diag_svc.export_report(str(report_path), rec_ren.session_id)
    rep = json.loads(report_path.read_text(encoding="utf-8"))
    assert rep["redacted"] is True


def test_crc_mismatch_and_encrypted_entry_blocked(range_server, tmp_path):
    zip_data = build_zip_bytes(
        [
            ("bad_crc.txt", b"Corrupt me", zipfile.ZIP_DEFLATED),
            ("secret.txt", b"Encrypted bytes", zipfile.ZIP_STORED),
        ],
        corrupt_crc_for="bad_crc.txt",
        encrypt_flag_for="secret.txt",
    )
    url = range_server.add_route("/bad.zip", zip_data)
    out_dir = tmp_path / "out"
    paths = resolve_data_paths(str(tmp_path / "data"))
    bus = EventCoalescingBus()
    settings_svc = SettingsService(paths, SettingsStore(paths.settings_file))
    s = settings_svc.get_settings()
    s.max_retries = 1
    assert settings_svc.update_settings(s) == {}
    dl_svc = DownloadService(paths, settings_svc, HistoryStore(paths.history_file), bus)

    insp = inspect_remote_zip(url)
    archive = ArchiveModel.from_inspection("arc-bad", url, insp)
    rec = dl_svc.create_session(archive, [e.entry_id for e in archive.entries], str(out_dir), conflict_policy="overwrite")
    dl_svc.start_session(rec.session_id)
    _wait_session_done(dl_svc, rec.session_id)

    final_rec = dl_svc.get_session(rec.session_id)
    assert final_rec.failed_count == 2
    codes = {f.error_code for f in final_rec.files.values()}
    assert "CRC_MISMATCH" in codes
    assert "UNSUPPORTED_ENCRYPTED_ENTRY" in codes
    assert not (out_dir / "bad_crc.txt").exists()
    assert not (out_dir / "bad_crc.txt.part").exists()


def test_legacy_download_session_api_preserved(range_server, tmp_path):
    zip_data = build_zip_bytes([("hello.txt", b"Legacy API OK", zipfile.ZIP_DEFLATED)])
    url = range_server.add_route("/legacy.zip", zip_data)
    entries = list_remote_zip(url)
    progress_calls = []
    status_calls = []
    done_calls = []

    sess = DownloadSession(
        url,
        str(tmp_path / "out"),
        entries,
        on_progress=lambda f, p, m: progress_calls.append((f, p, m)),
        on_status=lambda s: status_calls.append(s),
        on_done=lambda err: done_calls.append(err),
        conflict_policy="overwrite",
    )
    sess.start(["hello.txt"])
    assert sess.wait(timeout=10.0)
    assert done_calls == [False]
    assert (tmp_path / "out" / "hello.txt").read_text(encoding="utf-8") == "Legacy API OK"
    sess.close()


def test_interrupted_startup_recovery_and_redaction(tmp_path):
    paths = resolve_data_paths(str(tmp_path / "data"))
    store = HistoryStore(paths.history_file)
    from models.session import DownloadSessionRecord, SessionFileRecord

    rec = DownloadSessionRecord(
        session_id="ses-old",
        archive_id="arc-old",
        archive_name="old.zip",
        url_redacted=redact_url("https://user:pass@cdn.example.com/old.zip?sig=123"),
        archive_identity={"cd_fingerprint": "abc"},
        destination_dir=str(tmp_path / "out"),
        state="running",
        created_at="2026-01-01T00:00:00",
        updated_at="2026-01-01T00:01:00",
        files={"e-0": SessionFileRecord("e-0", "f.txt", "f.txt", status="downloading", expected_bytes=100)},
    )
    store.upsert_session(rec)
    svc = HistoryService(store)
    interrupted = svc.startup_recover_interrupted()
    assert len(interrupted) == 1
    assert interrupted[0].state == "interrupted"
    assert interrupted[0].interrupted_on_exit is True
    assert interrupted[0].files["e-0"].status == "cancelled"


def test_pause_resume_cancel_and_retry_failed(range_server, tmp_path):
    zip_data = build_zip_bytes([
        ("f1.txt", b"File 1 data " * 50, zipfile.ZIP_DEFLATED),
        ("f2.txt", b"File 2 data " * 50, zipfile.ZIP_DEFLATED),
    ])
    url = range_server.add_route("/pause.zip", zip_data)
    out_dir = tmp_path / "out dir with spaces"
    paths = resolve_data_paths(str(tmp_path / "data with spaces"))
    bus = EventCoalescingBus()
    settings_svc = SettingsService(paths, SettingsStore(paths.settings_file))
    s = settings_svc.get_settings()
    s.max_retries = 0
    settings_svc.update_settings(s)
    dl_svc = DownloadService(paths, settings_svc, HistoryStore(paths.history_file), bus)

    insp = inspect_remote_zip(url)
    archive = ArchiveModel.from_inspection("arc-p", url, insp)

    # Start, pause, resume
    rec = dl_svc.create_session(archive, [e.entry_id for e in archive.entries], str(out_dir), conflict_policy="overwrite")
    dl_svc.start_session(rec.session_id)
    dl_svc.pause_session(rec.session_id)
    assert dl_svc._backends[rec.session_id].is_paused() is True
    dl_svc.resume_session(rec.session_id)
    assert dl_svc._backends[rec.session_id].is_paused() is False
    _wait_session_done(dl_svc, rec.session_id)
    assert dl_svc.get_session(rec.session_id).completed_count == 2

    # Simulate failed entry and test retry_failed when route is restored
    range_server.add_route("/flaky.zip", status=404)
    # Create session from earlier valid archive pointing to a failing URL first
    bad_archive = ArchiveModel.from_inspection("arc-flaky", range_server.url("/flaky.zip"), insp)
    rec2 = dl_svc.create_session(bad_archive, [e.entry_id for e in bad_archive.entries], str(out_dir / "retry"), conflict_policy="overwrite")
    dl_svc.start_session(rec2.session_id)
    _wait_session_done(dl_svc, rec2.session_id)
    assert dl_svc.get_session(rec2.session_id).failed_count == 2

    # Restore route and retry_failed
    range_server.add_route("/flaky.zip", zip_data)
    dl_svc.retry_failed(rec2.session_id)
    _wait_session_done(dl_svc, rec2.session_id)
    assert dl_svc.get_session(rec2.session_id).completed_count == 2
    assert (out_dir / "retry" / "f1.txt").exists()


def test_readonly_app_dir_falls_back_to_user_profile(monkeypatch, tmp_path):
    from persistence import paths as pmod
    monkeypatch.setattr(pmod, "get_app_dir", lambda: str(tmp_path / "readonly_app"))
    monkeypatch.setattr(pmod, "_test_dir_writable", lambda _p: (False, "Access denied"))
    monkeypatch.setattr(pmod, "get_user_profile_data_dir", lambda: str(tmp_path / "user_profile_data"))
    resolved = pmod.resolve_data_paths()
    assert resolved.is_portable is False
    assert resolved.data_dir == str(tmp_path / "user_profile_data")
    assert "Access denied" in resolved.fallback_reason


def test_content_disposition_head_folder_and_history_grouping(range_server, tmp_path):
    zip_data = build_zip_bytes([("readme.txt", b"Hello", zipfile.ZIP_DEFLATED)])
    url = range_server.add_route(
        "/ag1.eyJhcyl6MTMzMzUsImMiOjTV",
        zip_data,
        content_disposition='attachment; filename="WallpaperPack-v2.zip"',
    )
    insp = inspect_remote_zip(url)
    assert insp.display_name == "WallpaperPack-v2.zip"
    assert insp.head_folder_name == "WallpaperPack-v2"

    from services.download_service import resolve_archive_destination
    assert resolve_archive_destination(str(tmp_path), insp.head_folder_name, True) == str(tmp_path / "WallpaperPack-v2")
    # Avoid double-nesting if destination already ends with head folder
    assert resolve_archive_destination(str(tmp_path / "WallpaperPack-v2"), insp.head_folder_name, True) == str(tmp_path / "WallpaperPack-v2")

    # Grouping repeated sessions for same archive/link
    paths = resolve_data_paths(str(tmp_path / "data"))
    bus = EventCoalescingBus()
    settings_svc = SettingsService(paths, SettingsStore(paths.settings_file))
    hist_store = HistoryStore(paths.history_file)
    hist_svc = HistoryService(hist_store)
    dl_svc = DownloadService(paths, settings_svc, hist_store, bus)

    arc = ArchiveModel.from_inspection("arc-cd", url, insp)
    s1 = dl_svc.create_session(arc, [e.entry_id for e in arc.entries], str(tmp_path / "WallpaperPack-v2"), conflict_policy="overwrite")
    s2 = dl_svc.create_session(arc, [e.entry_id for e in arc.entries], str(tmp_path / "WallpaperPack-v2"), conflict_policy="overwrite")
    groups = hist_svc.grouped_sessions()
    assert len(groups) == 1
    assert len(groups[0][1]) == 2
    assert {s1.session_id, s2.session_id} == {r.session_id for r in groups[0][1]}


def test_batch_preplanning_ignores_directories_and_zip_bomb_limits(tmp_path):
    from backend.downloader import DownloadConfig, _safe_output_limit
    from backend.zip_reader import ZipEntry

    # 1. User's zip-bomb behavior: known expected_size <= max_uncompressed_member_bytes succeeds even if ratio > 150
    cfg = DownloadConfig(max_uncompressed_member_bytes=10 * 1024 * 1024, max_compression_ratio=150)
    assert _safe_output_limit(compressed_size=100, expected_size=500_000, config=cfg) == 500_000
    # Known expected_size > max_uncompressed_member_bytes is rejected
    with pytest.raises(ValueError):
        _safe_output_limit(compressed_size=100, expected_size=20 * 1024 * 1024, config=cfg)
    # Unknown expected_size == 0 falls back to ratio guard when enabled
    assert _safe_output_limit(compressed_size=100, expected_size=0, config=cfg) == 15_000

    # 2. Pre-planned batching keeps adjacent small files together even with directory entries in between
    entries = [
        ZipEntry("dir1/", 0, 0, 0, True, header_offset=0, raw_span=35, entry_index=0),
        ZipEntry("dir1/a.txt", 100, 60, 1, False, header_offset=35, raw_span=95, entry_index=1),
        ZipEntry("dir1/sub/", 0, 0, 0, True, header_offset=130, raw_span=39, entry_index=2),
        ZipEntry("dir1/sub/b.txt", 120, 70, 2, False, header_offset=169, raw_span=105, entry_index=3),
    ]
    sess = DownloadSession(
        "http://127.0.0.1/test.zip",
        str(tmp_path),
        entries,
        on_progress=lambda *_: None,
        on_status=lambda *_: None,
        on_done=lambda *_: None,
        batching=True,
        parallel=True,
        max_workers=4,
    )
    sess._use_entry_ids = True
    jobs = sess._plan_jobs([e.entry_id for e in entries])
    # Both files must be coalesced into ONE HTTP batch job despite dir1/sub/ sitting at offset 130 between them!
    file_jobs = [j for j in jobs if not sess._resolve_entry(j[0]).is_dir]
    assert len(file_jobs) == 1
    assert len(file_jobs[0]) == 2
    assert sess.last_plan_summary["requests_saved"] == 1
    sess.close()


def test_network_concurrency_probe_and_single_thread_rationale(range_server, tmp_path):
    # 1. Server limited to 1 concurrent connection -> probe detects network_allowed_workers == 1
    files_small = [(f"p/f{i:02d}.txt", f"payload-{i}-".encode() * 40, zipfile.ZIP_STORED) for i in range(6)]
    zip_small = build_zip_bytes(files_small)
    url_limited = range_server.add_route("/limited1.zip", zip_small, max_concurrent=1)

    insp = inspect_remote_zip(url_limited)
    archive = ArchiveModel.from_inspection("arc-lim", url_limited, insp)

    paths = resolve_data_paths(str(tmp_path / "data"))
    bus = EventCoalescingBus()
    settings_svc = SettingsService(paths, SettingsStore(paths.settings_file))
    s = settings_svc.get_settings()
    s.max_workers = 4
    s.conflict_policy = "overwrite"
    settings_svc.update_settings(s)

    dl_svc = DownloadService(paths, settings_svc, HistoryStore(paths.history_file), bus)
    rec = dl_svc.create_session(archive, [e.entry_id for e in archive.entries], str(tmp_path / "out_lim"))
    dl_svc.start_session(rec.session_id)
    _wait_session_done(dl_svc, rec.session_id)

    final_rec = dl_svc.get_session(rec.session_id)
    plan = final_rec.execution_plan
    assert plan
    assert plan["network_allowed_workers"] == 1
    assert plan["effective_workers"] == 1
    assert plan["single_thread_reasons"]
    assert len(plan["threads"]) == 1
    assert plan["threads"][0]["jobs"][0]["kind"] == "batch"
    assert len(plan["threads"][0]["jobs"][0]["files"]) == 6

    # 2. Server allowing multiple threads + multi-job batching assigns threads & explains plan cleanly
    files_multi = [(f"m/chunk_{i:02d}.bin", bytes([65 + (i % 26)]) * (320 * 1024), zipfile.ZIP_STORED) for i in range(10)]
    zip_multi = build_zip_bytes(files_multi)
    url_ok = range_server.add_route("/multi.zip", zip_multi)
    insp_m = inspect_remote_zip(url_ok)
    archive_m = ArchiveModel.from_inspection("arc-multi", url_ok, insp_m)

    rec_m = dl_svc.create_session(archive_m, [e.entry_id for e in archive_m.entries], str(tmp_path / "out_multi"))
    dl_svc.start_session(rec_m.session_id)
    _wait_session_done(dl_svc, rec_m.session_id)

    plan_m = dl_svc.get_session(rec_m.session_id).execution_plan
    assert plan_m["network_allowed_workers"] == 4
    assert plan_m["effective_workers"] >= 2
    assert len(plan_m["threads"]) == plan_m["effective_workers"]
    assigned_files = sum(t["file_count"] for t in plan_m["threads"])
    assert assigned_files == 10
