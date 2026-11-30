"""Portable-aware writable data directory and resource path resolution."""
from __future__ import annotations

from dataclasses import dataclass
import os
import sys
import tempfile


@dataclass(frozen=True)
class AppDataPaths:
    app_dir: str
    data_dir: str
    state_dir: str
    logs_dir: str
    settings_file: str
    history_file: str
    is_portable: bool
    location_description: str
    fallback_reason: str = ""


def is_packaged() -> bool:
    return bool(getattr(sys, "frozen", False)) or ("__compiled__" in globals())


def get_app_dir() -> str:
    if is_packaged():
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def get_user_profile_data_dir() -> str:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "ZipOpener")
    if sys.platform == "darwin":
        return os.path.join(os.path.expanduser("~/Library/Application Support"), "ZipOpener")
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "ZipOpener")


def _test_dir_writable(path: str) -> tuple[bool, str]:
    try:
        os.makedirs(path, exist_ok=True)
        fd, probe = tempfile.mkstemp(prefix=".write-test-", dir=path)
        os.close(fd)
        os.remove(probe)
        return True, ""
    except OSError as exc:
        return False, str(exc)


def resolve_data_paths(override_data_dir: str = "") -> AppDataPaths:
    """Prefer <app_dir>/data when writable; fall back safely to per-user AppData."""
    app_dir = get_app_dir()
    if override_data_dir:
        data_dir = os.path.abspath(override_data_dir)
        os.makedirs(data_dir, exist_ok=True)
        return AppDataPaths(
            app_dir=app_dir,
            data_dir=data_dir,
            state_dir=os.path.join(data_dir, "session_state"),
            logs_dir=os.path.join(data_dir, "logs"),
            settings_file=os.path.join(data_dir, "settings.json"),
            history_file=os.path.join(data_dir, "history.json"),
            is_portable=True,
            location_description=f"Custom data folder ({data_dir})",
        )

    portable_data = os.path.join(app_dir, "data")
    ok, reason = _test_dir_writable(portable_data)
    if ok:
        return AppDataPaths(
            app_dir=app_dir,
            data_dir=portable_data,
            state_dir=os.path.join(portable_data, "session_state"),
            logs_dir=os.path.join(portable_data, "logs"),
            settings_file=os.path.join(portable_data, "settings.json"),
            history_file=os.path.join(portable_data, "history.json"),
            is_portable=True,
            location_description=f"Portable folder ({portable_data})",
        )

    user_data = get_user_profile_data_dir()
    os.makedirs(user_data, exist_ok=True)
    return AppDataPaths(
        app_dir=app_dir,
        data_dir=user_data,
        state_dir=os.path.join(user_data, "session_state"),
        logs_dir=os.path.join(user_data, "logs"),
        settings_file=os.path.join(user_data, "settings.json"),
        history_file=os.path.join(user_data, "history.json"),
        is_portable=False,
        location_description=f"User profile fallback ({user_data})",
        fallback_reason=reason,
    )


def resolve_resource_path(*parts: str) -> str:
    """Locate bundled assets/resources in dev or packaged standalone layout."""
    app_dir = get_app_dir()
    candidates = [
        os.path.join(app_dir, "assets", *parts),
        os.path.join(app_dir, "resources", *parts),
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "resources", *parts),
    ]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.insert(0, os.path.join(meipass, "assets", *parts))
        candidates.insert(1, os.path.join(meipass, "resources", *parts))
    for cand in candidates:
        if os.path.exists(cand):
            return cand
    return candidates[0]
