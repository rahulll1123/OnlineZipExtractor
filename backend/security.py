"""Security, URL validation, redaction, and destination conflict helpers."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

SENSITIVE_QUERY_KEYS = {
    "token", "access_token", "auth", "authorization", "sig", "signature",
    "se", "sp", "sv", "sr", "st", "spr", "skoid", "sktid", "skt", "ske",
    "sks", "skv", "key", "apikey", "api_key", "secret", "password", "pwd",
    "x-amz-signature", "x-amz-credential", "x-amz-security-token",
    "x-goog-signature", "x-goog-credential", "expires", "hdnea",
}

_URL_IN_TEXT_RE = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)


def redact_url(url: str, *, include_query_summary: bool = True) -> str:
    """Return a display/log-safe URL with credentials and query parameters redacted."""
    if not url or not isinstance(url, str):
        return ""
    try:
        parsed = urlparse(url.strip())
    except Exception:
        return "<invalid-url>"
    if not parsed.scheme or not parsed.netloc:
        return "<invalid-url>"

    # Strip userinfo (user:pass@)
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = f":{parsed.port}" if parsed.port else ""
    safe_netloc = f"{host}{port}"
    if parsed.username or parsed.password:
        safe_netloc = f"***@{safe_netloc}"

    safe_query = ""
    if parsed.query:
        if include_query_summary:
            pairs = parse_qsl(parsed.query, keep_blank_values=True)
            safe_query = f"redacted_params={len(pairs)}" if pairs else "redacted"
        else:
            safe_query = ""

    return urlunparse((parsed.scheme.lower(), safe_netloc, parsed.path or "/", "", safe_query, ""))


def redact_text(text: str) -> str:
    """Redact any embedded HTTP/HTTPS URLs (credentials & query params) in arbitrary text."""
    if not text:
        return ""
    return _URL_IN_TEXT_RE.sub(lambda m: redact_url(m.group(0)), text)


def validate_http_url(url: str) -> tuple[bool, str, str]:
    """Validate an archive URL. Returns (is_valid, normalized_url, error_message)."""
    if not isinstance(url, str):
        return False, "", "URL must be text."
    cleaned = url.strip()
    if not cleaned:
        return False, "", "Please enter a remote ZIP archive URL."
    if any(ord(ch) < 32 for ch in cleaned):
        return False, "", "URL contains invalid control characters."
    try:
        parsed = urlparse(cleaned)
    except Exception as exc:
        return False, "", f"Malformed URL: {exc}"
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return False, "", "Only http:// and https:// URLs are supported."
    if not parsed.hostname:
        return False, "", "URL is missing a host name."
    return True, cleaned, ""


def sanitize_filename_part(name: str) -> str:
    """Sanitize a display filename for Windows/POSIX local paths."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip()
    return cleaned or "archive"


def archive_head_folder_name(display_name: str) -> str:
    """Return clean head folder name by stripping .zip suffix and sanitizing."""
    base = os.path.basename((display_name or "").strip())
    if base.lower().endswith(".zip"):
        base = base[:-4]
    return sanitize_filename_part(base or "archive")


def extract_content_disposition_filename(header_value: str) -> str:
    """Extract filename from HTTP Content-Disposition header if present."""
    if not header_value:
        return ""
    # RFC 5987 filename*=UTF-8''...
    m_ext = re.search(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')?([^;\r\n]+)", header_value, re.IGNORECASE)
    if m_ext:
        from urllib.parse import unquote
        raw = unquote(m_ext.group(1).strip().strip('"').strip("'"))
        base = os.path.basename(raw.replace("\\", "/"))
        if base:
            return base
    m_plain = re.search(r'filename\s*=\s*"([^"]+)"|filename\s*=\s*([^;\r\n]+)', header_value, re.IGNORECASE)
    if m_plain:
        raw = (m_plain.group(1) or m_plain.group(2) or "").strip().strip('"').strip("'")
        base = os.path.basename(raw.replace("\\", "/"))
        if base:
            return base
    return ""


def url_display_name(url: str) -> str:
    """Extract a clean archive display name from a URL without exposing query secrets."""
    try:
        parsed = urlparse(url.strip())
        # Check response-content-disposition in signed URLs (S3/R2/GCS/Azure)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True):
            if k.lower() in ("response-content-disposition", "rscd", "filename"):
                cd_name = extract_content_disposition_filename(v) if "filename" in v.lower() else os.path.basename(v)
                if cd_name:
                    return cd_name
        base = os.path.basename((parsed.path or "").rstrip("/"))
        return base or parsed.hostname or "remote-archive.zip"
    except Exception:
        return "remote-archive.zip"


def url_host(url: str) -> str:
    try:
        return urlparse(url.strip()).hostname or ""
    except Exception:
        return ""


@dataclass(frozen=True)
class ConflictDecision:
    action: str  # "overwrite" | "skip" | "rename"
    apply_to_all: bool = False


def make_unique_path(path: str) -> str:
    """Return a non-existing path by appending ' (N)' before the file extension."""
    directory = os.path.dirname(path)
    base = os.path.basename(path)
    stem, ext = os.path.splitext(base)
    counter = 1
    while True:
        candidate = os.path.join(directory, f"{stem} ({counter}){ext}")
        if not os.path.exists(candidate) and not os.path.exists(candidate + ".part"):
            return candidate
        counter += 1


def resolve_safe_member_path(
    base_dir: str,
    member_filename: str,
    *,
    preserve_structure: bool = True,
) -> str:
    """Compute a safe destination path inside base_dir, rejecting traversal and escapes."""
    if not isinstance(member_filename, str) or not member_filename:
        raise ValueError("Empty or invalid ZIP member path")
    clean = member_filename.replace("\\", "/").strip()
    if "\0" in clean:
        raise ValueError(f"Null byte detected in ZIP member path: {member_filename}")
    if clean.startswith("/") or re.match(r"^[a-zA-Z]:", clean):
        raise ValueError(f"Unsafe absolute path in ZIP member: {member_filename}")
    parts = [part for part in clean.split("/") if part not in ("", ".")]
    if not parts or ".." in parts:
        raise ValueError(f"Directory traversal detected in ZIP member: {member_filename}")

    if not preserve_structure:
        parts = [parts[-1]]

    base_abs = os.path.realpath(os.path.abspath(base_dir))
    target_abs = os.path.abspath(os.path.join(base_abs, *parts))
    target_real = os.path.realpath(target_abs)
    try:
        if os.path.commonpath((base_abs, target_real)) != base_abs:
            raise ValueError(f"Path traversal escape detected: {member_filename}")
    except ValueError as exc:
        raise ValueError(f"Path traversal escape detected: {member_filename}") from exc
    return target_abs
