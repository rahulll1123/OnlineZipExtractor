"""High-performance, resumable remote-ZIP member downloader.

Drop-in replacement for the original backend/downloader.py. Public function names,
DownloadSession constructor arguments, callbacks and methods are retained.

The implementation is intentionally kept in one file for hot-swapping. Internals
are separated into small components (configuration, HTTP, state, control, metrics,
output and decompression) so they can later be moved into modules without changing
callers.
"""
from __future__ import annotations

import bz2
import concurrent.futures
from collections import deque
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
import hashlib
import json
import lzma
import os
import re
import socket
import struct
import tempfile
import threading
import time
import traceback
import zlib
from typing import Callable, Optional, Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection
from urllib3.util import Retry

try:
    import zstandard as zstd
    HAS_ZSTD = True
except ImportError:
    zstd = None
    HAS_ZSTD = False

from backend.errors import (
    DestinationConflictError,
    EncryptedEntryError,
    OutputLimitError,
    UnsafePathError,
    VerificationError,
    map_exception,
)
from backend.logger import get_logger
from backend.security import (
    make_unique_path,
    redact_url,
    resolve_safe_member_path,
)
from backend.zip_reader import ZipEntry, human_size

log = get_logger()

# Backward-compatible module constants.
DEFAULT_MAX_BATCH_BYTES = 32 * 1024 * 1024
LARGE_FILE_THRESHOLD = 8 * 1024 * 1024
MAX_GAP_BYTES = 512 * 1024
DEFAULT_CHUNK_BYTES = 2 * 1024 * 1024
DEFAULT_WORKERS = 6
PK_LOCAL_SIG = 0x04034B50
MAX_RETRIES = 3
RETRY_DELAYS = [2, 5, 10]
MAX_UNCOMPRESSED_MEMBER_BYTES = 50 * 1024 * 1024 * 1024
MAX_COMPRESSION_RATIO = 150


@dataclass(frozen=True)
class DownloadConfig:
    max_workers: int = DEFAULT_WORKERS
    max_batch_bytes: int = DEFAULT_MAX_BATCH_BYTES
    chunk_size_bytes: int = DEFAULT_CHUNK_BYTES
    large_file_threshold: int = LARGE_FILE_THRESHOLD
    max_gap_bytes: int = MAX_GAP_BYTES
    max_retries: int = MAX_RETRIES
    retry_delays: tuple[int, ...] = tuple(RETRY_DELAYS)
    max_uncompressed_member_bytes: int = MAX_UNCOMPRESSED_MEMBER_BYTES
    max_total_output_bytes: int = 0  # 0 = unlimited
    max_compression_ratio: int = MAX_COMPRESSION_RATIO
    batch_memory_limit: int = 8 * 1024 * 1024
    connect_timeout: int = 15
    read_timeout: int = 60
    conflict_policy: str = "ask"  # ask | skip | rename | overwrite
    preserve_folder_structure: bool = True
    create_empty_folders: bool = False
    verify_crc: bool = True
    cleanup_temp_on_cancel: bool = True


@dataclass
class ZipLocalHeader:
    method: int
    compressed_size: int
    uncompressed_size: int
    crc32: int
    header_len: int
    filename: str
    header_offset: int
    data_offset: int


@dataclass
class FileState:
    status: str = "pending"
    size: int = 0
    crc32: int = 0
    bytes_written: int = 0
    error_msg: str = ""
    crc_ok: bool = False

    @classmethod
    def from_dict(cls, value: dict) -> "FileState":
        allowed = cls.__dataclass_fields__.keys()
        return cls(**{k: value[k] for k in allowed if k in value})

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# ZIP path and header utilities (public names retained)
# ---------------------------------------------------------------------------

def sanitize_member_path(base_dir: str, filename: str) -> str:
    """Return a safe absolute output path, rejecting traversal and absolute paths."""
    if not isinstance(filename, str) or not filename:
        raise ValueError("Empty or invalid ZIP member path")
    clean = filename.replace("\\", "/").strip()
    if "\0" in clean:
        raise ValueError(f"Null byte detected in ZIP member path: {filename}")
    if clean.startswith("/") or re.match(r"^[a-zA-Z]:", clean):
        raise ValueError(f"Unsafe absolute path in ZIP member: {filename}")
    parts = [part for part in clean.split("/") if part not in ("", ".")]
    if ".." in parts:
        raise ValueError(f"Directory traversal detected in ZIP member: {filename}")
    base_abs = os.path.realpath(os.path.abspath(base_dir))
    target_abs = os.path.abspath(os.path.join(base_abs, *parts))
    # realpath also detects an already-existing symlink escaping the output root.
    target_real = os.path.realpath(target_abs)
    try:
        if os.path.commonpath((base_abs, target_real)) != base_abs:
            raise ValueError(f"Path traversal escape detected: {filename}")
    except ValueError:
        raise ValueError(f"Path traversal escape detected: {filename}")
    return target_abs


def parse_local_header(buffer: bytes, rel_offset: int = 0) -> ZipLocalHeader:
    """Parse a ZIP local file header at rel_offset; validates all header bounds."""
    if rel_offset < 0 or rel_offset + 30 > len(buffer):
        raise IOError(f"Buffer bounds error: rel_offset={rel_offset}, buffer_len={len(buffer)}")
    actual = rel_offset
    if buffer[actual:actual + 4] != b"PK\x03\x04":
        idx = buffer.find(b"PK\x03\x04", max(0, rel_offset - 64), min(len(buffer), rel_offset + 512))
        if idx < 0:
            raise ValueError(f"Invalid ZIP local header signature at offset {rel_offset}")
        actual = idx
    fields = struct.unpack_from("<IHHHHHIIIHH", buffer, actual)
    _, _version, flags, method, _mtime, _mdate, crc, csize, usize, fn_len, ex_len = fields
    header_len = 30 + fn_len + ex_len
    data_offset = actual + header_len
    if data_offset > len(buffer):
        raise IOError("Truncated ZIP local header (filename/extra field incomplete)")
    name_bytes = buffer[actual + 30:actual + 30 + fn_len]
    try:
        name = name_bytes.decode("utf-8" if flags & 0x800 else "cp437")
    except UnicodeDecodeError:
        name = name_bytes.decode("cp437", errors="replace")
    return ZipLocalHeader(method, csize, usize, crc, header_len, name, actual, data_offset)


# ---------------------------------------------------------------------------
# Decompression registry and bounded one-shot compatibility function
# ---------------------------------------------------------------------------

def create_decompressor(method: int):
    """Create an incremental decompressor. Stored entries use None."""
    if method == 0:
        return None
    if method == 8:
        return zlib.decompressobj(-15)
    if method == 12:
        return bz2.BZ2Decompressor()
    if method == 14:
        # ZIP method 14 uses the ZIP-LZMA framing. Retain the prior LZMA
        # decompressor behavior for compatibility with archives accepted before.
        return lzma.LZMADecompressor()
    if method == 93:
        if not HAS_ZSTD:
            raise NotImplementedError("Zstandard requires the 'zstandard' package")
        return zstd.ZstdDecompressor().decompressobj()
    raise NotImplementedError(f"Unsupported ZIP compression method: {method}")


# def _safe_output_limit(compressed_size: int, expected_size: int, config: Optional[DownloadConfig] = None) -> int:
#     cfg = config or DownloadConfig()
#     ratio_limit = max(compressed_size, 1) * cfg.max_compression_ratio
#     # A declared size is an upper bound with a small tolerance; the ratio and
#     # absolute limits independently constrain malicious or inconsistent headers.
#     expected_limit = expected_size + max(1024 * 1024, expected_size // 100) if expected_size else cfg.max_uncompressed_member_bytes
#     return max(1, min(cfg.max_uncompressed_member_bytes, expected_limit, ratio_limit))

def _safe_output_limit(
    compressed_size: int,
    expected_size: int,
    config: Optional[DownloadConfig] = None
) -> int:
    cfg = config or DownloadConfig()

    if expected_size < 0 or compressed_size < 0:
        raise OutputLimitError("Invalid ZIP member size")

    if expected_size > cfg.max_uncompressed_member_bytes:
        raise OutputLimitError(
            f"ZIP member exceeds maximum allowed size: {expected_size} bytes"
        )

    if expected_size:
        return min(
            cfg.max_uncompressed_member_bytes,
            expected_size,
        )

    # Unknown uncompressed size: enforce ratio guard if enabled (max_compression_ratio > 0).
    if cfg.max_compression_ratio > 0 and compressed_size > 0:
        return min(
            cfg.max_uncompressed_member_bytes,
            max(compressed_size, 1) * cfg.max_compression_ratio,
        )
    return cfg.max_uncompressed_member_bytes


def decompress_payload(comp_slice: bytes, method: int, expected_size: int = 0) -> bytes:
    """Compatibility one-shot decompression with a hard output cap."""
    limit = _safe_output_limit(len(comp_slice), expected_size)
    if method == 0:
        out = comp_slice
    elif method == 8:
        dec = zlib.decompressobj(-15)
        out = dec.decompress(comp_slice, limit + 1)
        if len(out) > limit or dec.unconsumed_tail:
            raise ValueError("ZIP bomb protection: decompressed output limit exceeded")
        tail = dec.flush(limit + 1 - len(out))
        out += tail
    elif method == 12:
        dec = bz2.BZ2Decompressor()
        out = dec.decompress(comp_slice, max_length=limit + 1)
    elif method == 14:
        dec = lzma.LZMADecompressor()
        out = dec.decompress(comp_slice, max_length=limit + 1)
    elif method == 93:
        if not HAS_ZSTD:
            raise NotImplementedError("Zstandard requires the 'zstandard' package")
        import io
        with zstd.ZstdDecompressor().stream_reader(io.BytesIO(comp_slice)) as reader:
            out = reader.read(limit + 1)
    else:
        raise NotImplementedError(f"Unsupported ZIP compression method: {method}")
    if len(out) > limit:
        raise ValueError(f"ZIP bomb rejected: output exceeds {limit} bytes")
    if expected_size and len(out) != expected_size:
        raise IOError(f"Uncompressed size mismatch: expected {expected_size}, got {len(out)}")
    return out


# ---------------------------------------------------------------------------
# Network, control, metrics and persistence components
# ---------------------------------------------------------------------------
class FastSocketAdapter(HTTPAdapter):
    """HTTP adapter with tuned TCP receive buffer and TCP_NODELAY."""
    def init_poolmanager(self, *args, **kwargs):
        kwargs["socket_options"] = HTTPConnection.default_socket_options + [
            (socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024),
            (socket.IPPROTO_TCP, socket.TCP_NODELAY, 1),
        ]
        super().init_poolmanager(*args, **kwargs)


class ExecutionControl:
    def __init__(self):
        self._run_event = threading.Event()
        self._run_event.set()
        self._cancelled = threading.Event()

    def pause(self):
        self._run_event.clear()

    def resume(self):
        self._run_event.set()

    def cancel(self):
        self._cancelled.set()
        self._run_event.set()

    def reset(self):
        self._cancelled.clear()
        self._run_event.set()

    def wait(self) -> bool:
        self._run_event.wait()
        return not self._cancelled.is_set()

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    @property
    def paused(self) -> bool:
        return not self._run_event.is_set()


class RateLimiter:
    """Shared token-bucket limiter; never sleeps while holding its lock."""
    def __init__(self, max_bytes_per_sec: int):
        self.max_bytes_per_sec = max(0, int(max_bytes_per_sec))
        self._lock = threading.Lock()
        self._next_time = time.monotonic()

    def throttle(self, chunk_len: int) -> None:
        if self.max_bytes_per_sec <= 0 or chunk_len <= 0:
            return
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next_time)
            self._next_time = start + chunk_len / self.max_bytes_per_sec
            delay = start - now
        if delay > 0:
            time.sleep(delay)


class SpeedTracker:
    """Thread-safe sliding-window network throughput tracker."""
    def __init__(self, window_seconds: float = 4.0):
        self._lock = threading.Lock()
        self._samples = deque()
        self._total_bytes = 0
        self._start_time = time.monotonic()
        self._window = window_seconds

    def record_bytes(self, n: int) -> None:
        if n <= 0:
            return
        now = time.monotonic()
        with self._lock:
            self._total_bytes += n
            self._samples.append((now, self._total_bytes))
            cutoff = now - self._window
            while len(self._samples) > 2 and self._samples[1][0] < cutoff:
                self._samples.popleft()

    def get_speed_mb(self) -> float:
        now = time.monotonic()
        with self._lock:
            if len(self._samples) < 2:
                elapsed = now - self._start_time
                return (self._total_bytes / (1024 * 1024) / elapsed) if elapsed > 0.5 else 0.0
            dt = self._samples[-1][0] - self._samples[0][0]
            if dt <= 0.05:
                return 0.0
            return (self._samples[-1][1] - self._samples[0][1]) / (1024 * 1024) / dt

    def get_total_bytes(self) -> int:
        with self._lock:
            return self._total_bytes


class StateManager:
    """Owns persistent session state and atomic JSON replacement."""
    def __init__(
        self,
        url: str,
        output_dir: str,
        lock: threading.RLock,
        *,
        state_dir: Optional[str] = None,
        archive_identity: Optional[dict[str, Any]] = None,
    ):
        self.url, self.output_dir, self.lock = url, output_dir, lock
        self._url_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()
        self._state_dir = state_dir
        self._archive_identity = dict(archive_identity or {})
        self.data = {
            "url_hash": self._url_hash,
            "url_redacted": redact_url(url),
            "archive_identity": self._archive_identity,
            "files": {},
        }

    def path(self) -> str:
        key = self._url_hash[:12]
        folder = self._state_dir or os.path.join(self.output_dir, ".zipopener_state")
        os.makedirs(folder, exist_ok=True)
        return os.path.join(folder, f"{key}.json")

    def _identity_matches(self, stored: dict) -> bool:
        if not (stored.get("url_hash") == self._url_hash or stored.get("url") == self.url):
            return False
        if not self._archive_identity:
            return True
        stored_id = stored.get("archive_identity") or {}
        if not stored_id:
            return False
        # Require central directory fingerprint match when both exist.
        cur_fp = self._archive_identity.get("cd_fingerprint")
        old_fp = stored_id.get("cd_fingerprint")
        if cur_fp and old_fp and cur_fp != old_fp:
            return False
        for k in ("etag", "last_modified", "content_length"):
            cur_v = self._archive_identity.get(k)
            old_v = stored_id.get(k)
            if cur_v and old_v and cur_v != old_v:
                return False
        return bool(cur_fp and cur_fp == old_fp)

    def load(self) -> dict:
        with self.lock:
            try:
                with open(self.path(), "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, dict) and self._identity_matches(data) and isinstance(data.get("files"), dict):
                    self.data = data
                    self.data["url_hash"] = self._url_hash
                    self.data["url_redacted"] = redact_url(self.url)
                    self.data.pop("url", None)
                    return self.data
            except (OSError, ValueError, TypeError):
                pass
            self.data = {
                "url_hash": self._url_hash,
                "url_redacted": redact_url(self.url),
                "archive_identity": self._archive_identity,
                "files": {},
            }
            return self.data

    def save(self) -> None:
        path = self.path()
        with self.lock:
            payload = dict(self.data)
            payload["url_hash"] = self._url_hash
            payload["url_redacted"] = redact_url(self.url)
            payload.pop("url", None)
            if self._archive_identity:
                payload["archive_identity"] = self._archive_identity
            snapshot = json.loads(json.dumps(payload))
        fd, tmp = tempfile.mkstemp(prefix=".zipopener-state-", suffix=".tmp", dir=os.path.dirname(path))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(snapshot, fh, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


class RangeHTTPClient:
    """Owns the requests session and validates byte-range responses strictly."""
    def __init__(self, workers: int):
        self.session = requests.Session()
        adapter = FastSocketAdapter(
            pool_connections=max(2, workers * 2), pool_maxsize=max(2, workers * 2),
            max_retries=Retry(total=0, connect=0, read=0, redirect=3, status=0),
        )
        self.session.mount("http://", adapter)
        self.session.mount("https://", adapter)
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ZipOpener/2.0",
            "Accept-Encoding": "identity", "Connection": "keep-alive",
        })

    def get_range(self, url: str, start: int, end: int, timeout=(15, 60)) -> requests.Response:
        response = self.session.get(url, headers={"Range": f"bytes={start}-{end}"}, stream=True, timeout=timeout)
        try:
            if response.status_code != 206:
                if response.status_code == 200:
                    raise IOError("Server ignored the HTTP Range request (returned 200); refusing to download the full archive")
                raise IOError(f"HTTP {response.status_code} ({response.reason}) for range {start}-{end}")
            value = response.headers.get("Content-Range", "")
            match = re.fullmatch(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", value.strip(), re.I)
            if not match:
                raise IOError(f"Missing or invalid Content-Range header: {value!r}")
            actual_start, actual_end = int(match.group(1)), int(match.group(2))
            if actual_start != start or actual_end != end:
                raise IOError(f"Incorrect Content-Range: requested {start}-{end}, received {actual_start}-{actual_end}")
            return response
        except Exception:
            response.close()
            raise

    def close(self):
        self.session.close()


# ---------------------------------------------------------------------------
# Output handling
# ---------------------------------------------------------------------------
class OutputWriter:
    """Writes to .part, verifies size/CRC, and only then atomically commits."""
    def __init__(self, output_path: str, expected_size: int, expected_crc: int, max_output: int, verify_crc: bool = True):
        self.output_path = output_path
        self.part_path = output_path + ".part"
        self.expected_size = expected_size
        self.expected_crc = expected_crc & 0xFFFFFFFF
        self.max_output = max_output
        self.verify_crc = verify_crc
        self.bytes_written = 0
        self.crc = 0
        os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
        self.file = open(self.part_path, "wb", buffering=1024 * 1024)

    def write(self, data: bytes) -> None:
        if not data:
            return
        new_size = self.bytes_written + len(data)
        if new_size > self.max_output:
            raise OutputLimitError(f"ZIP bomb detected: output exceeds {self.max_output} bytes")
        if self.expected_size and new_size > self.expected_size:
            raise VerificationError(f"Output exceeds declared uncompressed size ({self.expected_size})")
        self.file.write(data)
        self.bytes_written = new_size
        self.crc = zlib.crc32(data, self.crc)

    def commit(self) -> tuple[int, bool]:
        self.file.flush()
        os.fsync(self.file.fileno())
        self.file.close()
        if self.expected_size and self.bytes_written != self.expected_size:
            raise VerificationError(f"Uncompressed size mismatch: expected {self.expected_size}, got {self.bytes_written}")
        crc_ok = (self.crc & 0xFFFFFFFF) == self.expected_crc
        if self.verify_crc and not crc_ok:
            raise VerificationError(f"CRC32 mismatch: expected 0x{self.expected_crc:08x}, got {self.crc & 0xFFFFFFFF:08x}")
        os.replace(self.part_path, self.output_path)
        return self.bytes_written, crc_ok

    def abort(self, keep_partial: bool = False) -> None:
        try:
            if not self.file.closed:
                self.file.close()
        except Exception:
            pass
        if not keep_partial:
            try:
                os.remove(self.part_path)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# DownloadSession public facade (same constructor and public methods)
# ---------------------------------------------------------------------------
class DownloadSession:
    """Manages parallel, batched, pausable downloads from a remote ZIP."""

    def __init__(
        self, url: str, output_dir: str, entries: list[ZipEntry],
        on_progress: Callable[[str, float, str], None],
        on_status: Callable[[str], None], on_done: Callable[[bool], None],
        parallel: bool = True, batching: bool = True,
        max_workers: int = DEFAULT_WORKERS,
        max_batch_bytes: int = DEFAULT_MAX_BATCH_BYTES,
        speed_limit_mb: int = 0, chunk_size_bytes: int = DEFAULT_CHUNK_BYTES,
        *,
        config: Optional[DownloadConfig] = None,
        session_id: str = "",
        state_dir: Optional[str] = None,
        archive_identity: Optional[dict[str, Any]] = None,
        on_event: Optional[Callable[[dict[str, Any]], None]] = None,
        conflict_resolver: Optional[Callable[[str, str, str], tuple[str, bool]]] = None,
        max_retries: int = MAX_RETRIES,
        connect_timeout: int = 15,
        read_timeout: int = 60,
        max_uncompressed_member_bytes: int = MAX_UNCOMPRESSED_MEMBER_BYTES,
        max_total_output_bytes: int = 0,
        max_compression_ratio: int = MAX_COMPRESSION_RATIO,
        batch_memory_limit: int = 8 * 1024 * 1024,
        conflict_policy: str = "ask",
        preserve_folder_structure: bool = True,
        create_empty_folders: bool = False,
        verify_crc: bool = True,
        cleanup_temp_on_cancel: bool = True,
    ):
        self.url = url
        self.output_dir = output_dir
        self.session_id = session_id or hashlib.sha1(f"{url}:{time.time_ns()}".encode("utf-8")).hexdigest()[:12]
        self._all_entries: list[ZipEntry] = list(entries)
        self._entries_by_id: dict[str, ZipEntry] = {e.entry_id: e for e in entries}
        self.entries: dict[str, ZipEntry] = {e.filename: e for e in entries if not e.is_dir}
        self.on_progress = on_progress
        self.on_status = on_status
        self.on_done = on_done
        self.on_event = on_event
        self._conflict_resolver = conflict_resolver
        self.parallel = parallel
        self.batching = batching
        if config is not None:
            self.max_workers = max(1, min(32, int(config.max_workers))) if parallel else 1
            self.max_batch_bytes = max(1024 * 1024, int(config.max_batch_bytes))
            self.chunk_size_bytes = max(64 * 1024, int(config.chunk_size_bytes))
            self.config = DownloadConfig(
                max_workers=self.max_workers,
                max_batch_bytes=self.max_batch_bytes,
                chunk_size_bytes=self.chunk_size_bytes,
                large_file_threshold=config.large_file_threshold,
                max_gap_bytes=config.max_gap_bytes,
                max_retries=max(0, int(config.max_retries)),
                retry_delays=config.retry_delays,
                max_uncompressed_member_bytes=max(1, int(config.max_uncompressed_member_bytes)),
                max_total_output_bytes=max(0, int(config.max_total_output_bytes)),
                max_compression_ratio=max(0, int(config.max_compression_ratio)),
                batch_memory_limit=max(256 * 1024, int(config.batch_memory_limit)),
                connect_timeout=max(1, int(config.connect_timeout)),
                read_timeout=max(1, int(config.read_timeout)),
                conflict_policy=config.conflict_policy,
                preserve_folder_structure=config.preserve_folder_structure,
                create_empty_folders=config.create_empty_folders,
                verify_crc=config.verify_crc,
                cleanup_temp_on_cancel=config.cleanup_temp_on_cancel,
            )
        else:
            self.max_workers = max(1, min(32, int(max_workers))) if parallel else 1
            self.max_batch_bytes = max(1024 * 1024, int(max_batch_bytes))
            self.chunk_size_bytes = max(64 * 1024, int(chunk_size_bytes))
            self.config = DownloadConfig(
                max_workers=self.max_workers,
                max_batch_bytes=self.max_batch_bytes,
                chunk_size_bytes=self.chunk_size_bytes,
                max_retries=max(0, int(max_retries)),
                max_uncompressed_member_bytes=max(1, int(max_uncompressed_member_bytes)),
                max_total_output_bytes=max(0, int(max_total_output_bytes)),
                max_compression_ratio=max(0, int(max_compression_ratio)),
                batch_memory_limit=max(256 * 1024, int(batch_memory_limit)),
                connect_timeout=max(1, int(connect_timeout)),
                read_timeout=max(1, int(read_timeout)),
                conflict_policy=conflict_policy if conflict_policy in ("ask", "skip", "rename", "overwrite") else "ask",
                preserve_folder_structure=bool(preserve_folder_structure),
                create_empty_folders=bool(create_empty_folders),
                verify_crc=bool(verify_crc),
                cleanup_temp_on_cancel=bool(cleanup_temp_on_cancel),
            )
        self.speed_limit_mb = max(0, int(speed_limit_mb))
        self._rate_limiter = RateLimiter(self.speed_limit_mb * 1024 * 1024) if self.speed_limit_mb else None
        self._speed_tracker = SpeedTracker()
        self._lock = threading.RLock()
        self._dest_lock = threading.Lock()
        self._conflict_ask_lock = threading.Lock()
        self._conflict_apply_all: Optional[str] = None
        self._reserved_paths: set[str] = set()
        self._cumulative_output_bytes = 0
        self._use_entry_ids = False
        self._state: dict[str, Any] = {"url_redacted": redact_url(url), "files": {}}
        self._state_manager = StateManager(
            url, output_dir, self._lock, state_dir=state_dir, archive_identity=archive_identity
        )
        self.previously_completed_files: set[str] = set()
        self.previously_completed_bytes = 0
        self._control = ExecutionControl()
        self._pause_event = self._control._run_event  # compatibility for code inspecting internals
        self._is_cancelled = False              # compatibility mirror
        self._thread: Optional[threading.Thread] = None
        self._executor: Optional[concurrent.futures.ThreadPoolExecutor] = None
        self._http_client = RangeHTTPClient(self.max_workers)
        self._http_session = self._http_client.session  # compatibility alias
        self._active_lock = threading.Lock()
        self._active = False
        self.last_plan_summary: dict[str, Any] = {}
        self.execution_plan: dict[str, Any] = {}

    def _emit_event(
        self,
        event: str,
        *,
        entry: Optional[ZipEntry] = None,
        key: str = "",
        status: str = "",
        bytes_written: int = 0,
        expected_bytes: int = 0,
        compressed_bytes: int = 0,
        percentage: Optional[float] = None,
        retry_count: int = 0,
        error_code: str = "",
        error_message: str = "",
        output_path: str = "",
        extra: Optional[dict[str, Any]] = None,
    ) -> None:
        if self.on_event is None:
            return
        payload: dict[str, Any] = {
            "event": event,
            "session_id": self.session_id,
            "entry_id": entry.entry_id if entry is not None else key,
            "path": entry.filename if entry is not None else key,
            "status": status,
            "bytes_written": int(bytes_written),
            "expected_bytes": int(expected_bytes if expected_bytes or entry is None else entry.file_size),
            "compressed_bytes": int(compressed_bytes),
            "percentage": percentage,
            "speed_bytes_per_second": int(self._speed_tracker.get_speed_mb() * 1024 * 1024),
            "retry_count": int(retry_count),
            "error_code": error_code,
            "error_message": error_message,
            "output_path": output_path,
            "timestamp": datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds"),
        }
        if extra:
            payload.update(extra)
        try:
            self.on_event(payload)
        except Exception:
            pass

    def _resolve_entry(self, key: str) -> Optional[ZipEntry]:
        if self._use_entry_ids:
            return self._entries_by_id.get(key)
        return self.entries.get(key) or self._entries_by_id.get(key)

    def get_speed_mb(self) -> float:
        return self._speed_tracker.get_speed_mb()

    def get_network_bytes(self) -> int:
        return self._speed_tracker.get_total_bytes()

    def wait(self, timeout: Optional[float] = None) -> bool:
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        return not (thread is not None and thread.is_alive())

    def close(self) -> None:
        self._http_client.close()

    def _file_state(self, key: str) -> dict:
        return self._state.setdefault("files", {}).setdefault(key, {})

    # Controls
    def pause(self) -> None:
        self._control.pause()
        self.on_status("Session paused (unfinished files will restart if interrupted).")
        self._emit_event("session_paused", status="paused")
        log.info("Download session paused by user.")

    def resume(self) -> None:
        self._control.resume()
        self.on_status("Resuming session…")
        self._emit_event("session_resumed", status="running")
        log.info("Download session resumed by user.")

    def is_paused(self) -> bool:
        return self._control.paused

    def cancel(self) -> None:
        self._is_cancelled = True
        self._control.cancel()
        executor = self._executor
        if executor:
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
        with self._lock:
            for info in self._state.get("files", {}).values():
                if info.get("status") == "downloading":
                    info["status"] = "cancelled"
        try:
            self.save_state()
        except Exception as exc:
            log.warning("Could not persist cancellation state: %s", exc)
        self.on_status("Download cancelled.")
        self._emit_event("session_cancelled", status="cancelled")
        log.info("Download session cancelled by user.")

    # State API
    def state_file_path(self) -> str:
        return self._state_manager.path()

    def load_state(self) -> dict:
        data = self._state_manager.load()
        with self._lock:
            self._state = data
        return data

    def save_state(self) -> None:
        with self._lock:
            self._state_manager.data = self._state
        try:
            self._state_manager.save()
        except Exception as exc:
            log.warning("Failed to save state: %s", exc)

    def get_session_stats(self) -> dict:
        with self._lock:
            files = dict(self._state.get("files", {}))
            done = [name for name, info in files.items() if info.get("status") == "done"]
            errors = [name for name, info in files.items() if info.get("status") == "error"]
            current = [name for name in done if name not in self.previously_completed_files]
            return {"prev_files": len(self.previously_completed_files),
                    "prev_bytes": self.previously_completed_bytes,
                    "cur_files": len(current),
                    "cur_bytes": sum(files[name].get("bytes_written", 0) for name in current),
                    "total_files": len(files), "error_files": len(errors)}

    def has_previous_session(self) -> bool:
        try:
            with open(self.state_file_path(), "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return self._state_manager._identity_matches(data) and any(
                item.get("status") in ("done", "downloading") for item in data.get("files", {}).values())
        except (OSError, ValueError, TypeError):
            return False

    def _entry_key(self, entry: ZipEntry) -> str:
        return entry.entry_id if self._use_entry_ids else entry.filename

    def _is_cached_output_valid(self, entry: ZipEntry, info: dict[str, Any]) -> bool:
        if info.get("status") != "done":
            return False
        candidate = info.get("output_path")
        if not candidate:
            try:
                candidate = resolve_safe_member_path(
                    self.output_dir,
                    entry.filename,
                    preserve_structure=self.config.preserve_folder_structure,
                )
            except ValueError:
                return False
        try:
            if not os.path.isfile(candidate):
                return False
            return os.path.getsize(candidate) == entry.file_size
        except OSError:
            return False

    # Execution API
    def start(self, files_to_download: list[str]) -> None:
        self._use_entry_ids = False
        self._start_keys(list(files_to_download))

    def start_entries(self, entry_ids: list[str]) -> None:
        self._use_entry_ids = True
        self._start_keys(list(entry_ids))

    def _start_keys(self, keys: list[str]) -> None:
        with self._active_lock:
            if self._active and self._thread and self._thread.is_alive():
                raise RuntimeError("A download session is already running")
            self._active = True
        self.load_state()
        self._conflict_apply_all = None
        with self._dest_lock:
            self._reserved_paths.clear()
        with self._lock:
            self._cumulative_output_bytes = 0
            files = self._state.setdefault("files", {})
            self.previously_completed_files = set()
            self.previously_completed_bytes = 0
            for key in keys:
                entry = self._resolve_entry(key)
                if entry is None:
                    files[key] = {
                        "status": "error", "size": 0, "crc32": 0,
                        "bytes_written": 0, "error_msg": "Entry not found in ZIP metadata",
                        "error_code": "ENTRY_NOT_FOUND",
                    }
                    continue
                existing = files.get(key)
                if existing and self._is_cached_output_valid(entry, existing):
                    self.previously_completed_files.add(key)
                    self.previously_completed_bytes += entry.file_size
                else:
                    files[key] = {
                        "status": "pending",
                        "size": entry.file_size,
                        "crc32": entry.crc32,
                        "bytes_written": 0,
                        "error_msg": "",
                        "error_code": "",
                        "retry_count": 0,
                        "path": entry.filename,
                    }
        self.save_state()
        self._control.reset()
        self._is_cancelled = False
        self._emit_event("session_started", status="running")
        self._thread = threading.Thread(
            target=self._worker,
            args=(keys,),
            daemon=True,
            name="DownloadCoordinator",
        )
        self._thread.start()

    def retry_failed(self) -> None:
        with self._active_lock:
            if self._active and self._thread and self._thread.is_alive():
                raise RuntimeError("Cannot retry while a download session is running")
            self._active = True
        with self._lock:
            files = self._state.get("files", {})
            retry_list = [
                key for key, info in files.items()
                if info.get("status") in ("error", "conflict", "cancelled") and self._resolve_entry(key) is not None
            ]
            for key in retry_list:
                files[key].update(status="pending", error_msg="", error_code="")
        self.save_state()
        if not retry_list:
            with self._active_lock:
                self._active = False
            return
        self._control.reset()
        self._is_cancelled = False
        self._emit_event("session_resumed", status="running")
        self._thread = threading.Thread(
            target=self._worker,
            args=(retry_list,),
            daemon=True,
            name="RetryCoordinator",
        )
        self._thread.start()

    # Network concurrency probing & pre-planned batching / thread assignment
    def probe_network_concurrency(self, desired_workers: Optional[int] = None) -> dict[str, Any]:
        """Probe how many simultaneous HTTP Range connections the server/network permits."""
        target = max(1, int(desired_workers or self.max_workers))
        if not self.parallel or target <= 1:
            return {
                "probed": 1,
                "allowed_workers": 1,
                "succeeded": 1,
                "status_codes": [],
                "throttled": False,
                "latency_ms": 0.0,
                "reason": (
                    "Parallel extraction is disabled in Settings."
                    if not self.parallel
                    else "Configured maximum worker threads is 1."
                ),
            }

        probe_n = min(16, target)
        probe_timeout = (min(self.config.connect_timeout, 5), min(self.config.read_timeout, 8))
        barrier = threading.Barrier(probe_n, timeout=1.5)
        t0 = time.perf_counter()

        def _single_probe() -> tuple[int, str]:
            try:
                barrier.wait()
            except threading.BrokenBarrierError:
                pass
            if self._control.cancelled:
                return (0, "cancelled")
            resp = None
            try:
                resp = self._http_client.session.get(
                    self.url,
                    headers={"Range": "bytes=0-0"},
                    stream=True,
                    timeout=probe_timeout,
                )
                status = int(resp.status_code)
                if status == 206:
                    # Read tiny 1-byte slice and hold briefly so concurrent sockets truly overlap
                    for _c in resp.iter_content(chunk_size=1):
                        break
                    time.sleep(0.03)
                    return (206, "ok")
                if status in (429, 503):
                    return (status, "rate_limited")
                if status == 200:
                    return (200, "no_range")
                return (status, "http_error")
            except Exception as exc:
                return (0, type(exc).__name__)
            finally:
                if resp is not None:
                    try:
                        resp.close()
                    except Exception:
                        pass

        results: list[tuple[int, str]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=probe_n, thread_name_prefix="NetProbe") as pool:
            futs = [pool.submit(_single_probe) for _ in range(probe_n)]
            for fut in concurrent.futures.as_completed(futs):
                try:
                    results.append(fut.result())
                except Exception as exc:
                    results.append((0, type(exc).__name__))

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        status_codes = [s for s, _ in results]
        ok_count = sum(1 for s in status_codes if s == 206)
        throttled = any(tag in ("rate_limited",) or s == 0 for s, tag in results)

        if ok_count >= 1:
            allowed = ok_count
            if ok_count < probe_n:
                bad = sorted({str(s or tag) for s, tag in results if s != 206})
                reason = (
                    f"Server allowed {ok_count} of {probe_n} concurrent Range requests "
                    f"(remaining probes hit {', '.join(bad)})."
                )
            else:
                reason = f"Network/server accepted all {ok_count}/{probe_n} concurrent HTTP Range connections."
        else:
            allowed = 1
            if any(s == 200 for s in status_codes):
                reason = "Concurrency probe received HTTP 200 instead of 206 Partial Content; capped to 1 thread."
            elif throttled:
                reason = "Concurrency probe was rate-limited or dropped by the server; capped to 1 thread."
            else:
                codes_txt = ", ".join(sorted({str(s) for s in status_codes if s})) or "network error"
                reason = f"Concurrency probe received {codes_txt}; using 1 thread safely."

        return {
            "probed": probe_n,
            "allowed_workers": max(1, allowed),
            "succeeded": ok_count,
            "status_codes": status_codes,
            "throttled": throttled,
            "latency_ms": elapsed_ms,
            "reason": reason,
        }

    def _plan_jobs(
        self,
        keys: list[str],
        *,
        worker_budget: Optional[int] = None,
        probe_info: Optional[dict[str, Any]] = None,
    ) -> list[list[str]]:
        """
        Pre-plan all HTTP Range jobs BEFORE spawning worker threads so:
        1. Directory entries never interrupt contiguous file batches.
        2. Adjacent small files are coalesced across gaps <= max_gap_bytes.
        3. Large contiguous clusters are balanced across effective workers without
           fragmenting small runs, and larger jobs are scheduled first.
        """
        effective_budget = max(1, int(worker_budget)) if worker_budget is not None else self.max_workers
        if not self.parallel:
            effective_budget = 1

        with self._lock:
            pending_dirs: list[tuple[str, ZipEntry]] = []
            pending_files: list[tuple[str, ZipEntry]] = []
            for key in keys:
                entry = self._resolve_entry(key)
                if entry is None:
                    continue
                if self._state.get("files", {}).get(key, {}).get("status") == "done":
                    continue
                if entry.is_dir:
                    pending_dirs.append((key, entry))
                else:
                    pending_files.append((key, entry))

        jobs: list[list[str]] = [[key] for key, _e in pending_dirs]
        planned_meta: list[tuple[int, list[str], dict[str, Any]]] = []
        effective_batch_cap = self.max_batch_bytes
        small_items: list[tuple[str, ZipEntry]] = []
        total_small_span = 0

        if not self.batching:
            for key, entry in pending_files:
                span = max(1, entry.raw_span or entry.compress_size or entry.file_size)
                planned_meta.append((
                    span,
                    [key],
                    {
                        "kind": "single",
                        "reason": "Batching is disabled in Settings",
                        "items": [(key, entry)],
                        "range_start": entry.header_offset,
                        "range_end": max(entry.header_offset, entry.header_offset + entry.raw_span - 1),
                        "wire_span": entry.raw_span or entry.compress_size,
                    },
                ))
        else:
            pending_files.sort(key=lambda item: item[1].header_offset)
            for key, entry in pending_files:
                if entry.raw_span > self.config.large_file_threshold or entry.file_size > self.config.large_file_threshold:
                    span = max(1, entry.raw_span or entry.file_size)
                    planned_meta.append((
                        span,
                        [key],
                        {
                            "kind": "single",
                            "reason": (
                                f"Large file (> {human_size(self.config.large_file_threshold)} threshold) — "
                                "streamed individually to avoid buffering"
                            ),
                            "items": [(key, entry)],
                            "range_start": entry.header_offset,
                            "range_end": max(entry.header_offset, entry.header_offset + entry.raw_span - 1),
                            "wire_span": entry.raw_span or entry.compress_size,
                        },
                    ))
                else:
                    small_items.append((key, entry))

            # Balance large contiguous small-file clusters across workers when parallel
            total_small_span = sum(max(1, e.raw_span) for _k, e in small_items)
            if self.parallel and effective_budget > 1 and len(small_items) >= effective_budget * 2 and total_small_span > 2 * 1024 * 1024:
                target_per_worker = max(2 * 1024 * 1024, total_small_span // effective_budget)
                effective_batch_cap = min(self.max_batch_bytes, target_per_worker)

            def _emit_small_batch(cur_batch: list[tuple[str, ZipEntry]], split_reason: str) -> None:
                b_start = cur_batch[0][1].header_offset
                b_end_exc = max(e.header_offset + e.raw_span for _, e in cur_batch)
                b_span = max(1, b_end_exc - b_start)
                if len(cur_batch) > 1:
                    kind = "batch"
                    reason = (
                        f"Coalesced {len(cur_batch)} adjacent small files "
                        f"(gaps ≤ {human_size(self.config.max_gap_bytes)}, wire span {human_size(b_span)})"
                    )
                else:
                    kind = "single"
                    reason = split_reason
                planned_meta.append((
                    b_span,
                    [k for k, _ in cur_batch],
                    {
                        "kind": kind,
                        "reason": reason,
                        "items": list(cur_batch),
                        "range_start": b_start,
                        "range_end": max(b_start, b_end_exc - 1),
                        "wire_span": b_span,
                    },
                ))

            batch: list[tuple[str, ZipEntry]] = []
            for idx_item, (key, entry) in enumerate(small_items):
                if not batch:
                    batch = [(key, entry)]
                    continue
                _prev_key, previous = batch[-1]
                gap = entry.header_offset - (previous.header_offset + previous.raw_span)
                span = entry.header_offset + entry.raw_span - batch[0][1].header_offset
                if 0 <= gap <= self.config.max_gap_bytes and span <= effective_batch_cap:
                    batch.append((key, entry))
                else:
                    why_split = (
                        f"Standalone small file (next gap {human_size(max(0, gap))} > {human_size(self.config.max_gap_bytes)} "
                        f"or batch cap {human_size(effective_batch_cap)} reached)"
                    )
                    _emit_small_batch(batch, why_split)
                    batch = [(key, entry)]
            if batch:
                why_last = (
                    "Only 1 small file to fetch"
                    if len(small_items) == 1
                    else f"Trailing standalone file (separated by > {human_size(self.config.max_gap_bytes)} gap or batch cap)"
                )
                _emit_small_batch(batch, why_last)

        # Schedule largest span HTTP jobs first to minimize tail stragglers across threads
        planned_meta.sort(key=lambda item: item[0], reverse=True)
        http_jobs = [keys_list for _span, keys_list, _meta in planned_meta]

        actual_threads = max(1, min(effective_budget, len(planned_meta))) if planned_meta else 1
        thread_loads = [0] * actual_threads
        threads_plan: list[dict[str, Any]] = [
            {
                "thread_index": i + 1,
                "job_count": 0,
                "file_count": 0,
                "wire_bytes": 0,
                "uncompressed_bytes": 0,
                "jobs": [],
            }
            for i in range(actual_threads)
        ]

        for job_idx, (span, _keys_list, meta) in enumerate(planned_meta, start=1):
            t_idx = min(range(actual_threads), key=lambda i: thread_loads[i])
            thread_loads[t_idx] += span
            t_entry = threads_plan[t_idx]
            files_list = [
                {
                    "entry_id": e.entry_id,
                    "path": e.filename,
                    "file_size": e.file_size,
                    "compress_size": e.compress_size,
                    "header_offset": e.header_offset,
                    "raw_span": e.raw_span,
                }
                for _k, e in meta["items"]
            ]
            uncomp_sum = sum(e.file_size for _k, e in meta["items"])
            job_record = {
                "job_id": f"{meta['kind']}-{job_idx}",
                "kind": meta["kind"],
                "reason": meta["reason"],
                "range_start": meta["range_start"],
                "range_end": meta["range_end"],
                "wire_span": meta["wire_span"],
                "uncompressed_bytes": uncomp_sum,
                "file_count": len(files_list),
                "files": files_list,
            }
            t_entry["jobs"].append(job_record)
            t_entry["job_count"] += 1
            t_entry["file_count"] += len(files_list)
            t_entry["wire_bytes"] += meta["wire_span"]
            t_entry["uncompressed_bytes"] += uncomp_sum

        single_thread_reasons: list[str] = []
        plan_notes: list[str] = []
        net_allowed = int((probe_info or {}).get("allowed_workers", effective_budget))
        if actual_threads == 1:
            if not self.parallel:
                single_thread_reasons.append("Parallel extraction is turned OFF in Settings -> Performance.")
            elif self.config.max_workers <= 1:
                single_thread_reasons.append("Maximum worker threads is set to 1 in Settings -> Performance.")
            elif probe_info and net_allowed <= 1:
                single_thread_reasons.append(probe_info.get("reason") or "Server/network only permitted 1 concurrent thread.")
            if not planned_meta:
                single_thread_reasons.append(
                    "No HTTP file requests remain (only folder creation tasks or all files were already verified on disk)."
                )
            elif len(planned_meta) == 1:
                only_meta = planned_meta[0][2]
                if len(only_meta["items"]) == 1:
                    single_thread_reasons.append(
                        "Only 1 file is queued for HTTP transfer, so 1 thread handles its stream directly."
                    )
                else:
                    split_hint = ""
                    if effective_budget > 1 and total_small_span <= 2 * 1024 * 1024:
                        split_hint = (
                            f" Total small-file span ({human_size(total_small_span)}) is ≤ 2.0 MB, "
                            "so multi-thread batch splitting was intentionally skipped to avoid extra TLS/HTTP round-trips."
                        )
                    elif effective_budget > 1 and len(small_items) < effective_budget * 2:
                        split_hint = (
                            f" Fewer than {effective_budget * 2} small files were queued for {effective_budget} threads, "
                            "so keeping them in one batch avoids unnecessary requests."
                        )
                    single_thread_reasons.append(
                        f"Batching consolidated all {len(only_meta['items'])} selected files into 1 single HTTP Range request "
                        f"({human_size(only_meta['wire_span'])} ≤ {human_size(effective_batch_cap)} cap); 1 thread executes a single HTTP request."
                        + split_hint
                    )
        else:
            if probe_info and net_allowed < self.config.max_workers:
                plan_notes.append(
                    f"Configured for {self.config.max_workers} threads, capped to {net_allowed} by network probe "
                    f"({probe_info.get('reason', '')})."
                )
            if actual_threads < effective_budget:
                plan_notes.append(
                    f"Only {len(planned_meta)} HTTP job(s) remained after batching, so {actual_threads} of "
                    f"{effective_budget} allowed threads are needed."
                )

        batched_count = sum(1 for j in http_jobs if len(j) > 1)
        single_count = len(http_jobs) - batched_count
        self.last_plan_summary = {
            "total_files": len(pending_files),
            "dir_tasks": len(pending_dirs),
            "http_requests": len(http_jobs),
            "batched_requests": batched_count,
            "single_requests": single_count,
            "requests_saved": max(0, len(pending_files) - len(http_jobs)),
            "effective_batch_bytes": effective_batch_cap,
            "effective_workers": actual_threads,
            "network_allowed_workers": net_allowed,
        }
        self.execution_plan = {
            "configured_parallel": self.parallel,
            "configured_max_workers": self.config.max_workers,
            "network_allowed_workers": net_allowed,
            "network_probe": dict(probe_info or {
                "probed": 0,
                "allowed_workers": effective_budget,
                "succeeded": 0,
                "status_codes": [],
                "throttled": False,
                "latency_ms": 0.0,
                "reason": "Concurrency probe skipped (planning called directly).",
            }),
            "effective_workers": actual_threads,
            "single_thread_reasons": single_thread_reasons,
            "plan_notes": plan_notes,
            "batching_enabled": self.batching,
            "max_batch_bytes": self.max_batch_bytes,
            "effective_batch_bytes": effective_batch_cap,
            "max_gap_bytes": self.config.max_gap_bytes,
            "large_file_threshold": self.config.large_file_threshold,
            "total_files": len(pending_files),
            "dir_tasks": len(pending_dirs),
            "http_requests": len(http_jobs),
            "batched_requests": batched_count,
            "single_requests": single_count,
            "requests_saved": max(0, len(pending_files) - len(http_jobs)),
            "threads": threads_plan,
        }
        return jobs + http_jobs

    def _worker(self, keys: list[str]) -> None:
        had_errors = False
        try:
            has_network_files = False
            with self._lock:
                for key in keys:
                    e = self._resolve_entry(key)
                    if e is not None and not e.is_dir and self._state.get("files", {}).get(key, {}).get("status") != "done":
                        has_network_files = True
                        break

            if self.parallel and self.max_workers > 1 and has_network_files:
                self.on_status("Checking network thread concurrency…")
                probe_info = self.probe_network_concurrency(self.max_workers)
            else:
                probe_info = {
                    "probed": 1,
                    "allowed_workers": 1 if not self.parallel else self.max_workers,
                    "succeeded": 1 if has_network_files else 0,
                    "status_codes": [],
                    "throttled": False,
                    "latency_ms": 0.0,
                    "reason": (
                        "Parallel extraction is disabled in Settings."
                        if not self.parallel
                        else ("Configured maximum worker threads is 1." if self.max_workers <= 1 else "No remote file transfers needed.")
                    ),
                }

            effective_budget = min(self.max_workers, probe_info["allowed_workers"]) if self.parallel else 1

            self.on_status("Pre-planning extraction & batching tasks…")
            jobs = self._plan_jobs(keys, worker_budget=effective_budget, probe_info=probe_info)
            if not self._control.wait():
                return

            plan = self.execution_plan
            actual_workers = max(1, int(plan.get("effective_workers", 1)))
            mode = f"{actual_workers} thread(s) (network allows {plan.get('network_allowed_workers', actual_workers)})" if actual_workers > 1 else "1 thread"
            batch_mode = (
                f"pre-planned: {plan.get('http_requests', len(jobs))} HTTP reqs "
                f"({plan.get('requests_saved', 0)} saved by batching)"
                if self.batching else "individual"
            )
            self.on_status(f"Extracting {len(keys)} item(s) across {len(jobs)} task(s) ({mode}, {batch_mode})…")
            self._emit_event("session_plan_ready", status="running", extra={"execution_plan": plan})

            for key in self.previously_completed_files:
                entry = self._resolve_entry(key)
                self.on_progress(key, 100.0, "Done ✓ (Verified)")
                if entry is not None:
                    self._emit_event(
                        "file_completed",
                        entry=entry,
                        key=key,
                        status="completed",
                        bytes_written=entry.file_size,
                        expected_bytes=entry.file_size,
                        percentage=100.0,
                    )
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=actual_workers)
            self._executor = executor
            try:
                pending_jobs = iter(jobs)
                active = set()
                for _ in range(min(len(jobs), actual_workers * 2)):
                    try:
                        active.add(executor.submit(self._execute_job, next(pending_jobs)))
                    except StopIteration:
                        break
                while active:
                    done, active = concurrent.futures.wait(active, return_when=concurrent.futures.FIRST_COMPLETED)
                    for future in done:
                        if self._control.cancelled:
                            break
                        try:
                            had_errors = bool(future.result()) or had_errors
                        except Exception:
                            log.error("Download task failed:\n%s", traceback.format_exc())
                            had_errors = True
                        if not self._control.cancelled:
                            try:
                                active.add(executor.submit(self._execute_job, next(pending_jobs)))
                            except StopIteration:
                                pass
                    if self._control.cancelled:
                        break
            finally:
                executor.shutdown(wait=not self._control.cancelled, cancel_futures=True)
                self._executor = None
        except Exception as exc:
            log.error("Session coordinator error: %s\n%s", exc, traceback.format_exc())
            self.on_status(f"Download session error: {exc}")
            had_errors = True
        finally:
            self.save_state()
            with self._active_lock:
                self._active = False
            if not self._control.cancelled:
                self._emit_event("session_completed", status="completed_with_errors" if had_errors else "completed")
                self.on_done(had_errors)

    def _execute_job(self, job_keys: list[str]) -> bool:
        if not self._control.wait():
            return False
        return self._download_single(job_keys[0]) if len(job_keys) == 1 else self._download_batch(job_keys)

    @staticmethod
    def _parse_range_start(resp: requests.Response, default_start: int) -> int:
        value = resp.headers.get("Content-Range", "")
        match = re.match(r"bytes\s+(\d+)-", value, re.I)
        return int(match.group(1)) if match else default_start

    # Internal helpers
    def _set_file_status(self, key: str, status: str, **values) -> None:
        with self._lock:
            info = self._file_state(key)
            info["status"] = status
            info.update(values)

    def _retry_wait(self, attempt: int, label: str) -> bool:
        delay = self.config.retry_delays[min(attempt, len(self.config.retry_delays) - 1)] if self.config.retry_delays else 1
        self.on_status(f"{label}: retrying in {delay}s…")
        deadline = time.monotonic() + delay
        while time.monotonic() < deadline:
            if not self._control.wait():
                return False
            time.sleep(min(0.2, max(0, deadline - time.monotonic())))
        return not self._control.cancelled

    def _check_total_output_budget(self, additional_bytes: int) -> None:
        cap = self.config.max_total_output_bytes
        if cap <= 0 or additional_bytes <= 0:
            return
        with self._lock:
            if self._cumulative_output_bytes + additional_bytes > cap:
                raise OutputLimitError(
                    f"Total extracted output limit ({human_size(cap)}) exceeded."
                )

    def _record_committed_bytes(self, written: int) -> None:
        if written <= 0:
            return
        with self._lock:
            self._cumulative_output_bytes += written

    def _resolve_destination(self, key: str, entry: ZipEntry) -> tuple[str, str]:
        """Return (disposition, path) where disposition is 'write' | 'skip' | 'conflict'."""
        target_path = resolve_safe_member_path(
            self.output_dir,
            entry.filename,
            preserve_structure=self.config.preserve_folder_structure,
        )
        policy = self.config.conflict_policy

        def _is_taken(p: str) -> bool:
            norm = os.path.normcase(os.path.abspath(p))
            return norm in self._reserved_paths or os.path.exists(p)

        def _reserve(p: str) -> None:
            self._reserved_paths.add(os.path.normcase(os.path.abspath(p)))

        with self._dest_lock:
            if not _is_taken(target_path):
                _reserve(target_path)
                return "write", target_path

            if policy == "overwrite":
                _reserve(target_path)
                return "write", target_path
            if policy == "skip":
                return "skip", target_path
            if policy == "rename":
                candidate = target_path
                directory = os.path.dirname(target_path)
                stem, ext = os.path.splitext(os.path.basename(target_path))
                idx = 1
                while _is_taken(candidate) or os.path.exists(candidate + ".part"):
                    candidate = os.path.join(directory, f"{stem} ({idx}){ext}")
                    idx += 1
                _reserve(candidate)
                return "write", candidate

        # policy == "ask"
        if self._conflict_resolver is None:
            return "conflict", target_path

        with self._conflict_ask_lock:
            if self._control.cancelled:
                return "skip", target_path
            action = self._conflict_apply_all
            if action is None:
                self._emit_event(
                    "destination_conflict",
                    entry=entry,
                    key=key,
                    status="conflict",
                    output_path=target_path,
                )
                decision_action, apply_all = self._conflict_resolver(entry.entry_id, entry.filename, target_path)
                action = decision_action
                if apply_all and action in ("overwrite", "skip", "rename"):
                    self._conflict_apply_all = action

        with self._dest_lock:
            if action == "overwrite":
                _reserve(target_path)
                return "write", target_path
            if action == "rename":
                candidate = target_path
                directory = os.path.dirname(target_path)
                stem, ext = os.path.splitext(os.path.basename(target_path))
                idx = 1
                while _is_taken(candidate) or os.path.exists(candidate + ".part"):
                    candidate = os.path.join(directory, f"{stem} ({idx}){ext}")
                    idx += 1
                _reserve(candidate)
                return "write", candidate
            if action == "cancel":
                self.cancel()
                return "skip", target_path
            return "skip", target_path

    def _open_writer(self, entry: ZipEntry, out_path: str) -> OutputWriter:
        max_out = _safe_output_limit(entry.compress_size or entry.raw_span, entry.file_size, self.config)
        return OutputWriter(out_path, entry.file_size, entry.crc32, max_out, verify_crc=self.config.verify_crc)

    def _decompress_chunk(self, decompressor, method: int, data: bytes, writer: OutputWriter) -> None:
        if not data:
            return
        if method == 0:
            output = data
        elif method == 8:
            remaining = writer.max_output - writer.bytes_written
            output = decompressor.decompress(data, remaining + 1)
            if decompressor.unconsumed_tail:
                raise OutputLimitError("ZIP bomb protection: decompressor output limit exceeded")
        elif method in (12, 14):
            remaining = writer.max_output - writer.bytes_written
            output = decompressor.decompress(data, max_length=remaining + 1)
            if len(output) > remaining:
                raise OutputLimitError("ZIP bomb protection: decompressor output limit exceeded")
            writer.write(output)
            while getattr(decompressor, "needs_input", True) is False:
                remaining = writer.max_output - writer.bytes_written
                more = decompressor.decompress(b"", max_length=remaining + 1)
                if len(more) > remaining:
                    raise OutputLimitError("ZIP bomb protection: decompressor output limit exceeded")
                if not more:
                    break
                writer.write(more)
            self._speed_tracker.record_bytes(len(data))
            return
        elif method == 93:
            raise RuntimeError("Zstandard streaming is handled by the bounded stream-reader path")
        else:
            raise NotImplementedError(f"Unsupported ZIP compression method: {method}")
        writer.write(output)
        self._speed_tracker.record_bytes(len(data))

    def _extract_response(self, response: requests.Response, entry: ZipEntry, out_path: str, key: str) -> tuple[int, bool]:
        """Stream one raw ZIP member range to a .part file, then verify and commit."""
        writer = self._open_writer(entry, out_path)
        header_buffer = bytearray()
        header = None
        decompressor = None
        compressed_seen = 0
        method = None
        zstd_spool = None
        last_report = time.monotonic()
        stream_step = min(self.chunk_size_bytes, 64 * 1024)
        compressed_size = entry.compress_size
        try:
            for network_chunk in response.iter_content(chunk_size=stream_step):
                if not network_chunk:
                    continue
                if not self._control.wait():
                    raise InterruptedError("Download cancelled")
                if self._rate_limiter:
                    self._rate_limiter.throttle(len(network_chunk))
                if header is None:
                    header_buffer.extend(network_chunk)
                    if len(header_buffer) < 30:
                        continue
                    fn_len, ex_len = struct.unpack_from("<HH", header_buffer, 26)
                    required = 30 + fn_len + ex_len
                    if len(header_buffer) < required:
                        continue
                    header = parse_local_header(bytes(header_buffer), 0)
                    method = header.method
                    compressed_size = entry.compress_size or header.compressed_size
                    if compressed_size <= 0 and entry.raw_span > header.header_len:
                        compressed_size = entry.raw_span - header.header_len
                    if method == 93:
                        if not HAS_ZSTD:
                            raise NotImplementedError("Zstandard requires the 'zstandard' package")
                        zstd_spool = tempfile.SpooledTemporaryFile(max_size=self.config.batch_memory_limit, mode="w+b")
                        decompressor = None
                    else:
                        decompressor = create_decompressor(method)
                    payload = bytes(header_buffer[header.data_offset:])
                    header_buffer.clear()
                    if payload:
                        payload = payload[:compressed_size]
                        compressed_seen += len(payload)
                        if method == 93:
                            zstd_spool.write(payload)
                            self._speed_tracker.record_bytes(len(payload))
                        else:
                            self._decompress_chunk(decompressor, method, payload, writer)
                else:
                    remaining = (entry.compress_size or header.compressed_size or (entry.raw_span - header.header_len)) - compressed_seen
                    if remaining > 0:
                        payload = network_chunk[:remaining]
                        compressed_seen += len(payload)
                        if method == 93:
                            zstd_spool.write(payload)
                            self._speed_tracker.record_bytes(len(payload))
                        else:
                            self._decompress_chunk(decompressor, method, payload, writer)
                now = time.monotonic()
                if now - last_report >= 0.08:
                    last_report = now
                    if method == 93 and writer.bytes_written == 0 and (compressed_size or entry.raw_span):
                        denom = max(compressed_size or entry.raw_span, 1)
                        frac = min(1.0, compressed_seen / denom)
                        pct = min(90.0, frac * 90.0)
                        reported_written = int(entry.file_size * frac * 0.9) if entry.file_size else compressed_seen
                    else:
                        pct = min(99.0, writer.bytes_written / max(entry.file_size, 1) * 100) if entry.file_size else 0.0
                        reported_written = writer.bytes_written
                    self.on_progress(key, pct, f"{human_size(reported_written)} / {human_size(entry.file_size)}")
                    self._emit_event(
                        "file_progress",
                        entry=entry,
                        key=key,
                        status="downloading",
                        bytes_written=reported_written,
                        expected_bytes=entry.file_size,
                        compressed_bytes=compressed_seen,
                        percentage=pct,
                        output_path=out_path,
                    )
            if header is None:
                raise IOError("Truncated ZIP local header")
            expected_comp = entry.compress_size or header.compressed_size
            if expected_comp and compressed_seen != expected_comp:
                raise IOError(f"Truncated compressed member: expected {expected_comp}, received {compressed_seen}")
            if method == 93 and zstd_spool is not None:
                zstd_spool.seek(0)
                with zstd.ZstdDecompressor().stream_reader(zstd_spool) as reader:
                    while True:
                        remaining = writer.max_output - writer.bytes_written
                        block = reader.read(min(self.chunk_size_bytes, remaining + 1))
                        if not block:
                            break
                        writer.write(block)
            elif decompressor is not None and hasattr(decompressor, "flush"):
                try:
                    tail = decompressor.flush()
                except TypeError:
                    tail = b""
                if tail:
                    writer.write(tail)
            size, crc_ok = writer.commit()
            self._record_committed_bytes(size)
            return size, crc_ok
        except Exception:
            writer.abort(keep_partial=not self.config.cleanup_temp_on_cancel)
            raise
        finally:
            if zstd_spool is not None:
                zstd_spool.close()

    # Single file range download
    def _download_single(self, key: str) -> bool:
        if not self._control.wait():
            return False
        entry = self._resolve_entry(key)
        if entry is None:
            self._set_file_status(key, "error", error_msg="Entry not found in ZIP metadata", error_code="ENTRY_NOT_FOUND")
            self._emit_event("file_failed", key=key, status="failed", error_code="ENTRY_NOT_FOUND", error_message="Entry not found in ZIP metadata")
            return True

        with self._lock:
            existing_info = self._file_state(key)
            if self._is_cached_output_valid(entry, existing_info):
                self.on_progress(key, 100.0, "Done ✓")
                self._emit_event("file_completed", entry=entry, key=key, status="completed", bytes_written=entry.file_size, expected_bytes=entry.file_size, percentage=100.0, output_path=existing_info.get("output_path", ""))
                return False

        if entry.is_dir:
            if self.config.create_empty_folders:
                try:
                    dir_path = resolve_safe_member_path(
                        self.output_dir,
                        entry.filename,
                        preserve_structure=self.config.preserve_folder_structure,
                    )
                    os.makedirs(dir_path, exist_ok=True)
                    self._set_file_status(key, "done", bytes_written=0, crc_ok=True, error_msg="", output_path=dir_path)
                    self.on_progress(key, 100.0, "Folder created ✓")
                    self._emit_event("file_completed", entry=entry, key=key, status="completed", percentage=100.0, output_path=dir_path)
                    return False
                except Exception as exc:
                    mapped = map_exception(exc)
                    self._set_file_status(key, "error", error_msg=mapped.message, error_code=mapped.code)
                    self._emit_event("file_failed", entry=entry, key=key, status="failed", error_code=mapped.code, error_message=mapped.message)
                    return True
            self._set_file_status(key, "skipped", error_msg="Folder entry skipped")
            self._emit_event("file_skipped", entry=entry, key=key, status="skipped", percentage=100.0)
            return False

        if entry.is_encrypted:
            err = EncryptedEntryError("Encrypted ZIP entries are not supported.")
            mapped = map_exception(err)
            self._set_file_status(key, "error", error_msg=mapped.message, error_code=mapped.code)
            self.on_progress(key, 0.0, "Encrypted ✗")
            self._emit_event("file_failed", entry=entry, key=key, status="failed", error_code=mapped.code, error_message=mapped.message)
            return True

        self._set_file_status(key, "downloading")
        self.on_progress(key, 0.0, "Starting download…")
        self._emit_event("file_started", entry=entry, key=key, status="downloading", expected_bytes=entry.file_size, percentage=0.0)

        try:
            self._check_total_output_budget(entry.file_size)
            disposition, out_path = self._resolve_destination(key, entry)
        except Exception as exc:
            mapped = map_exception(exc)
            self._set_file_status(key, "error", error_msg=mapped.message, error_code=mapped.code)
            self.on_progress(key, 0.0, "Security Block ✗" if mapped.code == "UNSAFE_PATH" else "Blocked ✗")
            self._emit_event("file_failed", entry=entry, key=key, status="failed", error_code=mapped.code, error_message=mapped.message)
            return True

        if disposition == "skip":
            self._set_file_status(key, "skipped", error_msg="Skipped existing destination", output_path=out_path)
            self.on_progress(key, 100.0, "Skipped")
            self._emit_event("file_skipped", entry=entry, key=key, status="skipped", percentage=100.0, output_path=out_path)
            return False
        if disposition == "conflict":
            msg = f"Destination already exists: {out_path}"
            self._set_file_status(key, "conflict", error_msg=msg, error_code="DESTINATION_CONFLICT", output_path=out_path)
            self.on_progress(key, 0.0, "Conflict")
            self._emit_event("file_failed", entry=entry, key=key, status="conflict", error_code="DESTINATION_CONFLICT", error_message=msg, output_path=out_path)
            return True

        if entry.file_size == 0:
            writer = None
            try:
                writer = self._open_writer(entry, out_path)
                writer.commit()
                self._set_file_status(key, "done", bytes_written=0, crc_ok=True, error_msg="", error_code="", output_path=out_path)
                self.on_progress(key, 100.0, "Done ✓ (CRC OK)")
                self._emit_event("file_completed", entry=entry, key=key, status="completed", bytes_written=0, expected_bytes=0, percentage=100.0, output_path=out_path)
                return False
            except Exception as exc:
                if writer is not None:
                    writer.abort()
                mapped = map_exception(exc)
                self._set_file_status(key, "error", error_msg=mapped.message, error_code=mapped.code)
                self._emit_event("file_failed", entry=entry, key=key, status="failed", error_code=mapped.code, error_message=mapped.message)
                return True

        start, end = entry.header_offset, entry.header_offset + entry.raw_span - 1
        for attempt in range(self.config.max_retries + 1):
            if not self._control.wait():
                return False
            response = None
            try:
                response = self._http_client.get_range(
                    self.url, start, end,
                    timeout=(self.config.connect_timeout, self.config.read_timeout),
                )
                size, crc_ok = self._extract_response(response, entry, out_path, key)
                self._set_file_status(key, "done", bytes_written=size, crc_ok=crc_ok, error_msg="", error_code="", output_path=out_path)
                self.on_progress(key, 100.0, "Done ✓ (CRC OK)" if self.config.verify_crc else "Done ✓")
                self._emit_event(
                    "file_completed",
                    entry=entry,
                    key=key,
                    status="completed",
                    bytes_written=size,
                    expected_bytes=entry.file_size,
                    compressed_bytes=entry.compress_size,
                    percentage=100.0,
                    retry_count=attempt,
                    output_path=out_path,
                )
                return False
            except InterruptedError:
                self._set_file_status(key, "cancelled")
                return False
            except Exception as exc:
                mapped = map_exception(exc)
                non_retryable = mapped.code in (
                    "UNSAFE_PATH", "OUTPUT_LIMIT_EXCEEDED", "UNSUPPORTED_COMPRESSION",
                    "UNSUPPORTED_ENCRYPTED_ENTRY", "LINK_EXPIRED", "ACCESS_FORBIDDEN",
                    "ARCHIVE_NOT_FOUND", "RANGE_UNSUPPORTED", "DISK_FULL", "DISK_PERMISSION_DENIED",
                )
                if not non_retryable and attempt < self.config.max_retries and not self._control.cancelled:
                    log.warning("Download failed [%s], attempt %s: %s", entry.filename, attempt + 1, exc)
                    self._set_file_status(key, "retrying", retry_count=attempt + 1, error_msg=mapped.message, error_code=mapped.code)
                    self.on_progress(key, 0.0, f"Retry ({attempt + 1}/{self.config.max_retries})…")
                    self._emit_event(
                        "file_retrying",
                        entry=entry,
                        key=key,
                        status="retrying",
                        retry_count=attempt + 1,
                        error_code=mapped.code,
                        error_message=mapped.message,
                    )
                    if not self._retry_wait(attempt, f"Download {entry.filename}"):
                        return False
                    continue
                log.error("Single download failed [%s], range=%s-%s: %s", entry.filename, start, end, exc)
                self._set_file_status(key, "error", retry_count=attempt, error_msg=mapped.message, error_code=mapped.code)
                self.on_progress(key, 0.0, "Error ✗")
                self._emit_event(
                    "file_failed",
                    entry=entry,
                    key=key,
                    status="failed",
                    retry_count=attempt,
                    error_code=mapped.code,
                    error_message=mapped.message,
                    output_path=out_path,
                )
                return True
            finally:
                if response is not None:
                    response.close()
        return True

    def _download_individually(self, keys: list[str]) -> bool:
        had_error = False
        for key in keys:
            if self._control.cancelled:
                break
            if self._download_single(key):
                had_error = True
        return had_error

    # Batch range download. The configured span is capped; bytearray avoids the
    # list-of-chunks + join double-allocation in the previous implementation.
    def _download_batch(self, batch_keys: list[str]) -> bool:
        if not self._control.wait():
            return False
        key_entries = [(k, self._resolve_entry(k)) for k in batch_keys]
        key_entries = [(k, e) for k, e in key_entries if e is not None]
        if not key_entries:
            return False
        entries = [e for _k, e in key_entries]
        start = min(item.header_offset for item in entries)
        end = max(item.header_offset + item.raw_span for item in entries) - 1
        span = end - start + 1
        if span > self.max_batch_bytes:
            log.info("Batch span exceeds configured cap; falling back to individual streams")
            return self._download_individually(batch_keys)
        for key, entry in key_entries:
            self._set_file_status(key, "downloading")
            self.on_progress(key, 0.0, "Downloading… (batched)")
            self._emit_event("file_started", entry=entry, key=key, status="downloading", expected_bytes=entry.file_size, percentage=0.0)
        for attempt in range(self.config.max_retries + 1):
            response = None
            try:
                response = self._http_client.get_range(
                    self.url, start, end,
                    timeout=(self.config.connect_timeout, self.config.read_timeout),
                )
                data = bytearray()
                stream_step = min(self.chunk_size_bytes, 64 * 1024)
                last_report = time.monotonic()
                last_pct: dict[str, int] = {}
                for chunk in response.iter_content(chunk_size=stream_step):
                    if not chunk:
                        continue
                    if not self._control.wait():
                        return False
                    if self._rate_limiter:
                        self._rate_limiter.throttle(len(chunk))
                    data.extend(chunk)
                    self._speed_tracker.record_bytes(len(chunk))
                    if len(data) > span:
                        raise IOError("Server returned more bytes than requested for batch range")
                    now = time.monotonic()
                    if now - last_report >= 0.08:
                        last_report = now
                        loaded = len(data)
                        for b_key, b_entry in key_entries:
                            rel_start = max(0, b_entry.header_offset - start)
                            rel_span = max(1, b_entry.raw_span or b_entry.compress_size or 1)
                            if loaded <= rel_start:
                                continue
                            rec_bytes = min(rel_span, loaded - rel_start)
                            frac = min(1.0, rec_bytes / rel_span)
                            pct = min(95.0, frac * 95.0)
                            pct_bucket = int(pct)
                            if pct_bucket > last_pct.get(b_key, -1):
                                last_pct[b_key] = pct_bucket
                                approx_out = int(b_entry.file_size * frac * 0.95) if b_entry.file_size else 0
                                self.on_progress(b_key, pct, f"{human_size(approx_out)} / {human_size(b_entry.file_size)} (batched)")
                                self._emit_event(
                                    "file_progress",
                                    entry=b_entry,
                                    key=b_key,
                                    status="downloading",
                                    bytes_written=approx_out,
                                    expected_bytes=b_entry.file_size,
                                    compressed_bytes=rec_bytes,
                                    percentage=pct,
                                )
                if len(data) != span:
                    raise IOError(f"Truncated batch response: expected {span}, received {len(data)}")
                had_error = False
                for key, entry in key_entries:
                    if not self._control.wait():
                        return had_error
                    try:
                        if entry.is_encrypted:
                            raise EncryptedEntryError("Encrypted ZIP entries are not supported.")
                        self._check_total_output_budget(entry.file_size)
                        disposition, out_path = self._resolve_destination(key, entry)
                        if disposition == "skip":
                            self._set_file_status(key, "skipped", error_msg="Skipped existing destination", output_path=out_path)
                            self.on_progress(key, 100.0, "Skipped")
                            self._emit_event("file_skipped", entry=entry, key=key, status="skipped", percentage=100.0, output_path=out_path)
                            continue
                        if disposition == "conflict":
                            msg = f"Destination already exists: {out_path}"
                            self._set_file_status(key, "conflict", error_msg=msg, error_code="DESTINATION_CONFLICT", output_path=out_path)
                            self.on_progress(key, 0.0, "Conflict")
                            self._emit_event("file_failed", entry=entry, key=key, status="conflict", error_code="DESTINATION_CONFLICT", error_message=msg, output_path=out_path)
                            had_error = True
                            continue
                        size, crc_ok = self._extract_member_from_batch(data, entry.header_offset - start, entry, out_path)
                        self._record_committed_bytes(size)
                        self._set_file_status(key, "done", bytes_written=size, crc_ok=crc_ok, error_msg="", error_code="", output_path=out_path)
                        self.on_progress(key, 100.0, "Done ✓ (CRC OK)" if self.config.verify_crc else "Done ✓")
                        self._emit_event(
                            "file_completed",
                            entry=entry,
                            key=key,
                            status="completed",
                            bytes_written=size,
                            expected_bytes=entry.file_size,
                            compressed_bytes=entry.compress_size,
                            percentage=100.0,
                            retry_count=attempt,
                            output_path=out_path,
                        )
                    except (EncryptedEntryError, UnsafePathError, OutputLimitError) as exc:
                        mapped = map_exception(exc)
                        self._set_file_status(key, "error", error_msg=mapped.message, error_code=mapped.code)
                        self.on_progress(key, 0.0, "Error ✗")
                        self._emit_event("file_failed", entry=entry, key=key, status="failed", error_code=mapped.code, error_message=mapped.message)
                        had_error = True
                    except Exception as exc:
                        log.warning("Batch extraction failed [%s]; retrying as individual: %s", entry.filename, exc)
                        if self._download_single(key):
                            had_error = True
                return had_error
            except Exception as exc:
                if attempt < self.config.max_retries and not self._control.cancelled:
                    log.warning("Batch range %s-%s failed, attempt %s: %s", start, end, attempt + 1, exc)
                    if not self._retry_wait(attempt, "Batch download"):
                        return False
                    continue
                log.error("Batch failed; falling back to individual downloads: %s", exc)
                return self._download_individually(batch_keys)
            finally:
                if response is not None:
                    response.close()
        return False

    @staticmethod
    def _extract_member_from_bytes(buffer: bytes, rel_offset: int, entry: ZipEntry) -> bytes:
        """Backward-compatible in-memory extraction helper."""
        if entry.file_size == 0:
            return b""
        header = parse_local_header(buffer, rel_offset)
        csize = entry.compress_size or header.compressed_size
        if csize <= 0:
            csize = entry.raw_span - header.header_len
        start = header.data_offset
        end = start + csize
        if end > len(buffer):
            raise IOError(f"Truncated compressed data for {entry.filename}")
        return decompress_payload(bytes(buffer[start:end]), header.method, entry.file_size)

    def _extract_member_from_batch(self, buffer: bytearray, rel_offset: int, entry: ZipEntry, out_path: str) -> tuple[int, bool]:
        """Extract a batch member through the common output writer."""
        if entry.file_size > 0:
            header = parse_local_header(buffer, rel_offset)
            csize = entry.compress_size or header.compressed_size
            if csize <= 0:
                csize = entry.raw_span - header.header_len
            start = header.data_offset
            end = start + csize
            if end > len(buffer):
                raise IOError(f"Truncated compressed data for {entry.filename}")
            decompressed = self._extract_member_from_bytes(buffer, rel_offset, entry)
        else:
            decompressed = b""
        writer = self._open_writer(entry, out_path)
        try:
            if decompressed:
                writer.write(decompressed)
            return writer.commit()
        except Exception:
            writer.abort()
            raise

    def __del__(self):
        try:
            if not (self._thread and self._thread.is_alive()):
                self._http_client.close()
        except Exception:
            pass
