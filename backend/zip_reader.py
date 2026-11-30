"""
Drop-in, single-file remote ZIP metadata reader for ZipOpener.

Public API preserved:
    ZipEntry
    list_remote_zip(url, session=None, timeout=20)
    compute_folder_sizes_from_entries(entries)
    compute_folder_sizes(entries)                 # backward-compatible alias
    build_tree(entries)
    human_size(nbytes)
    folder_size(node)

Design:
- Direct HTTP Range + EOCD/Zip64 central-directory parsing.
- Optional RemoteZip fallback for archives not handled by the direct parser.
- Shared entry/span/path helpers used by both parser strategies.
- Bounded handling when a server ignores Range requests.
- Explicit HTTP and ZIP exceptions.
- No mandatory dependency beyond requests; remotezip is optional.
"""
from __future__ import annotations

import hashlib
import logging
import re
import struct
import time
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import pairwise
from typing import Any, Callable, Optional, Protocol, Sequence
from urllib.parse import urlparse

import requests

try:
    from backend.logger import get_logger
    log = get_logger()
except Exception:  # Allows this file to be used outside the original application.
    log = logging.getLogger(__name__)

try:
    from backend.security import (
        archive_head_folder_name,
        extract_content_disposition_filename,
        redact_url,
        url_display_name,
        url_host,
    )
except Exception:
    def redact_url(url: str, *, include_query_summary: bool = True) -> str:
        return url.split("?", 1)[0]

    def url_display_name(url: str) -> str:
        return url.rsplit("/", 1)[-1].split("?", 1)[0] or "remote-archive.zip"

    def url_host(url: str) -> str:
        return urlparse(url).hostname or ""

    def extract_content_disposition_filename(header_value: str) -> str:
        return ""

    def archive_head_folder_name(display_name: str) -> str:
        return display_name[:-4] if display_name.lower().endswith(".zip") else display_name


DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ZipOpener/2.0"
)
DEFAULT_TAIL_SIZE = 131072
DEFAULT_MAX_FULL_RESPONSE = 64 * 1024 * 1024

# ZIP structures (little-endian).
EOCD_STRUCT = struct.Struct("<4sHHHHIIH")       # 22 bytes
ZIP64_LOCATOR_STRUCT = struct.Struct("<4sIQI")  # 20 bytes
ZIP64_EOCD_FIXED_STRUCT = struct.Struct("<4sQHHIIQQQQ")  # 56 bytes
CD_HEADER_STRUCT = struct.Struct("<4sHHHHHHIIIHHHHHII")  # 46 bytes
LOCAL_HEADER_STRUCT = struct.Struct("<4sHHHHHIIIHH")  # 30 bytes

SIG_EOCD = b"PK\x05\x06"
SIG_ZIP64_LOCATOR = b"PK\x06\x07"
SIG_ZIP64_EOCD = b"PK\x06\x06"
SIG_CENTRAL_HEADER = b"PK\x01\x02"
SIG_LOCAL_HEADER = b"PK\x03\x04"

# Extra-field IDs.
EXTRA_ZIP64 = 0x0001
EXTRA_UNICODE_PATH = 0x7075


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class ZipOpenerError(Exception):
    """Base exception for this module."""


class RemoteHTTPError(ZipOpenerError, IOError):
    """An HTTP request failed or returned an unusable response."""


class ArchiveExpiredError(RemoteHTTPError):
    pass


class ArchiveForbiddenError(RemoteHTTPError):
    pass


class ArchiveNotFoundError(RemoteHTTPError):
    pass


class RateLimitError(RemoteHTTPError):
    pass


class RangeNotSupportedError(RemoteHTTPError):
    pass


class ZipFormatError(ZipOpenerError, ValueError):
    """The remote object is not a structurally valid supported ZIP archive."""


class UnsupportedZipFeatureError(ZipFormatError):
    """The ZIP feature is valid but cannot be safely handled by this reader."""


# ---------------------------------------------------------------------------
# Data model (same fields/defaults as the original public dataclass)
# ---------------------------------------------------------------------------

@dataclass
class ZipEntry:
    """Represents one file or directory in a remote ZIP archive."""
    filename: str
    file_size: int
    compress_size: int
    crc32: int
    is_dir: bool
    header_offset: int = 0
    raw_span: int = 0
    compress_type: int = 8
    entry_index: int = 0
    flags: Optional[int] = None
    entry_id: str = ""

    def __post_init__(self) -> None:
        if not self.entry_id:
            self.entry_id = f"e-{self.entry_index}-{self.header_offset}-{self.crc32 & 0xFFFFFFFF:08x}"

    @property
    def is_encrypted(self) -> Optional[bool]:
        if self.flags is None:
            return None
        return bool(self.flags & 0x1)


@dataclass
class ArchiveInspection:
    """Rich metadata and parsed entries returned by inspect_remote_zip."""
    entries: list[ZipEntry]
    source_url_redacted: str
    final_url_redacted: str
    host: str
    display_name: str
    archive_size: Optional[int]
    total_entries: int
    file_count: int
    folder_count: int
    zip64: Optional[bool]
    parser_strategy: str
    range_supported: Optional[bool]
    etag: str = ""
    last_modified: str = ""
    content_length: Optional[int] = None
    http_status: Optional[int] = None
    latency_ms: Optional[float] = None
    cd_offset: Optional[int] = None
    cd_size: Optional[int] = None
    eocd_offset: Optional[int] = None
    cd_fingerprint: str = ""
    validated_at: str = ""
    warnings: list[str] = field(default_factory=list)
    head_folder_name: str = ""


# ---------------------------------------------------------------------------
# Shared low-level helpers
# ---------------------------------------------------------------------------

def _check_http_response(resp: requests.Response, url: str) -> None:
    """Raise a typed, actionable error for unsuccessful HTTP responses."""
    status = resp.status_code
    if status == 410:
        raise ArchiveExpiredError(
            "The download link has expired (HTTP 410 Gone). "
            "Please generate a fresh download link."
        )
    if status == 403:
        raise ArchiveForbiddenError(
            "Access denied (HTTP 403 Forbidden). The link may be expired, "
            "IP-restricted, or require updated credentials."
        )
    if status == 404:
        raise ArchiveNotFoundError(
            "Remote ZIP archive not found (HTTP 404 Not Found). "
            "Please verify the URL."
        )
    if status == 429:
        raise RateLimitError(
            "Too many requests (HTTP 429 Rate Limit Exceeded). "
            "Please wait before retrying."
        )
    if status >= 400:
        raise RemoteHTTPError(
            f"Remote server returned HTTP {status} ({resp.reason}) for: {redact_url(url)}"
        )


def _looks_like_error_page(data: bytes, content_type: str = "") -> bool:
    """Best-effort detection of small HTML/JSON error payloads."""
    prefix = data[:512].decode("utf-8", errors="replace").lstrip().lower()
    ct = (content_type or "").lower()
    if "text/html" in ct or "application/json" in ct:
        return (
            "<html" in prefix or "<!doctype html" in prefix
            or '"error"' in prefix or "expired" in prefix
            or "access denied" in prefix
        )
    return "<html" in prefix or "<!doctype html" in prefix


def _read_response_limited(
    resp: requests.Response,
    *,
    limit: Optional[int] = None,
    chunk_size: int = 1024 * 1024,
) -> bytes:
    """Read response in chunks; optionally refuse oversized bodies."""
    chunks: list[bytes] = []
    total = 0
    for chunk in resp.iter_content(chunk_size=chunk_size):
        if not chunk:
            continue
        total += len(chunk)
        if limit is not None and total > limit:
            raise RangeNotSupportedError(
                "The server ignored the HTTP Range request and began sending "
                f"more than the configured {limit:,}-byte safety limit. "
                "Enable byte-range support on the server or use a suitable "
                "fallback/download strategy."
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _parse_content_range(value: str) -> tuple[int, int, int]:
    """Parse 'bytes START-END/TOTAL'; return (start, end, total)."""
    match = re.fullmatch(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", value.strip(), re.I)
    if not match or match.group(3) == "*":
        raise RemoteHTTPError(f"Invalid or unsupported Content-Range: {value!r}")
    start, end, total = map(int, match.groups())
    if end < start or total <= end:
        raise RemoteHTTPError(f"Inconsistent Content-Range: {value!r}")
    return start, end, total


def _fetch_range_bytes(
    session: requests.Session,
    url: str,
    start: int,
    end: int,
    timeout: int = 20,
    *,
    max_full_response: int = DEFAULT_MAX_FULL_RESPONSE,
) -> bytes:
    """Fetch inclusive byte range [start, end] and validate the response."""
    if start < 0 or end < start:
        raise ValueError(f"Invalid byte range: {start}-{end}")

    headers = {"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"}
    with session.get(
        url, headers=headers, stream=True, timeout=(timeout, timeout)
    ) as resp:
        _check_http_response(resp, url)

        if resp.status_code == 206:
            cr = resp.headers.get("Content-Range", "")
            actual_start, actual_end, _ = _parse_content_range(cr)
            if actual_start != start or actual_end != end:
                raise RemoteHTTPError(
                    f"Server returned range {actual_start}-{actual_end}; "
                    f"requested {start}-{end}."
                )
            data = _read_response_limited(resp, limit=end - start + 1)
            if len(data) != end - start + 1:
                raise RemoteHTTPError(
                    f"Truncated range response: expected {end-start+1} bytes, "
                    f"received {len(data)}."
                )
            return data

        if resp.status_code == 200:
            # Some servers ignore Range. Do not buffer an unbounded archive.
            data = _read_response_limited(resp, limit=max_full_response)
            if _looks_like_error_page(data, resp.headers.get("Content-Type", "")):
                raise RemoteHTTPError(
                    "Server returned a web/error page instead of ZIP data: "
                    + data[:180].decode("utf-8", errors="replace")
                )
            if start >= len(data):
                return b""
            return data[start:end + 1]

        raise RemoteHTTPError(
            f"Unexpected HTTP {resp.status_code} ({resp.reason}) "
            f"for byte range {start}-{end}."
        )


def _get_remote_size_and_tail(
    session: requests.Session,
    url: str,
    timeout: int = 20,
    *,
    tail_size: int = DEFAULT_TAIL_SIZE,
    max_full_response: int = DEFAULT_MAX_FULL_RESPONSE,
    probe_info: Optional[dict[str, Any]] = None,
    on_stage: Optional[Callable[[str, str], None]] = None,
) -> tuple[int, bytes, int]:
    """
    Return (archive_size, tail_bytes, tail_start).

    First tries a suffix Range request. Falls back to HEAD and then a
    one-byte Range probe plus a tail Range request.
    """
    def _emit(stage: str, msg: str) -> None:
        if on_stage is not None:
            on_stage(stage, msg)

    def _record_resp(resp: requests.Response, started: float, range_ok: Optional[bool]) -> None:
        if probe_info is None:
            return
        probe_info["http_status"] = resp.status_code
        probe_info["final_url"] = getattr(resp, "url", url) or url
        probe_info["etag"] = resp.headers.get("ETag", "") or ""
        probe_info["last_modified"] = resp.headers.get("Last-Modified", "") or ""
        cd_hdr = resp.headers.get("Content-Disposition", "") or ""
        if cd_hdr and not probe_info.get("content_disposition"):
            probe_info["content_disposition"] = cd_hdr
        cl = resp.headers.get("Content-Length")
        if cl and cl.isdigit():
            probe_info.setdefault("content_length", int(cl))
        if probe_info.get("latency_ms") is None:
            probe_info["latency_ms"] = round((time.monotonic() - started) * 1000.0, 1)
        if range_ok is not None:
            probe_info["range_supported"] = range_ok

    # Strategy 1: suffix range, normally one request.
    try:
        _emit("connecting", "Connecting to remote host…")
        t0 = time.monotonic()
        with session.get(
            url,
            headers={
                "Range": f"bytes=-{tail_size}",
                "Accept-Encoding": "identity",
            },
            stream=True,
            timeout=(timeout, timeout),
        ) as resp:
            _emit("checking_response", f"Received HTTP {resp.status_code}")
            _check_http_response(resp, url)
            if resp.status_code == 206:
                _emit("checking_range", "Server supports HTTP byte-range requests (206)")
                start, end, total = _parse_content_range(
                    resp.headers.get("Content-Range", "")
                )
                _record_resp(resp, t0, True)
                if probe_info is not None:
                    probe_info["content_length"] = total
                data = _read_response_limited(resp, limit=tail_size)
                if len(data) != end - start + 1:
                    raise RemoteHTTPError("Truncated suffix-range response.")
                return total, data, start

            if resp.status_code == 200:
                _emit("checking_range", "Server returned 200 OK instead of 206; checking bounded fallback")
                _record_resp(resp, t0, False)
                data = _read_response_limited(resp, limit=max_full_response)
                if _looks_like_error_page(
                    data, resp.headers.get("Content-Type", "")
                ):
                    raise RemoteHTTPError(
                        "Server returned an error page instead of ZIP data: "
                        + data[:180].decode("utf-8", errors="replace")
                    )
                content_length = resp.headers.get("Content-Length")
                total = int(content_length) if content_length and content_length.isdigit() else len(data)
                if probe_info is not None:
                    probe_info["content_length"] = total
                tail = data[-tail_size:]
                return total, tail, total - len(tail)

            raise RemoteHTTPError(
                f"Unexpected HTTP {resp.status_code} during suffix-range probe."
            )
    except (ArchiveExpiredError, ArchiveForbiddenError, ArchiveNotFoundError,
            RateLimitError, RemoteHTTPError):
        raise
    except Exception as exc:
        log.warning("Suffix-range probe failed (%s); trying size probes.", exc)

    # Strategy 2: HEAD.
    total_size: Optional[int] = None
    try:
        _emit("connecting", "Probing archive size via HEAD…")
        t0 = time.monotonic()
        with session.head(
            url, allow_redirects=True, timeout=(timeout, timeout)
        ) as resp:
            _emit("checking_response", f"HEAD returned HTTP {resp.status_code}")
            _check_http_response(resp, url)
            accept_ranges = resp.headers.get("Accept-Ranges", "").lower()
            _record_resp(resp, t0, True if accept_ranges == "bytes" else None)
            content_length = resp.headers.get("Content-Length")
            if content_length and content_length.isdigit():
                candidate = int(content_length)
                if candidate > 0:
                    total_size = candidate
    except (ArchiveExpiredError, ArchiveForbiddenError, ArchiveNotFoundError,
            RateLimitError):
        raise
    except Exception as exc:
        log.debug("HEAD size probe failed: %s", exc)

    # Strategy 3: one-byte range probe.
    if total_size is None:
        _emit("checking_range", "Probing byte-range support (bytes=0-0)…")
        t0 = time.monotonic()
        with session.get(
            url,
            headers={"Range": "bytes=0-0", "Accept-Encoding": "identity"},
            stream=True,
            timeout=(timeout, timeout),
        ) as resp:
            _check_http_response(resp, url)
            if resp.status_code == 206:
                _, _, total_size = _parse_content_range(
                    resp.headers.get("Content-Range", "")
                )
                _record_resp(resp, t0, True)
                _read_response_limited(resp, limit=1)
            elif resp.status_code == 200:
                _record_resp(resp, t0, False)
                cl = resp.headers.get("Content-Length")
                if cl and cl.isdigit():
                    total_size = int(cl)
                else:
                    raise RangeNotSupportedError(
                        "Server ignored the size-probe Range request and did "
                        "not provide Content-Length."
                    )
            else:
                raise RemoteHTTPError(
                    f"Unexpected HTTP {resp.status_code} during size probe."
                )

    if total_size is None or total_size < EOCD_STRUCT.size:
        raise ZipFormatError(
            f"Could not determine a valid remote ZIP size for: {redact_url(url)}"
        )

    tail_len = min(total_size, tail_size)
    tail_start = total_size - tail_len
    tail = _fetch_range_bytes(
        session, url, tail_start, total_size - 1, timeout,
        max_full_response=max_full_response,
    )
    if len(tail) != tail_len:
        raise RemoteHTTPError("Could not retrieve the complete ZIP tail.")
    return total_size, tail, tail_start


def _iter_extra_fields(extra: bytes):
    """Yield (tag, payload) for structurally valid ZIP extra fields."""
    pos = 0
    while pos < len(extra):
        if pos + 4 > len(extra):
            raise ZipFormatError("Truncated ZIP extra-field header.")
        tag, size = struct.unpack_from("<HH", extra, pos)
        pos += 4
        end = pos + size
        if end > len(extra):
            raise ZipFormatError("Truncated ZIP extra-field payload.")
        yield tag, extra[pos:end]
        pos = end


def _decode_filename(raw_name: bytes, flags: int, extra: bytes) -> str:
    """Decode a ZIP filename, including the Info-ZIP Unicode Path field."""
    if flags & (1 << 11):
        try:
            return raw_name.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ZipFormatError("Invalid UTF-8 filename with UTF-8 flag set.") from exc

    decoded = raw_name.decode("cp437")
    for tag, payload in _iter_extra_fields(extra):
        if tag != EXTRA_UNICODE_PATH or len(payload) < 5:
            continue
        version = payload[0]
        expected_crc = struct.unpack_from("<I", payload, 1)[0]
        if version == 1 and (zlib.crc32(raw_name) & 0xFFFFFFFF) == expected_crc:
            try:
                return payload[5:].decode("utf-8")
            except UnicodeDecodeError:
                break
    return decoded


def _resolve_zip64_values(
    extra: bytes,
    *,
    uncomp_size: int,
    comp_size: int,
    header_offset: int,
    disk_start: int,
) -> tuple[int, int, int, int]:
    """Resolve sentinel fields from Zip64 extra field in mandated field order."""
    needs = (
        uncomp_size == 0xFFFFFFFF,
        comp_size == 0xFFFFFFFF,
        header_offset == 0xFFFFFFFF,
        disk_start == 0xFFFF,
    )
    if not any(needs):
        return uncomp_size, comp_size, header_offset, disk_start

    zip64_payload = None
    for tag, payload in _iter_extra_fields(extra):
        if tag == EXTRA_ZIP64:
            zip64_payload = payload
            break
    if zip64_payload is None:
        raise ZipFormatError("Required Zip64 extra field is missing.")

    values = [uncomp_size, comp_size, header_offset, disk_start]
    pos = 0
    for index, required in enumerate(needs):
        if not required:
            continue
        width = 4 if index == 3 else 8
        if pos + width > len(zip64_payload):
            raise ZipFormatError("Truncated Zip64 extended information field.")
        values[index] = int.from_bytes(
            zip64_payload[pos:pos + width], "little"
        )
        pos += width
    return tuple(values)  # type: ignore[return-value]


def _find_eocd(tail: bytes, tail_start: int) -> tuple[int, tuple[Any, ...]]:
    """
    Find an EOCD whose declared comment ends exactly at the end of the
    fetched archive tail. This avoids false signatures inside comments.
    """
    search_end = len(tail)
    while True:
        idx = tail.rfind(SIG_EOCD, 0, search_end)
        if idx < 0:
            raise ZipFormatError("End of Central Directory (EOCD) not found.")
        if idx + EOCD_STRUCT.size <= len(tail):
            fields = EOCD_STRUCT.unpack_from(tail, idx)
            comment_len = fields[-1]
            if idx + EOCD_STRUCT.size + comment_len == len(tail):
                return idx, fields
        search_end = idx


# ---------------------------------------------------------------------------
# ZIP metadata parsing
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _ArchiveDirectory:
    total_entries: int
    cd_size: int
    cd_offset: int
    eocd_offset: int
    zip64: bool = False


class DirectZipParser:
    """Direct HTTP Range ZIP/Zip64 parser."""

    def __init__(
        self,
        http_session: requests.Session,
        *,
        timeout: int = 20,
        max_full_response: int = DEFAULT_MAX_FULL_RESPONSE,
    ) -> None:
        self.session = http_session
        self.timeout = timeout
        self.max_full_response = max_full_response

    def _fetch(self, url: str, start: int, end: int) -> bytes:
        return _fetch_range_bytes(
            self.session, url, start, end, self.timeout,
            max_full_response=self.max_full_response,
        )

    def _read_directory(
        self,
        url: str,
        *,
        probe_info: Optional[dict[str, Any]] = None,
        on_stage: Optional[Callable[[str, str], None]] = None,
    ) -> tuple[_ArchiveDirectory, int]:
        total_size, tail, tail_start = _get_remote_size_and_tail(
            self.session, url, self.timeout,
            max_full_response=self.max_full_response,
            probe_info=probe_info,
            on_stage=on_stage,
        )
        if on_stage is not None:
            on_stage("reading_metadata", "Reading ZIP central directory metadata…")
        eocd_idx, fields = _find_eocd(tail, tail_start)
        (
            _sig, disk_no, cd_disk, entries_on_disk, total_entries,
            cd_size, cd_offset, _comment_len
        ) = fields

        if disk_no != 0 or cd_disk != 0 or entries_on_disk != total_entries:
            raise UnsupportedZipFeatureError(
                "Multi-disk/spanned ZIP archives are not supported."
            )

        eocd_absolute = tail_start + eocd_idx
        zip64 = (
            total_entries == 0xFFFF
            or cd_size == 0xFFFFFFFF
            or cd_offset == 0xFFFFFFFF
        )

        # Locator is immediately before EOCD for a standard Zip64 archive.
        locator_idx = eocd_idx - ZIP64_LOCATOR_STRUCT.size
        locator_present = (
            locator_idx >= 0
            and tail[locator_idx:locator_idx + 4] == SIG_ZIP64_LOCATOR
        )
        if locator_present:
            zip64 = True

        if zip64:
            if not locator_present:
                raise ZipFormatError(
                    "Zip64 metadata is required but its locator is missing."
                )
            loc_sig, z64_disk, z64_offset, total_disks = (
                ZIP64_LOCATOR_STRUCT.unpack_from(tail, locator_idx)
            )
            if z64_disk != 0 or total_disks != 1:
                raise UnsupportedZipFeatureError(
                    "Multi-disk Zip64 archives are not supported."
                )

            # The locator offset is ZIP-relative. First try it as an absolute
            # offset, then infer a prepended-data adjustment from the EOCD.
            z64_record = self._fetch(url, z64_offset, z64_offset + 55)
            if not z64_record.startswith(SIG_ZIP64_EOCD):
                raise ZipFormatError("Zip64 EOCD record signature is invalid.")

            z_fields = ZIP64_EOCD_FIXED_STRUCT.unpack_from(z64_record)
            (
                _zsig, z_record_size, _made, _needed, z_disk, z_cd_disk,
                z_entries_disk, z_entries_total, z_cd_size, z_cd_offset
            ) = z_fields
            if z_record_size < 44:
                raise ZipFormatError("Zip64 EOCD record is too short.")
            if z_disk != 0 or z_cd_disk != 0 or z_entries_disk != z_entries_total:
                raise UnsupportedZipFeatureError(
                    "Multi-disk Zip64 archives are not supported."
                )

            # Determine the physical offset correction using the location
            # of the Zip64 EOCD record and its recorded ZIP-relative offset.
            zip64_physical_offset = z64_offset
            offset_adjustment = 0
            if zip64_physical_offset < eocd_absolute:
                # For prepended/SFX archives, physical and recorded offsets
                # can differ. The record's own location gives the correction.
                offset_adjustment = zip64_physical_offset - z64_offset

            total_entries = z_entries_total
            cd_size = z_cd_size
            cd_offset = z_cd_offset + offset_adjustment

        if total_entries < 0 or cd_size < 0 or cd_offset < 0:
            raise ZipFormatError("Negative central-directory metadata.")
        if cd_offset + cd_size > total_size:
            raise ZipFormatError(
                "Central directory extends beyond the remote archive."
            )
        if total_entries > 0 and cd_size == 0:
            raise ZipFormatError("Central directory is empty but entries exist.")

        return (
            _ArchiveDirectory(
                total_entries=int(total_entries),
                cd_size=int(cd_size),
                cd_offset=int(cd_offset),
                eocd_offset=eocd_absolute,
                zip64=zip64,
            ),
            total_size,
        )

    def parse(self, url: str) -> list[ZipEntry]:
        entries, _meta = self.parse_with_metadata(url)
        return entries

    def parse_with_metadata(
        self,
        url: str,
        *,
        on_stage: Optional[Callable[[str, str], None]] = None,
    ) -> tuple[list[ZipEntry], dict[str, Any]]:
        probe_info: dict[str, Any] = {}
        directory, total_size = self._read_directory(
            url, probe_info=probe_info, on_stage=on_stage
        )
        meta: dict[str, Any] = {
            **probe_info,
            "archive_size": total_size,
            "zip64": directory.zip64,
            "cd_offset": directory.cd_offset,
            "cd_size": directory.cd_size,
            "eocd_offset": directory.eocd_offset,
            "parser_strategy": "Direct HTTP Range",
        }
        if directory.cd_size == 0:
            meta["cd_fingerprint"] = hashlib.sha256(b"empty-cd").hexdigest()
            return [], meta

        cd_data = self._fetch(
            url,
            directory.cd_offset,
            directory.cd_offset + directory.cd_size - 1,
        )
        if len(cd_data) != directory.cd_size:
            raise ZipFormatError("Central directory response is truncated.")
        meta["cd_fingerprint"] = hashlib.sha256(cd_data).hexdigest()

        if on_stage is not None:
            on_stage("building_model", "Building archive entry model…")

        entries: list[ZipEntry] = []
        offsets: list[int] = []
        pos = 0
        data_len = len(cd_data)
        entry_idx = 0

        while pos < data_len:
            if pos + CD_HEADER_STRUCT.size > data_len:
                raise ZipFormatError("Truncated central-directory file header.")
            if cd_data[pos:pos + 4] != SIG_CENTRAL_HEADER:
                raise ZipFormatError(
                    f"Invalid central-directory signature at byte {pos}."
                )

            values = CD_HEADER_STRUCT.unpack_from(cd_data, pos)
            (
                _sig, _ver_made, _ver_needed, flags, method, _mtime, _mdate,
                crc32, comp_size, uncomp_size, fn_len, extra_len,
                comment_len, disk_start, _int_attr, _ext_attr, header_offset
            ) = values

            record_end = (
                pos + CD_HEADER_STRUCT.size + fn_len + extra_len + comment_len
            )
            if record_end > data_len:
                raise ZipFormatError(
                    "Central-directory record exceeds declared directory size."
                )

            name_start = pos + CD_HEADER_STRUCT.size
            raw_name = cd_data[name_start:name_start + fn_len]
            extra_start = name_start + fn_len
            extra = cd_data[extra_start:extra_start + extra_len]
            filename = _decode_filename(raw_name, flags, extra)

            uncomp_size, comp_size, header_offset, disk_start = (
                _resolve_zip64_values(
                    extra,
                    uncomp_size=uncomp_size,
                    comp_size=comp_size,
                    header_offset=header_offset,
                    disk_start=disk_start,
                )
            )
            if disk_start != 0:
                raise UnsupportedZipFeatureError(
                    "Central-directory entry references another disk."
                )

            if uncomp_size < 0 or comp_size < 0 or header_offset < 0:
                raise ZipFormatError("Negative entry size or header offset.")

            is_dir = filename.endswith(("/", "\\"))
            entries.append(
                ZipEntry(
                    filename=filename,
                    file_size=int(uncomp_size),
                    compress_size=int(comp_size),
                    crc32=int(crc32),
                    is_dir=is_dir,
                    header_offset=int(header_offset),
                    raw_span=0,  # Calculated once after parsing all entries.
                    compress_type=int(method),
                    entry_index=entry_idx,
                    flags=int(flags),
                )
            )
            entry_idx += 1
            offsets.append(int(header_offset))
            pos = record_end

        if len(entries) != directory.total_entries:
            raise ZipFormatError(
                "Central-directory entry count mismatch: "
                f"EOCD declares {directory.total_entries}, parsed {len(entries)}."
            )

        spans = calculate_raw_spans(
            entries, directory.cd_offset, directory.cd_size
        )
        for entry in entries:
            entry.raw_span = spans.get(entry.header_offset, 0)

        file_count = sum(not entry.is_dir for entry in entries)
        log.info(
            "Loaded %d entries (%d files). Central directory offset: %d",
            len(entries), file_count, directory.cd_offset,
        )
        return entries, meta


# ---------------------------------------------------------------------------
# Shared entry/span helpers and fallback parser
# ---------------------------------------------------------------------------

def calculate_raw_spans(
    entries: Sequence[ZipEntry],
    central_directory_offset: int,
    central_directory_size: int = 0,
) -> dict[int, int]:
    """
    Estimate the byte interval from each local-header offset to the next
    local-header/central-directory boundary.

    This is a bounded archive region, NOT the exact compressed member length.
    Exact member data length is ZipEntry.compress_size; callers must parse the
    local header/data descriptor when they need the exact local-record extent.
    """
    offsets = sorted({e.header_offset for e in entries if e.header_offset >= 0})
    if not offsets:
        return {}

    boundary = central_directory_offset
    if boundary <= offsets[-1]:
        # Defensive fallback for unusual archives with adjusted offsets.
        boundary = offsets[-1] + 1

    boundaries = offsets + [boundary]
    spans: dict[int, int] = {}
    for start, end in pairwise(boundaries):
        spans[start] = max(0, end - start)
    return spans


def _make_entries_from_zipinfos(infolist: Sequence[Any], start_dir: int) -> list[ZipEntry]:
    """Shared conversion/span logic for RemoteZip fallback results."""
    entries: list[ZipEntry] = []
    for idx, info in enumerate(infolist):
        filename = info.filename
        flag_bits = getattr(info, "flag_bits", None)
        entries.append(
            ZipEntry(
                filename=filename,
                file_size=int(info.file_size),
                compress_size=int(info.compress_size),
                crc32=int(info.CRC),
                is_dir=bool(info.is_dir()) if callable(getattr(info, "is_dir", None))
                       else filename.endswith(("/", "\\")),
                header_offset=int(getattr(info, "header_offset", 0)),
                raw_span=0,
                compress_type=int(getattr(info, "compress_type", 8)),
                entry_index=idx,
                flags=int(flag_bits) if flag_bits is not None else None,
            )
        )
    spans = calculate_raw_spans(entries, int(start_dir))
    for entry in entries:
        entry.raw_span = spans.get(entry.header_offset, 0)
    return entries


def compute_entries_fingerprint(entries: Sequence[ZipEntry]) -> str:
    """Compute a deterministic fingerprint over parsed archive entries."""
    h = hashlib.sha256()
    for e in entries:
        h.update(
            f"{e.entry_index}|{e.filename}|{e.file_size}|{e.compress_size}|"
            f"{e.crc32}|{e.header_offset}|{e.compress_type}|{int(e.is_dir)}\n".encode("utf-8", errors="replace")
        )
    return h.hexdigest()


class RemoteZipFallbackParser:
    """Optional compatibility parser backed by the third-party remotezip package."""

    def __init__(self, session: requests.Session, timeout: int = 20) -> None:
        self.session = session
        self.timeout = timeout

    def parse(self, url: str) -> list[ZipEntry]:
        entries, _meta = self.parse_with_metadata(url)
        return entries

    def parse_with_metadata(self, url: str) -> tuple[list[ZipEntry], dict[str, Any]]:
        try:
            from remotezip import RemoteZip
        except ImportError as exc:
            raise ZipOpenerError(
                "The direct ZIP parser failed and the optional 'remotezip' "
                "package is not installed."
            ) from exc

        log.info("Executing RemoteZip fallback parser...")
        t0 = time.monotonic()
        with RemoteZip(url, session=self.session, timeout=self.timeout) as archive:
            infos = archive.infolist()
            start_dir = int(getattr(archive, "start_dir", 0))
            entries = _make_entries_from_zipinfos(infos, start_dir)
            archive_size = getattr(archive, "_file_size", None)
        latency = round((time.monotonic() - t0) * 1000.0, 1)

        file_count = sum(not entry.is_dir for entry in entries)
        log.info(
            "Fallback parser loaded %d entries (%d files).",
            len(entries), file_count,
        )
        meta: dict[str, Any] = {
            "archive_size": int(archive_size) if isinstance(archive_size, int) and archive_size >= 0 else None,
            "zip64": None,
            "cd_offset": start_dir if start_dir > 0 else None,
            "cd_size": None,
            "eocd_offset": None,
            "parser_strategy": "RemoteZip Fallback",
            "range_supported": None,
            "latency_ms": latency,
            "cd_fingerprint": compute_entries_fingerprint(entries),
        }
        return entries, meta


class RemoteZipLister:
    """Coordinates parser strategies while preserving HTTP error semantics."""

    def __init__(
        self,
        session: requests.Session,
        *,
        timeout: int = 20,
        max_full_response: int = DEFAULT_MAX_FULL_RESPONSE,
    ) -> None:
        self.session = session
        self.timeout = timeout
        self.direct_parser = DirectZipParser(
            session, timeout=timeout, max_full_response=max_full_response
        )
        self.fallback_parser = RemoteZipFallbackParser(session, timeout=timeout)

    def list(self, url: str) -> list[ZipEntry]:
        entries, _meta = self.inspect(url)
        return entries

    def inspect(
        self,
        url: str,
        *,
        on_stage: Optional[Callable[[str, str], None]] = None,
    ) -> tuple[list[ZipEntry], dict[str, Any]]:
        try:
            return self.direct_parser.parse_with_metadata(url, on_stage=on_stage)
        except (
            ArchiveExpiredError,
            ArchiveForbiddenError,
            ArchiveNotFoundError,
            RateLimitError,
        ):
            raise
        except Exception as direct_error:
            log.warning(
                "Direct central-directory parsing failed (%s); trying fallback.",
                direct_error,
            )
            if on_stage is not None:
                on_stage("reading_metadata", "Trying RemoteZip compatibility parser…")
            try:
                entries, meta = self.fallback_parser.parse_with_metadata(url)
                if on_stage is not None:
                    on_stage("building_model", "Building archive entry model…")
                meta.setdefault("warnings", []).append(f"Direct parser fell back: {direct_error}")
                return entries, meta
            except Exception as fallback_error:
                raise ZipFormatError(
                    f"Direct parser failed: {direct_error}. "
                    f"RemoteZip fallback failed: {fallback_error}"
                ) from direct_error


# ---------------------------------------------------------------------------
# Backward-compatible public API
# ---------------------------------------------------------------------------

def list_remote_zip(
    url: str,
    session: Optional[requests.Session] = None,
    timeout: int = 20,
) -> list[ZipEntry]:
    """
    Open a remote ZIP and return ZipEntry objects.

    Signature and return type intentionally match the original implementation.
    If a caller supplies a requests.Session, it remains caller-owned and is
    not closed by this function.
    """
    log.info("Opening remote ZIP central directory: %s", redact_url(url))
    own_session = session is None
    sess = session if session is not None else requests.Session()

    # Do not mutate a caller-owned Session's headers. Apply defaults per request
    # by updating a temporary copy and restoring only for internally-owned use.
    original_headers = sess.headers.copy()
    try:
        sess.headers.setdefault("User-Agent", DEFAULT_USER_AGENT)
        sess.headers.setdefault("Accept-Encoding", "identity")
        return RemoteZipLister(sess, timeout=timeout).list(url)
    finally:
        if own_session:
            sess.close()
        else:
            # Restore headers to avoid externally visible side effects.
            sess.headers.clear()
            sess.headers.update(original_headers)


def inspect_remote_zip(
    url: str,
    *,
    session: Optional[requests.Session] = None,
    timeout: int = 20,
    max_full_response: int = DEFAULT_MAX_FULL_RESPONSE,
    on_stage: Optional[Callable[[str, str], None]] = None,
) -> ArchiveInspection:
    """Open a remote ZIP and return full ArchiveInspection metadata + entries."""
    def _emit(stage: str, msg: str) -> None:
        if on_stage is not None:
            on_stage(stage, msg)

    _emit("validating_url", "Validating URL…")
    log.info("Inspecting remote ZIP: %s", redact_url(url))
    own_session = session is None
    sess = session if session is not None else requests.Session()
    original_headers = sess.headers.copy()
    try:
        sess.headers.setdefault("User-Agent", DEFAULT_USER_AGENT)
        sess.headers.setdefault("Accept-Encoding", "identity")
        entries, meta = RemoteZipLister(
            sess, timeout=timeout, max_full_response=max_full_response
        ).inspect(url, on_stage=on_stage)
        file_count = sum(1 for e in entries if not e.is_dir)
        folder_count = sum(1 for e in entries if e.is_dir)
        final_url = meta.get("final_url") or url
        cd_filename = extract_content_disposition_filename(meta.get("content_disposition", ""))
        display_name = cd_filename or url_display_name(final_url) or url_display_name(url)
        head_folder = archive_head_folder_name(display_name)
        inspection = ArchiveInspection(
            entries=entries,
            source_url_redacted=redact_url(url),
            final_url_redacted=redact_url(final_url),
            host=url_host(final_url) or url_host(url),
            display_name=display_name,
            head_folder_name=head_folder,
            archive_size=meta.get("archive_size"),
            total_entries=len(entries),
            file_count=file_count,
            folder_count=folder_count,
            zip64=meta.get("zip64"),
            parser_strategy=meta.get("parser_strategy", "Unknown"),
            range_supported=meta.get("range_supported"),
            etag=meta.get("etag", "") or "",
            last_modified=meta.get("last_modified", "") or "",
            content_length=meta.get("content_length"),
            http_status=meta.get("http_status"),
            latency_ms=meta.get("latency_ms"),
            cd_offset=meta.get("cd_offset"),
            cd_size=meta.get("cd_size"),
            eocd_offset=meta.get("eocd_offset"),
            cd_fingerprint=meta.get("cd_fingerprint") or compute_entries_fingerprint(entries),
            validated_at=datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            warnings=list(meta.get("warnings") or []),
        )
        _emit("ready", f"Loaded {len(entries)} entries ({file_count} files)")
        return inspection
    finally:
        if own_session:
            sess.close()
        else:
            sess.headers.clear()
            sess.headers.update(original_headers)


# ---------------------------------------------------------------------------
# Folder-size aggregation
# ---------------------------------------------------------------------------

def compute_folder_sizes_from_entries(entries: list[ZipEntry]) -> dict[str, int]:
    """
    Return folder path -> total uncompressed size of descendant files.

    Both 'folder' and 'folder/' keys are emitted. Empty folders are not
    assigned a size, matching the original function's behavior.
    """
    canonical_sizes: dict[str, int] = {}

    for entry in entries:
        if entry.is_dir or entry.file_size <= 0:
            continue

        # Preserve ZIP path separators; ignore empty components caused by
        # repeated separators rather than creating phantom folder keys.
        parts = [part for part in entry.filename.rstrip("/").split("/") if part]
        if len(parts) < 2:
            continue

        prefix_parts: list[str] = []
        size = entry.file_size
        for part in parts[:-1]:
            prefix_parts.append(part)
            path = "/".join(prefix_parts)
            canonical_sizes[path] = canonical_sizes.get(path, 0) + size

    result: dict[str, int] = {}
    for path, size in canonical_sizes.items():
        result[path] = size
        result[path + "/"] = size
    return result


# Backward compatibility alias: keep the original callable name.
compute_folder_sizes = compute_folder_sizes_from_entries


# ---------------------------------------------------------------------------
# Tree builder and utilities
# ---------------------------------------------------------------------------

def build_tree(entries: list[ZipEntry]) -> dict:
    """
    Build a nested dictionary from flat ZipEntry objects.

    Retains the original simple tree shape for ordinary archives. For duplicate
    filenames or file/directory collisions, the latest entry still occupies
    the same key (matching the old behavior); callers needing duplicate-entry
    preservation should use the original flat entries list.
    """
    root: dict = {}
    for entry in entries:
        path = entry.filename.rstrip("/")
        if not path:
            continue
        parts = path.split("/")
        node = root

        if entry.is_dir:
            for part in parts:
                if not part:
                    continue
                existing = node.get(part)
                if not isinstance(existing, dict):
                    node[part] = {}
                node = node[part]
        else:
            for part in parts[:-1]:
                if not part:
                    continue
                existing = node.get(part)
                if not isinstance(existing, dict):
                    node[part] = {}
                node = node[part]
            if parts[-1]:
                node[parts[-1]] = entry
    return root


def human_size(nbytes: int) -> str:
    """Return a human-readable file size string with one decimal place."""
    value = float(nbytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024:
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} PB"


def folder_size(node: dict) -> int:
    """Iteratively sum file_size for all ZipEntry leaves in a tree."""
    total = 0
    stack = [node]
    while stack:
        current = stack.pop()
        for child in current.values():
            if isinstance(child, dict):
                stack.append(child)
            elif isinstance(child, ZipEntry):
                total += child.file_size
    return total


__all__ = [
    "ZipEntry",
    "ArchiveInspection",
    "ZipOpenerError",
    "RemoteHTTPError",
    "ArchiveExpiredError",
    "ArchiveForbiddenError",
    "ArchiveNotFoundError",
    "RateLimitError",
    "RangeNotSupportedError",
    "ZipFormatError",
    "UnsupportedZipFeatureError",
    "list_remote_zip",
    "inspect_remote_zip",
    "compute_entries_fingerprint",
    "compute_folder_sizes_from_entries",
    "compute_folder_sizes",
    "build_tree",
    "human_size",
    "folder_size",
]
