# -*- coding: utf-8 -*-
"""Request coalescing: identical keys share one in-flight fetch.

The pattern mirrors :mod:`src.services.market_hotspot_service`, which is the
only proven single-flight implementation in this repo, with two fixes:

- the inflight key is the :class:`DataKey` itself, never ``id(manager)``, so
  two consumers asking for the same data merge even through different
  manager instances;
- ``days=30`` and ``days=60`` produce different keys and therefore never
  merge.

Semantics differ from the existing per-fetcher ``RLock`` in
``data_provider/base.py``: that lock *serializes* two calls so the second
issues a duplicate request after the first finishes. Here the second caller
receives the first caller's result.
"""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import Future, TimeoutError as FutureTimeoutError
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterator, Optional

from src.data_service.contracts import DataKey

logger = logging.getLogger(__name__)

DEFAULT_WAIT_TIMEOUT_SECONDS = 60.0


class CoalesceTimeout(Exception):
    """Raised when waiting on another caller's in-flight fetch times out."""


@dataclass
class _Inflight:
    future: Future
    started_at: float
    owner: bool


class RequestCoalescer:
    """Single-flight registry keyed by :class:`DataKey`.

    Usage::

        coalescer = RequestCoalescer.get_instance()
        with coalescer.claim(key) as claim:
            if not claim.owner:
                # Another caller is already fetching; reuse its result.
                return claim.result(timeout=...)
            try:
                value = fetch()
            except Exception as exc:
                claim.fail(exc)
                raise
            claim.resolve(value)
            return value
    """

    _instance: Optional["RequestCoalescer"] = None
    _instance_lock = threading.Lock()

    def __init__(self, *, wait_timeout_seconds: float = DEFAULT_WAIT_TIMEOUT_SECONDS) -> None:
        self._wait_timeout_seconds = max(1.0, float(wait_timeout_seconds))
        self._lock = threading.Lock()
        self._inflight: Dict[str, _Inflight] = {}
        self._hits = 0
        self._misses = 0

    @classmethod
    def get_instance(cls) -> "RequestCoalescer":
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        with cls._instance_lock:
            cls._instance = None

    @property
    def stats(self) -> Dict[str, int]:
        with self._lock:
            return {
                "inflight": len(self._inflight),
                "merged": self._hits,
                "started": self._misses,
            }

    def clear(self) -> None:
        """Drop all registrations; used by tests and on shutdown."""
        with self._lock:
            inflight = list(self._inflight.values())
            self._inflight.clear()
        for item in inflight:
            if not item.future.done():
                item.future.cancel()

    @contextmanager
    def claim(self, key: DataKey) -> Iterator["_Claim"]:
        """Yield a claim that is either the owner or a waiter."""
        cache_key = key.cache_key
        with self._lock:
            existing = self._inflight.get(cache_key)
            if existing is not None and not existing.future.done():
                self._hits += 1
                yield _Claim(owner=False, future=existing.future, timeout=self._wait_timeout_seconds)
                return
            if existing is not None:
                # Previous attempt finished; take over the slot.
                self._inflight.pop(cache_key, None)
            future: Future = Future()
            self._missing_slot(cache_key, future)
            self._misses += 1

        try:
            yield _Claim(owner=True, future=future, timeout=self._wait_timeout_seconds)
        finally:
            with self._lock:
                current = self._inflight.get(cache_key)
                if current is not None and current.future is future:
                    self._inflight.pop(cache_key, None)
                if not future.done():
                    future.cancel()

    def _missing_slot(self, cache_key: str, future: Future) -> None:
        # Called while ``self._lock`` is held.
        self._inflight[cache_key] = _Inflight(
            future=future,
            started_at=time.monotonic(),
            owner=True,
        )


class _Claim:
    """Handle returned by :meth:`RequestCoalescer.claim`."""

    def __init__(self, *, owner: bool, future: Future, timeout: float) -> None:
        self._owner = owner
        self._future = future
        self._timeout = timeout

    @property
    def owner(self) -> bool:
        return self._owner

    def resolve(self, value: Any) -> None:
        if not self._future.done():
            self._future.set_result(value)

    def fail(self, exc: BaseException) -> None:
        if not self._future.done():
            self._future.set_exception(exc)

    def result(self, *, timeout: Optional[float] = None) -> Any:
        """Block for the in-flight value. Owners should not call this."""
        effective = self._timeout if timeout is None else timeout
        try:
            return self._future.result(timeout=effective)
        except FutureTimeoutError as exc:
            raise CoalesceTimeout(
                f"timed out after {effective:.1f}s waiting for an in-flight fetch"
            ) from exc

    def run(self, fetch: Callable[[], Any]) -> Any:
        """Execute ``fetch`` when owner, otherwise reuse the shared result."""
        if not self._owner:
            return self.result()
        try:
            value = fetch()
        except BaseException as exc:
            self.fail(exc)
            raise
        self.resolve(value)
        return value


__all__ = [
    "CoalesceTimeout",
    "RequestCoalescer",
]
