"""Structured settings model, schema metadata, presets, and backend validation."""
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
    presets: tuple[tuple[str, int], ...] = ()
    unit_multipliers: tuple[tuple[str, int], ...] = ()  # e.g. (("KB", 1), ("MB", 1024)) relative to stored base unit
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
    "icon_style": SettingSpec(
        "icon_style", "Explorer & UI icon style", "General", "enum", "", "theme_svg",
        choices=("theme_svg", "system_native"), scope="Global", applies_to_existing=True,
        description="Use unicolor theme-matched SVG icons or revert to default Windows/OS file & folder icons.",
    ),
    "show_folder_tree": SettingSpec(
        "show_folder_tree", "Show folder tree in Archive Explorer", "General", "bool", "", True,
        scope="Global", applies_to_existing=True,
        description="Display the folder hierarchy tree panel alongside the file listing.",
    ),
    "font_size_pt": SettingSpec(
        "font_size_pt", "Interface font size", "General", "int", "pt", 10,
        min_val=8, max_val=18,
        presets=(("9 pt (Compact)", 9), ("10 pt (Recommended)", 10), ("11 pt (Comfortable)", 11), ("12 pt (Large)", 12), ("14 pt (Extra Large)", 14)),
        scope="Global", applies_to_existing=True,
        description="Base application font size in points.",
    ),
    "ui_scale_pct": SettingSpec(
        "ui_scale_pct", "GUI scaling", "General", "int", "%", 100,
        min_val=80, max_val=200,
        presets=(("100% (System / Native — Recommended)", 100), ("110%", 110), ("125%", 125), ("150%", 150), ("175%", 175)),
        scope="Global", applies_to_existing=False, restart_required=True,
        description="Scale factor applied on startup (100% uses OS display scaling).",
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
        min_val=0, max_val=50,
        presets=(("0 (Disabled)", 0), ("10 items", 10), ("15 items (Recommended)", 15), ("25 items", 25), ("50 items", 50)),
        scope="Global", applies_to_existing=True,
        description="Maximum number of recent archive URLs kept in the dropdown.",
    ),
    "default_output_dir": SettingSpec(
        "default_output_dir", "Default output folder", "Output", "str", "path",
        default_output_directory(), scope="Per-session", applies_to_existing=False,
        description="Default destination directory for newly created extraction sessions.",
    ),
    "use_archive_name_subfolder": SettingSpec(
        "use_archive_name_subfolder", "Use archive name as head folder", "Output", "bool", "", True,
        scope="Per-session", applies_to_existing=False,
        description="Extract into <destination>/<archive_name>/ so each archive stays organized and resumable even if signed URLs change.",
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
        min_val=0, max_val=102400,
        presets=(("0 MB (Off)", 0), ("250 MB", 250), ("500 MB (Recommended)", 500), ("1 GB", 1024), ("5 GB", 5120)),
        unit_multipliers=(("MB", 1), ("GB", 1024)),
        scope="Per-session", applies_to_existing=False,
        description="Warn before extraction if free destination space is below threshold (0 disables).",
    ),
    "parallel_enabled": SettingSpec(
        "parallel_enabled", "Parallel extraction", "Performance", "bool", "", True,
        scope="Per-session", applies_to_existing=False,
        description="Download and extract multiple byte ranges concurrently.",
    ),
    "max_workers": SettingSpec(
        "max_workers", "Maximum worker threads", "Performance", "int", "threads", 6,
        min_val=1, max_val=32,
        presets=(("1 thread (Sequential)", 1), ("4 threads (Gentle)", 4), ("6 threads (Popular / Recommended)", 6), ("8 threads (Fast)", 8), ("12 threads (High-Speed)", 12), ("16 threads (Max Parallel)", 16)),
        scope="Per-session", applies_to_existing=False,
        description="Concurrent worker threads used when parallel extraction is enabled.",
    ),
    "batch_enabled": SettingSpec(
        "batch_enabled", "Batch adjacent small entries", "Performance", "bool", "", True,
        scope="Per-session", applies_to_existing=False,
        description="Pre-plan and combine nearby small entries into fewer HTTP Range requests.",
    ),
    "max_batch_span_mb": SettingSpec(
        "max_batch_span_mb", "Maximum batch span", "Performance", "int", "MB", 32,
        min_val=1, max_val=128,
        presets=(("8 MB (Low Memory)", 8), ("16 MB", 16), ("32 MB (Recommended)", 32), ("64 MB (Large Batches)", 64), ("128 MB", 128)),
        scope="Per-session", applies_to_existing=False, advanced=True,
        description="Upper byte span for a single batched range request.",
    ),
    "chunk_size_kb": SettingSpec(
        "chunk_size_kb", "Network read chunk size", "Performance", "int", "KB", 2048,
        min_val=64, max_val=8192,
        presets=(("256 KB", 256), ("512 KB", 512), ("1 MB", 1024), ("2 MB (Recommended)", 2048), ("4 MB (High Throughput)", 4096)),
        unit_multipliers=(("KB", 1), ("MB", 1024)),
        scope="Per-session", applies_to_existing=False, advanced=True,
        description="Streaming buffer size for reading HTTP range responses.",
    ),
    "speed_limit_mb_s": SettingSpec(
        "speed_limit_mb_s", "Bandwidth speed limit", "Performance", "int", "MB/s", 0,
        min_val=0, max_val=1000,
        presets=(("Unlimited (0 MB/s)", 0), ("5 MB/s", 5), ("10 MB/s", 10), ("25 MB/s", 25), ("50 MB/s", 50), ("100 MB/s", 100)),
        scope="Per-session", applies_to_existing=False,
        description="Optional aggregate download rate cap in MB/s (0 = unlimited).",
    ),
    "max_retries": SettingSpec(
        "max_retries", "Retry attempts per range", "Performance", "int", "retries", 3,
        min_val=0, max_val=10,
        presets=(("0 (No retry)", 0), ("1 retry", 1), ("3 retries (Recommended)", 3), ("5 retries (Flaky network)", 5), ("10 retries", 10)),
        scope="Per-session", applies_to_existing=False, advanced=True,
        description="Automatic retry count for transient HTTP/network failures.",
    ),
    "connect_timeout_s": SettingSpec(
        "connect_timeout_s", "Connection timeout", "Performance", "int", "s", 15,
        min_val=3, max_val=120,
        presets=(("5 s (Fast fail)", 5), ("15 s (Recommended)", 15), ("30 s (Slow host)", 30), ("60 s", 60)),
        scope="Per-session", applies_to_existing=False, advanced=True,
        description="Maximum wait time when establishing TCP/TLS connection.",
    ),
    "read_timeout_s": SettingSpec(
        "read_timeout_s", "Read timeout", "Performance", "int", "s", 60,
        min_val=5, max_val=300,
        presets=(("15 s", 15), ("30 s", 30), ("60 s (Recommended)", 60), ("120 s (Slow CDN)", 120), ("300 s", 300)),
        unit_multipliers=(("s", 1), ("min", 60)),
        scope="Per-session", applies_to_existing=False, advanced=True,
        description="Maximum idle wait time between incoming HTTP data chunks.",
    ),
    "batch_memory_limit_mb": SettingSpec(
        "batch_memory_limit_mb", "Spool memory limit (Zstandard)", "Performance", "int", "MB", 8,
        min_val=1, max_val=128,
        presets=(("4 MB", 4), ("8 MB (Recommended)", 8), ("16 MB", 16), ("32 MB", 32), ("64 MB", 64)),
        scope="Per-session", applies_to_existing=False, advanced=True,
        description="In-memory spool threshold before spilling Zstandard member data to temp file.",
    ),
    "max_member_output_gb": SettingSpec(
        "max_member_output_gb", "Max output size per file", "Safety", "int", "GB", 50,
        min_val=1, max_val=500,
        presets=(("1 GB", 1), ("5 GB", 5), ("10 GB", 10), ("50 GB (Recommended)", 50), ("100 GB", 100), ("250 GB", 250)),
        scope="Per-session", applies_to_existing=False,
        description="Hard upper bound on extracted bytes per entry. Known directory sizes are verified directly against this cap.",
    ),
    "max_total_output_gb": SettingSpec(
        "max_total_output_gb", "Max total session output (0 = unlimited)", "Safety", "int", "GB", 0,
        min_val=0, max_val=2000,
        presets=(("Unlimited (0 GB)", 0), ("10 GB", 10), ("50 GB", 50), ("100 GB", 100), ("500 GB", 500)),
        scope="Per-session", applies_to_existing=False,
        description="Hard cap on total bytes extracted within one session (0 = unlimited).",
    ),
    "max_compression_ratio": SettingSpec(
        "max_compression_ratio", "Unknown-size compression ratio guard (0 = off)", "Safety", "int", "x", 150,
        min_val=0, max_val=1000,
        presets=(("0x (Disabled)", 0), ("50x (Strict)", 50), ("150x (Recommended)", 150), ("300x (Relaxed)", 300), ("500x", 500)),
        scope="Per-session", applies_to_existing=False,
        description="Enforced only when uncompressed size is unknown (0 in directory). Known directory sizes are checked against Max output size per file.",
    ),
    "verify_crc": SettingSpec(
        "verify_crc", "Verify CRC32 before commit", "Safety", "bool", "", True,
        scope="Per-session", applies_to_existing=False,
        description="Require CRC32 integrity match before moving .part output to final path.",
    ),
    "max_concurrent_sessions": SettingSpec(
        "max_concurrent_sessions", "Max concurrent download sessions", "Safety", "int", "sessions", 2,
        min_val=1, max_val=5,
        presets=(("1 session", 1), ("2 sessions (Recommended)", 2), ("3 sessions", 3), ("5 sessions", 5)),
        scope="Global", applies_to_existing=True,
        description="Cap simultaneous active extraction sessions.",
    ),
}


@dataclass
class AppSettings:
    theme: str = "system"
    icon_style: str = "theme_svg"
    show_folder_tree: bool = True
    font_size_pt: int = 10
    ui_scale_pct: int = 100
    restore_workspace: bool = True
    notifications_enabled: bool = True
    confirm_exit_active: bool = True
    max_recent_urls: int = 15

    default_output_dir: str = field(default_factory=default_output_directory)
    use_archive_name_subfolder: bool = True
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
    explorer_visible_columns: list[str] = field(
        default_factory=lambda: ["Uncompressed", "Compressed", "Ratio", "Type", "Relative Path", "Status"]
    )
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
