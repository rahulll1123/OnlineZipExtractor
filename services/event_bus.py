"""Bounded, coalescing thread-safe event bus for high-frequency worker updates."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import threading
import time
from typing import Callable

from models.events import StructuredEvent


@dataclass(frozen=True)
class EventBusMetrics:
    total_published: int
    coalesced_progress_count: int
    dropped_progress_count: int
    current_terminal_depth: int
    current_progress_depth: int
    max_queue_depth: int
    last_flush_duration_ms: float


class EventCoalescingBus:
    """Thread-safe bounded queue coalescing replaceable progress by (session_id, entry_id)."""

    def __init__(self, max_progress_slots: int = 5000, max_terminal_events: int = 20000) -> None:
        self._lock = threading.Lock()
        self._max_progress_slots = max_progress_slots
        self._max_terminal_events = max_terminal_events
        self._progress_latest: dict[tuple[str, str], StructuredEvent] = {}
        self._terminal_queue: deque[StructuredEvent] = deque()
        self._total_published = 0
        self._coalesced_count = 0
        self._dropped_progress_count = 0
        self._max_depth = 0
        self._last_flush_ms = 0.0
        self._wake_callbacks: list[Callable[[], None]] = []

    def add_wake_listener(self, cb: Callable[[], None]) -> None:
        with self._lock:
            if cb not in self._wake_callbacks:
                self._wake_callbacks.append(cb)

    def publish(self, event: StructuredEvent) -> None:
        callbacks: list[Callable[[], None]] = []
        with self._lock:
            self._total_published += 1
            if event.is_replaceable_progress:
                key = (event.session_id, event.entry_id or event.path)
                if key in self._progress_latest:
                    self._coalesced_count += 1
                    self._progress_latest[key] = event
                elif len(self._progress_latest) < self._max_progress_slots:
                    self._progress_latest[key] = event
                else:
                    self._dropped_progress_count += 1
            else:
                if event.event in ("file_completed", "file_failed", "file_skipped"):
                    # Discard any older pending progress update for this finished entry
                    self._progress_latest.pop((event.session_id, event.entry_id or event.path), None)
                if len(self._terminal_queue) >= self._max_terminal_events:
                    # Keep newest/important state transitions bounded
                    self._terminal_queue.popleft()
                self._terminal_queue.append(event)
            depth = len(self._terminal_queue) + len(self._progress_latest)
            if depth > self._max_depth:
                self._max_depth = depth
            if not event.is_replaceable_progress:
                callbacks = list(self._wake_callbacks)
        for cb in callbacks:
            try:
                cb()
            except Exception:
                pass

    def publish_dict(self, data: dict) -> None:
        self.publish(StructuredEvent.from_dict(data))

    def drain_batch(self, max_terminal: int = 500, max_progress: int = 500) -> list[StructuredEvent]:
        """Drain bounded batch: progress updates first, then terminal state transitions so terminal states win."""
        t0 = time.perf_counter()
        batch: list[StructuredEvent] = []
        with self._lock:
            if self._progress_latest:
                take = min(max_progress, len(self._progress_latest))
                keys = list(self._progress_latest.keys())[:take]
                for k in keys:
                    batch.append(self._progress_latest.pop(k))
            for _ in range(min(max_terminal, len(self._terminal_queue))):
                batch.append(self._terminal_queue.popleft())
        self._last_flush_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return batch

    def pending_count(self) -> int:
        with self._lock:
            return len(self._terminal_queue) + len(self._progress_latest)

    def metrics(self) -> EventBusMetrics:
        with self._lock:
            return EventBusMetrics(
                total_published=self._total_published,
                coalesced_progress_count=self._coalesced_count,
                dropped_progress_count=self._dropped_progress_count,
                current_terminal_depth=len(self._terminal_queue),
                current_progress_depth=len(self._progress_latest),
                max_queue_depth=self._max_depth,
                last_flush_duration_ms=self._last_flush_ms,
            )
