# -*- coding: utf-8 -*-
"""Per-channel anti-ban rate limiter.

Requirements this module satisfies:

1. **One call in flight per channel.** A channel-level ``Lock`` serializes
   ``acquire()`` so two threads can never send simultaneously.
2. **Independent delay per channel.** ``SINA_RATE_LIMIT_MIN/MAX`` etc. Each
   channel keeps its own ``_last_request_at``; sina sleeping never blocks
   tencent.
3. **Independent ban domains.** Sina and Tencent are separate limiters even
   though DSA historically served both from one ``AkshareFetcher`` instance
   that shared a single ``_last_request_time``.

Why the existing implementation was insufficient
------------------------------------------------
``AkshareFetcher._enforce_rate_limit`` (data_provider/akshare_fetcher.py:456)
only compares timestamps. Two threads entering together both read the stale
timestamp, both sleep, and both send -- the exact case this module prevents.
"""

from __future__ import annotations

import logging
import os
import random
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULT_RATE_LIMIT_MIN = 2.0
DEFAULT_RATE_LIMIT_MAX = 5.0

# Channels with a documented upstream quota instead of the generic 2-5s ban
# backoff. Tushare publishes per-minute limits, so it uses a tighter jitter.
_CHANNEL_DEFAULT_BOUNDS: Dict[str, Tuple[float, float]] = {
    "tushare": (1.0, 2.0),
}


def _parse_bound(raw: Optional[str], default: float) -> float:
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return max(0.0, float(str(raw).strip()))
    except (TypeError, ValueError):
        logger.warning("invalid rate limit bound %r, using default %.1f", raw, default)
        return default


def resolve_channel_bounds(channel: str) -> Tuple[float, float]:
    """Read ``<CHANNEL>_RATE_LIMIT_MIN/MAX`` from the environment."""
    prefix = str(channel or "").strip().upper().replace("-", "_")
    if not prefix:
        raise ValueError("channel is required")
    fallback_min, fallback_max = _CHANNEL_DEFAULT_BOUNDS.get(
        prefix.lower(), (DEFAULT_RATE_LIMIT_MIN, DEFAULT_RATE_LIMIT_MAX)
    )
    min_seconds = _parse_bound(os.getenv(f"{prefix}_RATE_LIMIT_MIN"), fallback_min)
    max_seconds = _parse_bound(os.getenv(f"{prefix}_RATE_LIMIT_MAX"), fallback_max)
    if max_seconds < min_seconds:
        max_seconds = min_seconds
    return min_seconds, max_seconds


@dataclass
class _ChannelState:
    lock: threading.Lock = field(default_factory=threading.Lock)
    last_request_at: float = 0.0
    total_waits: int = 0
    total_acquired: int = 0
    total_slept_seconds: float = 0.0


class ChannelRateLimiter:
    """Serialized, jittered request gate for one channel."""

    def __init__(
        self,
        channel: str,
        *,
        min_interval_seconds: Optional[float] = None,
        max_interval_seconds: Optional[float] = None,
        sleep_func=time.sleep,
        clock=time.monotonic,
    ) -> None:
        normalized = str(channel or "").strip().lower()
        if not normalized:
            raise ValueError("channel is required")
        self.channel = normalized
        env_min, env_max = resolve_channel_bounds(normalized)
        self.min_interval = env_min if min_interval_seconds is None else max(0.0, float(min_interval_seconds))
        self.max_interval = env_max if max_interval_seconds is None else max(0.0, float(max_interval_seconds))
        if self.max_interval < self.min_interval:
            self.max_interval = self.min_interval
        self._state = _ChannelState()
        self._sleep = sleep_func
        self._clock = clock

    # -- public API --------------------------------------------------------

    def acquire(self, *, skip_jitter: bool = False) -> float:
        """Block until this channel may send exactly one request.

        Returns the seconds actually slept, useful in tests and diagnostics.
        """
        slept = 0.0
        with self._state.lock:
            if self._state.last_request_at > 0:
                elapsed = self._clock() - self._state.last_request_at
                if elapsed < self.min_interval:
                    # Only the gap up to ``min_interval``; jitter is added below.
                    wait = self.min_interval - elapsed
                    self._sleep(wait)
                    slept += wait
                    self._state.total_waits += 1

            if not skip_jitter and self.max_interval > 0:
                jitter = random.uniform(self.min_interval, self.max_interval)
                if jitter > 0:
                    self._sleep(jitter)
                    slept += jitter

            self._state.last_request_at = self._clock()
            self._state.total_acquired += 1
            self._state.total_slept_seconds += slept
        return slept

    def snapshot(self) -> Dict[str, float]:
        with self._state.lock:
            return {
                "min_interval": self.min_interval,
                "max_interval": self.max_interval,
                "total_acquired": self._state.total_acquired,
                "total_waits": self._state.total_waits,
                "total_slept_seconds": round(self._state.total_slept_seconds, 3),
            }


class ChannelRateLimiterRegistry:
    """Process-wide registry: one limiter per channel."""

    _instance: Optional["ChannelRateLimiterRegistry"] = None
    _instance_lock = threading.Lock()

    def __init__(self) -> None:
        self._limiters: Dict[str, ChannelRateLimiter] = {}
        self._lock = threading.Lock()

    @classmethod
    def get_instance(cls) -> "ChannelRateLimiterRegistry":
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        with cls._instance_lock:
            cls._instance = None

    def get(self, channel: str) -> ChannelRateLimiter:
        normalized = str(channel or "").strip().lower()
        if not normalized:
            raise ValueError("channel is required")
        with self._lock:
            limiter = self._limiters.get(normalized)
            if limiter is None:
                limiter = ChannelRateLimiter(normalized)
                self._limiters[normalized] = limiter
            return limiter

    def stats(self) -> Dict[str, Dict[str, float]]:
        with self._lock:
            items = list(self._limiters.items())
        return {name: limiter.snapshot() for name, limiter in items}

    def clear(self) -> None:
        with self._lock:
            self._limiters.clear()


def get_channel_limiter(channel: str) -> ChannelRateLimiter:
    """Return the shared limiter for ``channel``."""
    return ChannelRateLimiterRegistry.get_instance().get(channel)


__all__ = [
    "ChannelRateLimiter",
    "ChannelRateLimiterRegistry",
    "DEFAULT_RATE_LIMIT_MIN",
    "DEFAULT_RATE_LIMIT_MAX",
    "get_channel_limiter",
    "resolve_channel_bounds",
]
