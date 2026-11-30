"""Structured settings model, schema metadata, and backend validation."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import os
from typing import Any


COMPRESSION_METHOD_NAMES = {
    0: "Stored",
    8: "Deflate",
    12: "BZIP2",
    14: "LZMA",
    93: "Zstandard",
}


@dataclass(frozen=True)
class SettingSpec:
    key: str
    label: str
    category: str
    value_type: str  # "bool" | "int" | "str" | "enum"
    unit: str
    default: Any
    min_val: Any = None
    max_val: Any = None
    choices: tuple[str, ...] = ()
    scope: str = "Global"  # "Global" | "Per-session"
    applies_to_existing: bool = False
    restart_required: bool = False
    advanced: bool = False
    description: str = ""


def default_output_directory() -> str:
    home = os.path.expanduser("~")
    return os.path.join(home, "Downloads", "ZipOpener")


SETTING_SPECS: dict[str, SettingSpec] = {
    "theme": SettingSpec(
        "theme", "Appearance theme", "General", "enum", "", "system",
        choices=("system", "light", "dark"), scope="Global", applies_to_existing=True,
        description="Follow OS theme or force Light/Dark palette across all windows.",
    ),
    "restore_workspace": SettingSpec(
        "restore_workspace", "Restore previous workspace", "General", "bool", "", True,
        scope="Global", applies_to_existing=False,
        description="Restore last active page and window layout on startup.",
    ),
    "notifications_enabled": SettingSpec(
        "notifications_enabled", "In-app notifications", "General", "bool", "", True,
        scope="Global", applies_to_existing=True,
        description="Show non-blocking toast banners for archive and extraction events.",
    ),
    "confirm_exit_active": SettingSpec(
        "confirm_exit_active", "Confirm exit when work is active", "General", "bool", "", True,
        scope="Global", applies_to_existing=True,
        description="Prompt before closing while extraction sessions are running.",
    ),
    "max_recent_urls": SettingSpec(
        "max_recent_urls", "Recent URL history limit", "General", "int", "items", 15,
        min_val=0, max_val=50, scope="Global", applies_to_existing=True,
        description="Maximum number of recent archive URLs kept in the dropdown.",
    ),
    "default_output_dir": SettingSpec(
        "default_output_dir", "Default output folder", "Output", "str", "path",
        default_output_directory(), scope="Per-session", applies_to_existing=False,
        description="Default destination directory for newly created extraction sessions.",
    ),
    "ask_destination_each_session": SettingSpec(
        "ask_destination_each_session", "Ask destination before starting", "Output", "bool", "", False,
        scope="Per-session", applies_to_existing=False,
        description="Always prompt to confirm or pick a destination folder before extraction.",
    ),
    "preserve_folder_structure": SettingSpec(
        "preserve_folder_structure", "Preserve archive folder structure", "Output", "bool", "", True,
        scope="Per-session", applies_to_existing=False,
        description="Recreate archive subdirectories under destination instead of flattening files.",
    ),
    "create_empty_folders": SettingSpec(
        "create_empty_folders", "Create selected empty folders", "Output", "bool", "", False,
        scope="Per-session", applies_to_existing=False,
        description="Create directory entries selected in the archive even when they contain no files.",
    ),
    "conflict_policy": SettingSpec(
        "conflict_policy", "Destination conflict policy", "Output", "enum", "", "ask",
        choices=("ask", "skip", "rename", "overwrite"), scope="Per-session", applies_to_existing=False,
        description="How the backend handles an existing file at the destination path.",
    ),
    "cleanup_temp_on_cancel": SettingSpec(
        "cleanup_temp_on_cancel", "Clean temporary .part files on cancel/failure", "Output", "bool", "", True,
        scope="Per-session", applies_to_existing=True,
        description="Remove unfinished .part temporary files when an entry is aborted or cancelled.",
    ),
    "open_output_on_complete": SettingSpec(
        "open_output_on_complete", "Open output folder on completion", "Output", "bool", "", False,
        scope="Per-session", applies_to_existing=True,
        description="Open destination folder automatically when a session finishes without errors.",
    ),
    "low_disk_space_warn_mb": SettingSpec(
        "low_disk_space_warn_mb", "Low disk-space warning threshold", "Output", "int", "MB", 500,
        min_val=0, max_val=102400, scope="Per-session", applies_to_existing=False,
        description="Warn before extraction if free destination space is below threshold (0 disables).",
    ),
    "parallel_enabled": SettingSpec(
        "parallel_enabled", "Parallel extraction", "Performance", "bool", "", True,
        scope="Per-session", applies_to_existing=False,
        description="Download and extract multiple byte ranges concurrently.",
    ),
    "max_workers": SettingSpec(
        "max_workers", "Maximum worker threads", "Performance", "int", "threads", 6,
        min_val=1, max_val=32, scope="Per-session", applies_to_existing=False,
        description="Concurrent worker threads used when parallel extraction is enabled.",
    ),
    "batch_enabled": SettingSpec(
        "batch_enabled", "Batch adjacent small entries", "Performance", "bool", "", True,
        scope="Per-session", applies_to_existing=False,
        description="Combine nearby small entries into fewer HTTP Range requests.",
    ),
    "max_batch_span_mb": SettingSpec(
        "max_batch_span_mb", "Maximum batch span", "Performance", "int", "MB", 32,
        min_val=1, max_val=128, scope="Per-session", applies_to_existing=False, advanced=True,
        description="Upper byte span for a single batched range request.",
    ),
    "chunk_size_kb": SettingSpec(
        "chunk_size_kb", "Network read chunk size", "Performance", "int", "KB", 2048,
        min_val=64, max_val=8192, scope="Per-session", applies_to_existing=False, advanced=True,
        description="Streaming buffer size for reading HTTP range responses.",
    ),
    "speed_limit_mb_s": SettingSpec(
        "speed_limit_mb_s", "Bandwidth speed limit (0 = unlimited)", "Performance", "int", "MB/s", 0,
        min_val=0, max_val=1000, scope="Per-session", applies_to_existing=False,
        description="Optional aggregate download rate cap in MB/s.",
    ),
    "max_retries": SettingSpec(
        "max_retries", "Retry attempts per range", "Performance", "int", "retries", 3,
        min_val=0, max_val=10, scope="Per-session", applies_to_existing=False, advanced=True,
        description="Automatic retry count for transient HTTP/network failures.",
    ),
    "connect_timeout_s": SettingSpec(
        "connect_timeout_s", "Connection timeout", "Performance", "int", "seconds", 15,
        min_val=3, max_val=120, scope="Per-session", applies_to_existing=False, advanced=True,
        description="Maximum wait time when establishing TCP/TLS connection.",
    ),
    "read_timeout_s": SettingSpec(
        "read_timeout_s", "Read timeout", "Performance", "int", "seconds", 60,
        min_val=5, max_val=300, scope="Per-session", applies_to_existing=False, advanced=True,
        description="Maximum idle wait time between incoming HTTP data chunks.",
    ),
    "batch_memory_limit_mb": SettingSpec(
        "batch_memory_limit_mb", "Spool memory limit (Zstandard)", "Performance", "int", "MB", 8,
        min_val=1, max_val=128, scope="Per-session", applies_to_existing=False, advanced=True,
        description="In-memory spool threshold before spilling Zstandard member data to temp file.",
    ),
    "max_member_output_gb": SettingSpec(
        "max_member_output_gb", "Max output size per file", "Safety", "int", "GB", 50,
        min_val=1, max_val=500, scope="Per-session", applies_to_existing=False,
        description="Hard upper bound on decompressed bytes written for any single archive entry.",
    ),
    "max_total_output_gb": SettingSpec(
        "max_total_output_gb", "Max total session output (0 = unlimited)", "Safety", "int", "GB", 0,
        min_val=0, max_val=2000, scope="Per-session", applies_to_existing=False,
        description="Hard cap on total bytes extracted within one session.",
    ),
    "max_compression_ratio": SettingSpec(
        "max_compression_ratio", "Max compression ratio (ZIP bomb guard)", "Safety", "int", "x", 150,
        min_val=10, max_val=1000, scope="Per-session", applies_to_existing=False,
        description="Abort extraction if decompressed-to-compressed ratio exceeds this multiplier.",
    ),
    "verify_crc": SettingSpec(
        "verify_crc", "Verify CRC32 before commit", "Safety", "bool", "", True,
        scope="Per-session", applies_to_existing=False,
        description="Require CRC32 integrity match before moving .part output to final path.",
    ),
    "max_concurrent_sessions": SettingSpec(
        "max_concurrent_sessions", "Max concurrent download sessions", "Safety", "int", "sessions", 2,
        min_val=1, max_val=5, scope="Global", applies_to_existing=True,
        description="Cap simultaneous active extraction sessions.",
    ),
}


@dataclass
class AppSettings:
    theme: str = "system"
    restore_workspace: bool = True
    notifications_enabled: bool = True
    confirm_exit_active: bool = True
    max_recent_urls: int = 15

    default_output_dir: str = field(default_factory=default_output_directory)
    ask_destination_each_session: bool = False
    preserve_folder_structure: bool = True
    create_empty_folders: bool = False
    conflict_policy: str = "ask"
    cleanup_temp_on_cancel: bool = True
    open_output_on_complete: bool = False
    low_disk_space_warn_mb: int = 500

    parallel_enabled: bool = True
    max_workers: int = 6
    batch_enabled: bool = True
    max_batch_span_mb: int = 32
    chunk_size_kb: int = 2048
    speed_limit_mb_s: int = 0
    max_retries: int = 3
    connect_timeout_s: int = 15
    read_timeout_s: int = 60
    batch_memory_limit_mb: int = 8

    max_member_output_gb: int = 50
    max_total_output_gb: int = 0
    max_compression_ratio: int = 150
    verify_crc: bool = True
    max_concurrent_sessions: int = 2

    # UI layout & recent URLs
    window_geometry_b64: str = ""
    sidebar_width: int = 210
    explorer_splitter_sizes: list[int] = field(default_factory=lambda: [270, 680, 260])
    recent_urls: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "AppSettings":
        defaults = cls()
        data = asdict(defaults)
        if isinstance(raw, dict):
            for k in data:
                if k in raw:
                    data[k] = raw[k]
        obj = cls(**data)
        errors = validate_settings(obj)
        if errors:
            # Clamp invalid loaded fields back to safe defaults.
            for key in errors:
                if key in SETTING_SPECS:
                    setattr(obj, key, SETTING_SPECS[key].default)
        return obj


def validate_settings(settings: AppSettings) -> dict[str, str]:
    """Validate all configurable settings; return mapping of field_key -> error message."""
    errors: dict[str, str] = {}
    for key, spec in SETTING_SPECS.items():
        val = getattr(settings, key, None)
        if spec.value_type == "bool":
            if not isinstance(val, bool):
                errors[key] = f"{spec.label} must be true or false."
        elif spec.value_type == "int":
            if not isinstance(val, int) or isinstance(val, bool):
                errors[key] = f"{spec.label} must be an integer."
            elif spec.min_val is not None and val < spec.min_val:
                errors[key] = f"{spec.label} must be at least {spec.min_val} {spec.unit}.".strip()
            elif spec.max_val is not None and val > spec.max_val:
                errors[key] = f"{spec.label} must be at most {spec.max_val} {spec.unit}.".strip()
        elif spec.value_type == "enum":
            if val not in spec.choices:
                errors[key] = f"{spec.label} must be one of: {', '.join(spec.choices)}."
        elif spec.value_type == "str":
            if not isinstance(val, str) or not val.strip():
                errors[key] = f"{spec.label} cannot be empty."
    return errors
