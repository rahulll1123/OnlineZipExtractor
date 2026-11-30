"""Stable error codes and actionable user-facing messages."""
from __future__ import annotations

from dataclasses import dataclass
import errno
import requests

from backend.security import redact_text
from backend.zip_reader import (
    ArchiveExpiredError,
    ArchiveForbiddenError,
    ArchiveNotFoundError,
    RangeNotSupportedError,
    RateLimitError,
    RemoteHTTPError,
    UnsupportedZipFeatureError,
    ZipFormatError,
)


@dataclass(frozen=True)
class MappedError:
    code: str
    title: str
    message: str
    detail: str = ""


class EncryptedEntryError(UnsupportedZipFeatureError):
    """Raised when attempting to extract an encrypted ZIP entry."""


class DestinationConflictError(IOError):
    """Raised when destination exists and policy refuses overwrite."""


class OutputLimitError(ValueError):
    """Raised when extracted output exceeds configured safety limits."""


class UnsafePathError(ValueError):
    """Raised when an entry path attempts traversal or invalid destination."""


class VerificationError(IOError):
    """Raised when CRC32 or uncompressed output size verification fails."""


def map_exception(exc: BaseException) -> MappedError:
    """Convert any backend or OS exception into a stable code + actionable message."""
    raw = redact_text(str(exc))

    if isinstance(exc, InterruptedError):
        return MappedError("CANCELLED", "Cancelled", "Operation was cancelled by user.", raw)

    if isinstance(exc, ArchiveExpiredError):
        return MappedError(
            "LINK_EXPIRED",
            "Download link expired",
            "The remote link returned HTTP 410 Gone. Request a fresh download URL and try again.",
            raw,
        )
    if isinstance(exc, ArchiveForbiddenError):
        return MappedError(
            "ACCESS_FORBIDDEN",
            "Access denied",
            "The server returned HTTP 403 Forbidden. Check link permissions, IP restrictions, or credentials.",
            raw,
        )
    if isinstance(exc, ArchiveNotFoundError):
        return MappedError(
            "ARCHIVE_NOT_FOUND",
            "Archive not found",
            "The server returned HTTP 404 Not Found. Verify the URL is correct and still available.",
            raw,
        )
    if isinstance(exc, RateLimitError):
        return MappedError(
            "RATE_LIMITED",
            "Rate limited",
            "Too many requests (HTTP 429). Wait briefly or lower concurrent workers before retrying.",
            raw,
        )
    if isinstance(exc, RangeNotSupportedError):
        return MappedError(
            "RANGE_UNSUPPORTED",
            "Byte-range requests not supported",
            "The server ignored byte-range requests. Selective extraction requires a server supporting HTTP Range (206).",
            raw,
        )
    if isinstance(exc, RemoteHTTPError):
        return MappedError(
            "HTTP_ERROR",
            "Remote HTTP error",
            raw or "The remote server returned an HTTP error.",
            raw,
        )
    if isinstance(exc, requests.Timeout):
        return MappedError(
            "NETWORK_TIMEOUT",
            "Connection timed out",
            "The remote server took too long to respond. Check your network or increase timeout settings.",
            raw,
        )
    if isinstance(exc, requests.RequestException):
        return MappedError(
            "NETWORK_ERROR",
            "Network error",
            "Could not reach the remote server. Check your internet connection, proxy, or firewall.",
            raw,
        )
    if isinstance(exc, EncryptedEntryError) or "encrypted" in raw.lower():
        return MappedError(
            "UNSUPPORTED_ENCRYPTED_ENTRY",
            "Encrypted entry unsupported",
            "This ZIP entry is encrypted and cannot be extracted without password support.",
            raw,
        )
    if isinstance(exc, UnsupportedZipFeatureError):
        return MappedError(
            "UNSUPPORTED_ZIP_FEATURE",
            "Unsupported ZIP feature",
            raw or "This archive uses a ZIP feature that is not supported.",
            raw,
        )
    if isinstance(exc, NotImplementedError):
        return MappedError(
            "UNSUPPORTED_COMPRESSION",
            "Unsupported compression method",
            raw or "This entry uses an unsupported compression method.",
            raw,
        )
    if isinstance(exc, ZipFormatError):
        return MappedError(
            "INVALID_ZIP",
            "Invalid or corrupted ZIP metadata",
            "Could not parse valid ZIP metadata from this URL. Verify the link points directly to a ZIP file.",
            raw,
        )
    if isinstance(exc, DestinationConflictError):
        return MappedError(
            "DESTINATION_CONFLICT",
            "Destination file exists",
            raw or "A file already exists at the destination path.",
            raw,
        )
    if isinstance(exc, UnsafePathError) or "traversal" in raw.lower() or "unsafe absolute path" in raw.lower():
        return MappedError(
            "UNSAFE_PATH",
            "Unsafe path blocked",
            "The archive entry path attempts directory traversal or an unsafe destination and was blocked.",
            raw,
        )
    if isinstance(exc, OutputLimitError) or "zip bomb" in raw.lower() or "limit exceeded" in raw.lower():
        return MappedError(
            "OUTPUT_LIMIT_EXCEEDED",
            "Output safety limit exceeded",
            raw or "Extraction stopped because output exceeded safety size or compression ratio limits.",
            raw,
        )
    if isinstance(exc, VerificationError) or "crc32 mismatch" in raw.lower() or "size mismatch" in raw.lower():
        if "crc32" in raw.lower():
            return MappedError(
                "CRC_MISMATCH",
                "CRC32 verification failed",
                "Extracted data failed CRC32 integrity verification. Temporary output was not committed.",
                raw,
            )
        return MappedError(
            "SIZE_MISMATCH",
            "Output size mismatch",
            "Extracted byte count did not match expected uncompressed size.",
            raw,
        )
    if isinstance(exc, OSError):
        if getattr(exc, "errno", None) == errno.ENOSPC:
            return MappedError(
                "DISK_FULL",
                "Insufficient disk space",
                "The destination drive ran out of free space. Free up space and retry.",
                raw,
            )
        if isinstance(exc, PermissionError):
            return MappedError(
                "DISK_PERMISSION_DENIED",
                "Destination permission denied",
                "Write permission was denied for the destination folder. Choose a writable folder.",
                raw,
            )
        return MappedError(
            "DISK_WRITE_ERROR",
            "Disk write failure",
            raw or "Failed to write output file to disk. Check destination permissions and available space.",
            raw,
        )

    return MappedError(
        "UNKNOWN_ERROR",
        "Operation failed",
        raw or "An unexpected error occurred.",
        raw,
    )
