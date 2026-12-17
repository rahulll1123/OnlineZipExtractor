"""Shared pytest fixtures: deterministic local HTTP Range ZIP server & synthetic archives."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import os
import re
import struct
import threading
import zipfile
from typing import Optional

import pytest
from PySide6.QtWidgets import QApplication


@pytest.fixture(scope="session")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


def build_zip_bytes(
    files: list[tuple[str, bytes, int]],
    *,
    force_zip64: bool = False,
    corrupt_crc_for: Optional[str] = None,
    encrypt_flag_for: Optional[str] = None,
) -> bytes:
    """Build deterministic ZIP bytes (supports ZIP64, directories, CRC corruption, and flag patching)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", allowZip64=True) as zf:
        for name, data, method in files:
            zi = zipfile.ZipInfo(name)
            zi.compress_type = method
            if force_zip64 and not name.endswith("/"):
                # Force zip64 extra field by temporarily flagging or writing normally with allowZip64
                pass
            zf.writestr(zi, data)

    raw = bytearray(buf.getvalue())

    if corrupt_crc_for or encrypt_flag_for or force_zip64:
        # Patch Central Directory headers directly if requested for testing edge cases
        pos = raw.find(b"PK\x01\x02")
        while pos != -1 and pos + 46 <= len(raw):
            fn_len, ex_len, cm_len = struct.unpack_from("<HHH", raw, pos + 28)
            name_bytes = bytes(raw[pos + 46: pos + 46 + fn_len])
            fname = name_bytes.decode("utf-8", errors="replace")
            if corrupt_crc_for and fname == corrupt_crc_for:
                old_crc = struct.unpack_from("<I", raw, pos + 16)[0]
                struct.pack_into("<I", raw, pos + 16, old_crc ^ 0xFFFFFFFF)
            if encrypt_flag_for and fname == encrypt_flag_for:
                flags = struct.unpack_from("<H", raw, pos + 8)[0]
                struct.pack_into("<H", raw, pos + 8, flags | 0x0001)
            pos = raw.find(b"PK\x01\x02", pos + 46 + fn_len + ex_len + cm_len)

    return bytes(raw)


def build_zip64_synthetic_bytes() -> bytes:
    """Create a valid ZIP with an explicit Zip64 EOCD + Zip64 Locator."""
    base = build_zip_bytes([
        ("docs/readme.txt", b"Hello ZIP64 world!\n" * 10, zipfile.ZIP_DEFLATED),
        ("bin/data.bin", b"\x01\x02\x03\x04" * 64, zipfile.ZIP_STORED),
    ])
    eocd_pos = base.rfind(b"PK\x05\x06")
    assert eocd_pos > 0
    _sig, disk_no, cd_disk, ent_disk, ent_total, cd_size, cd_offset, cmt_len = struct.unpack_from(
        "<4sHHHHIIH", base, eocd_pos
    )
    prefix = base[:eocd_pos]
    z64_eocd_offset = len(prefix)
    z64_eocd = struct.pack(
        "<4sQHHIIQQQQ",
        b"PK\x06\x06",
        44,
        45,
        45,
        disk_no,
        cd_disk,
        ent_disk,
        ent_total,
        cd_size,
        cd_offset,
    )
    z64_locator = struct.pack("<4sIQI", b"PK\x06\x07", 0, z64_eocd_offset, 1)
    # Standard EOCD with sentinel values
    eocd = struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0)
    return prefix + z64_eocd + z64_locator + eocd


class LocalRangeServer:
    """Configurable local HTTP server for testing Range, errors, and redirects."""

    def __init__(self) -> None:
        self.routes: dict[str, dict] = {}
        self._route_locks: dict[str, threading.Lock] = {}
        self._route_active: dict[str, int] = {}
        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                return

            def do_HEAD(self):
                path = self.path.split("?", 1)[0]
                cfg = server_ref.routes.get(path)
                if not cfg:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = cfg.get("status", 200)
                if status >= 400:
                    self.send_response(status)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = cfg["data"]
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                if cfg.get("range_supported", True):
                    self.send_header("Accept-Ranges", "bytes")
                if cfg.get("etag"):
                    self.send_header("ETag", cfg["etag"])
                if cfg.get("last_modified"):
                    self.send_header("Last-Modified", cfg["last_modified"])
                self.end_headers()

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                cfg = server_ref.routes.get(path)
                if not cfg:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = cfg.get("status", 200)
                if status >= 400:
                    body = f"Error {status}".encode("utf-8")
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                data: bytes = cfg["data"]
                max_conc = int(cfg.get("max_concurrent", 0) or 0)
                entered = False
                if max_conc > 0:
                    lock = server_ref._route_locks.setdefault(path, threading.Lock())
                    with lock:
                        cur = server_ref._route_active.get(path, 0)
                        if cur >= max_conc:
                            self.send_response(429)
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        server_ref._route_active[path] = cur + 1
                        entered = True
                try:
                    range_hdr = self.headers.get("Range")
                    if range_hdr and cfg.get("range_supported", True):
                        import time as _time
                        if max_conc > 0:
                            _time.sleep(0.05)
                        m = re.fullmatch(r"bytes=(\d*)-(\d*)", range_hdr.strip())
                        if not m:
                            self.send_response(416)
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        s_raw, e_raw = m.group(1), m.group(2)
                        total = len(data)
                        if not s_raw and e_raw:
                            suffix = int(e_raw)
                            start = max(0, total - suffix)
                            end = total - 1
                        else:
                            start = int(s_raw)
                            end = int(e_raw) if e_raw else total - 1
                            end = min(end, total - 1)
                        if start > end or start >= total:
                            self.send_response(416)
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        chunk = data[start: end + 1]
                        self.send_response(206)
                        self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                        self.send_header("Content-Length", str(len(chunk)))
                        if cfg.get("etag"):
                            self.send_header("ETag", cfg["etag"])
                        if cfg.get("last_modified"):
                            self.send_header("Last-Modified", cfg["last_modified"])
                        if cfg.get("content_disposition"):
                            self.send_header("Content-Disposition", cfg["content_disposition"])
                        self.end_headers()
                        self.wfile.write(chunk)
                        return

                    # Range unsupported or not requested -> 200 OK
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                finally:
                    if entered:
                        lock = server_ref._route_locks[path]
                        with lock:
                            server_ref._route_active[path] = max(0, server_ref._route_active.get(path, 1) - 1)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def add_route(self, path: str, data: bytes = b"", **opts) -> str:
        self.routes[path] = {"data": data, **opts}
        return self.url(path)

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


@pytest.fixture
def range_server():
    srv = LocalRangeServer()
    yield srv
    srv.close()
