"""Centralized logging for ZipOpener with secret redaction and UI ring buffer."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
from logging.handlers import RotatingFileHandler
import os
import threading
from typing import Callable, Optional

from backend.security import redact_text


@dataclass(frozen=True)
class LogRecordEntry:
    timestamp: str
    level: str
    logger_name: str
    message: str
    error_code: str = ""


class RedactingFilter(logging.Filter):
    """Sanitize URLs and secrets from log messages before emission."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            redacted = redact_text(msg)
            if redacted != msg:
                record.msg = redacted
                record.args = ()
        except Exception:
            pass
        return True


class InMemoryLogBufferHandler(logging.Handler):
    """Thread-safe bounded ring buffer of structured log entries for Diagnostics UI."""

    def __init__(self, maxlen: int = 2000) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._records: deque[LogRecordEntry] = deque(maxlen=maxlen)
        self._listeners: list[Callable[[LogRecordEntry], None]] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            ts = datetime.fromtimestamp(record.created, tz=timezone.utc).astimezone().isoformat(timespec="seconds")
            msg = redact_text(record.getMessage())
            code = getattr(record, "error_code", "") or ""
            entry = LogRecordEntry(
                timestamp=ts,
                level=record.levelname,
                logger_name=record.name,
                message=msg,
                error_code=str(code),
            )
            with self._lock:
                self._records.append(entry)
                listeners = list(self._listeners)
            for listener in listeners:
                try:
                    listener(entry)
                except Exception:
                    pass
        except Exception:
            pass

    def get_records(self) -> list[LogRecordEntry]:
        with self._lock:
            return list(self._records)

    def clear(self) -> None:
        with self._lock:
            self._records.clear()

    def add_listener(self, callback: Callable[[LogRecordEntry], None]) -> None:
        with self._lock:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[LogRecordEntry], None]) -> None:
        with self._lock:
            if callback in self._listeners:
                self._listeners.remove(callback)


_LOGGER_NAME = "ZipOpener"
_INIT_LOCK = threading.Lock()
_BUFFER_HANDLER: Optional[InMemoryLogBufferHandler] = None
_FILE_HANDLER: Optional[RotatingFileHandler] = None


def configure_logging(log_dir: Optional[str] = None, level: int = logging.INFO) -> logging.Logger:
    """Initialize application logger with rotating file handler (if writable) and ring buffer."""
    global _BUFFER_HANDLER, _FILE_HANDLER
    with _INIT_LOCK:
        logger = logging.getLogger(_LOGGER_NAME)
        logger.setLevel(level)
        logger.propagate = False

        if _BUFFER_HANDLER is None:
            _BUFFER_HANDLER = InMemoryLogBufferHandler(maxlen=3000)
            _BUFFER_HANDLER.addFilter(RedactingFilter())
            logger.addHandler(_BUFFER_HANDLER)

        if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, RotatingFileHandler) for h in logger.handlers):
            stream_h = logging.StreamHandler()
            stream_h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
            stream_h.addFilter(RedactingFilter())
            logger.addHandler(stream_h)

        if log_dir and _FILE_HANDLER is None:
            try:
                os.makedirs(log_dir, exist_ok=True)
                log_path = os.path.join(log_dir, "zipopener.log")
                fh = RotatingFileHandler(log_path, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
                fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
                fh.addFilter(RedactingFilter())
                logger.addHandler(fh)
                _FILE_HANDLER = fh
            except OSError:
                pass
        return logger


def get_logger() -> logging.Logger:
    return configure_logging()


def get_log_buffer() -> InMemoryLogBufferHandler:
    configure_logging()
    assert _BUFFER_HANDLER is not None
    return _BUFFER_HANDLER
