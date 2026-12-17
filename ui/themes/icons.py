"""Theme-aware unicolor SVG icon loader with caching (zero per-row overhead)."""
from __future__ import annotations

import os
from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from persistence.paths import resolve_resource_path

_ICON_CACHE: dict[tuple[str, str, int], QIcon] = {}
_SVG_RAW_CACHE: dict[str, str] = {}


def _load_svg_source(name: str) -> str:
    raw = _SVG_RAW_CACHE.get(name)
    if raw is not None:
        return raw
    path = resolve_resource_path("icons", f"{name}.svg")
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                raw = fh.read()
        except OSError:
            raw = ""
    else:
        raw = ""
    _SVG_RAW_CACHE[name] = raw
    return raw


def get_themed_icon(name: str, color_hex: str, size: int = 16) -> QIcon:
    """Render a monochrome SVG icon tinted with color_hex at HiDPI resolution."""
    key = (name, color_hex.lower(), size)
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached

    raw = _load_svg_source(name)
    if not raw:
        return QIcon()

    tinted = raw.replace("currentColor", color_hex)
    renderer = QSvgRenderer(QByteArray(tinted.encode("utf-8")))
    if not renderer.isValid():
        return QIcon()

    icon = QIcon()
    for dpr in (1, 2):
        px = size * dpr
        pm = QPixmap(px, px)
        pm.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pm)
        renderer.render(painter)
        painter.end()
        pm.setDevicePixelRatio(float(dpr))
        icon.addPixmap(pm)

    _ICON_CACHE[key] = icon
    return icon


def icon_name_for_extension(ext: str, is_dir: bool) -> str:
    if is_dir:
        return "folder"
    e = (ext or "").upper()
    if e in ("JSON", "XML", "YAML", "YML", "TOML", "INI", "CFG", "PY", "JS", "TS", "HTML", "CSS", "FRAG", "VERT", "SH", "BAT"):
        return "file-code"
    if e in ("PNG", "JPG", "JPEG", "GIF", "WEBP", "SVG", "BMP", "ICO", "TGA", "TEX"):
        return "file-image"
    if e in ("TXT", "MD", "LOG", "CSV", "PDF", "DOC", "DOCX"):
        return "file-text"
    if e in ("ZIP", "7Z", "RAR", "TAR", "GZ", "ZST", "PAK"):
        return "file-archive"
    return "file"
