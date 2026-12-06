# -*- coding: utf-8 -*-
"""Per-channel request queue with a hard concurrency cap of 1.

Guarantee implemented here: **a given data channel never has more than
``max_concurrency_per_source`` requests in flight inside this process**.
Combined with the single data-service container (the only outbound
process), that becomes a system-wide guarantee.

The queue is intentionally simple: a semaphore per channel plus counters for
diagnostics. Callers block until a slot frees, subject to ``timeout``.
"""

from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Dict, Iterator, Optional

logger = logging.getLogger(__name__)

DEFAULT_MAX_CONCURRENCY_PER_SOURCE = 1
DEFAULT_QUEUE_TIMEOUT_SECONDS = 120.0


class QueueTimeout(Exception):
    """Raised when no slot for a channel frees up in time."""


@dataclass
class _ChannelState:
    semaphore: threading.BoundedSemaphore
    in_flight: int = 0
    waiting: int = 0
    total_acquired: int = 0
    last_acquired_at: float = 0.0
    lock: threading.Lock = field(default_factory=threading.Lock)


def _resolve_max_concurrency() -> int:
    import os

    raw = os.getenv("DATA_SERVICE_MAX_CONCURRENCY_PER_SOURCE")
    if raw is None or str(raw).strip() == "":
        return DEFAULT_MAX_CONCURRENCY_PER_SOURCE
    try:
        return max(1, int(str(raw).strip()))
    except (TypeError, ValueError):
        logger.warning("invalid DATA_SERVICE_MAX_CONCURRENCY_PER_SOURCE=%r, using 1", raw)
        return DEFAULT_MAX_CONCURRENCY_PER_SOURCE


class ChannelQueue:
    """Per-channel concurrency gate shared by every caller."""

    _instance: Optional["ChannelQueue"] = None
    _instance_lock = threading.Lock()

    def __init__(
        self,
        *,
        max_concurrency_per_source: Optional[int] = None,
        timeout_seconds: float = DEFAULT_QUEUE_TIMEOUT_SECONDS,
    ) -> None:
        self._max_concurrency = (
            _resolve_max_concurrency()
            if max_concurrency_per_source is None
            else max(1, int(max_concurrency_per_source))
        )
        self._timeout_seconds = max(0.1, float(timeout_seconds))
        self._channels: Dict[str, _ChannelState] = {}
        self._channels_lock = threading.Lock()

    @classmethod
    def get_instance(cls) -> "ChannelQueue":
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        with cls._instance_lock:
            cls._instance = None

    @property
    def max_concurrency(self) -> int:
        return self._max_concurrency

    def _state_for(self, channel: str) -> _ChannelState:
        with self._channels_lock:
            state = self._channels.get(channel)
            if state is None:
                state = _ChannelState(semaphore=threading.BoundedSemaphore(self._max_concurrency))
                self._channels[channel] = state
            return state

    @contextmanager
    def slot(self, channel: str, *, timeout: Optional[float] = None) -> Iterator[None]:
        """Acquire one slot for ``channel`` and release it on exit."""
        normalized = str(channel or "").strip().lower()
        if not normalized:
            raise ValueError("channel is required")

        state = self._state_for(normalized)
        effective_timeout = self._timeout_seconds if timeout is None else max(0.1, float(timeout))

        with state.lock:
            state.waiting += 1
        acquired = False
        try:
            acquired = state.semaphore.acquire(timeout=effective_timeout)
            if not acquired:
                raise QueueTimeout(
                    f"channel {normalized!r} busy for more than {effective_timeout:.1f}s "
                    f"(max concurrency {self._max_concurrency})"
                )
            with state.lock:
                state.in_flight += 1
                state.total_acquired += 1
                state.last_acquired_at = time.time()
            yield
        finally:
            with state.lock:
                state.waiting = max(0, state.waiting - 1)
            if acquired:
                with state.lock:
                    state.in_flight = max(0, state.in_flight - 1)
                state.semaphore.release()

    def stats(self) -> Dict[str, Dict[str, int]]:
        with self._channels_lock:
            channels = list(self._channels.items())
        snapshot: Dict[str, Dict[str, int]] = {}
        for name, state in channels:
            with state.lock:
                snapshot[name] = {
                    "in_flight": state.in_flight,
                    "waiting": state.waiting,
                    "total_acquired": state.total_acquired,
                }
        return snapshot


__all__ = [
    "ChannelQueue",
    "QueueTimeout",
    "DEFAULT_MAX_CONCURRENCY_PER_SOURCE",
]
