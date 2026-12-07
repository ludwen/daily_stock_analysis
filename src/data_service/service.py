# -*- coding: utf-8 -*-
"""The orchestrator: cache -> coalesce -> route -> fetch.

Flow for one :class:`DataKey`:

1. cache hit (memory, then the dedicated SQLite file) -> return immediately
2. otherwise take the coalescer's claim for that key
3. owner resolves the channel chain from the router and fetches; waiters
   reuse the owner's result instead of issuing a duplicate request
4. successful results are written back to the cache

Batch datasets (individual quotes) skip steps 2-3 per key and instead use
:mod:`src.data_service.batch_quote`, which issues one request per channel
fragment and writes every symbol into the cache in one pass.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence

from src.data_service.cache import DataCache
from src.data_service.coalescer import CoalesceTimeout, RequestCoalescer
from src.data_service.contracts import (
    MARKET_SUBJECT,
    DataKey,
    DataRequirement,
    DataResult,
    DataType,
)
from src.data_service.router import DataRouter, get_router

logger = logging.getLogger(__name__)

# Default TTLs in seconds, overridable via DATA_CACHE_TTL_*_SEC.
_DEFAULT_TTL: Dict[DataType, Optional[float]] = {
    DataType.DAILY_K: None,          # traded-day based, handled by caller
    DataType.REALTIME_QUOTE: 60.0,
    DataType.CHIP: 3600.0,
    DataType.FUNDAMENTAL: 7200.0,
    DataType.SECTOR_RANK: 300.0,
    DataType.CONCEPT_RANK: 300.0,
    DataType.MARKET_STATS: 300.0,
    DataType.MAIN_INDICES: 60.0,
    DataType.LIMIT_UP_POOL: 1800.0,
    DataType.STOCK_NAME: 86400.0,
    DataType.BELONG_BOARDS: 3600.0,
    # Board quotes are a snapshot of the current session. Five minutes keeps
    # page tab switching cheap without showing a stale board list for long;
    # the page always blocks for a fresh value once this expires (no
    # stale-while-revalidate), per product decision.
    # This 300s TTL only covers the current session snapshot. The trade-date
    # archive that the strategy center compares across days is the same
    # DataType under subject ``ARCHIVE`` (see
    # ``default_fetchers.archive_board_snapshot``) and must not be mixed with
    # this snapshot key.
    DataType.SECTOR_QUOTE_EM: 300.0,
    DataType.SECTOR_QUOTE_PUSH: 300.0,
    DataType.INDUSTRY_CONSTITUENTS: 86400.0,
    # Historical board K-line: one row per trade date. The caller decides
    # whether a date is "settled" (immutable) or "today" (must refetch); see
    # board_history.py.
    DataType.BOARD_DAILY_K: None,
    # Same trade-date rule for per-symbol daily bars; see stock_history.py.
    DataType.STOCK_DAILY_K: None,
}

_ENV_TTL_BY_TYPE: Dict[DataType, str] = {
    DataType.DAILY_K: "DATA_CACHE_TTL_DAILY_K_SEC",
    DataType.REALTIME_QUOTE: "DATA_CACHE_TTL_REALTIME_SEC",
    DataType.CHIP: "DATA_CACHE_TTL_CHIP_SEC",
    DataType.SECTOR_RANK: "DATA_CACHE_TTL_RANKING_SEC",
    DataType.CONCEPT_RANK: "DATA_CACHE_TTL_RANKING_SEC",
    DataType.MARKET_STATS: "DATA_CACHE_TTL_MARKET_STATS_SEC",
}


def resolve_ttl(data_type: DataType) -> Optional[float]:
    """TTL for ``data_type``: env override wins, then the table default."""
    env_name = _ENV_TTL_BY_TYPE.get(data_type)
    if env_name:
        raw = os.getenv(env_name)
        if raw is not None and str(raw).strip() != "":
            try:
                value = float(str(raw).strip())
                return value if value > 0 else None
            except (TypeError, ValueError):
                logger.warning("invalid %s=%r, using default", env_name, raw)
    return _DEFAULT_TTL.get(data_type)


DEFAULT_FAILURE_TTL_SECONDS = 120.0


def _resolve_failure_ttl() -> float:
    """How long to remember a failed fetch before retrying the upstream.

    Short by design: long enough that a page refresh does not pay the full
    timeout again, short enough that a recovered upstream is picked up quickly.
    Set ``DATA_CACHE_FAILURE_TTL_SEC=0`` to disable negative caching.
    """
    raw = os.getenv("DATA_CACHE_FAILURE_TTL_SEC")
    if raw is None or str(raw).strip() == "":
        return DEFAULT_FAILURE_TTL_SECONDS
    try:
        return max(0.0, float(str(raw).strip()))
    except (TypeError, ValueError):
        logger.warning("invalid DATA_CACHE_FAILURE_TTL_SEC=%r, using default", raw)
        return DEFAULT_FAILURE_TTL_SECONDS


@dataclass
class DataServiceStats:
    cache_hits: int = 0
    cache_misses: int = 0
    fetches: int = 0
    failures: int = 0
    coalesced: int = 0
    last_errors: Dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "fetches": self.fetches,
            "failures": self.failures,
            "coalesced": self.coalesced,
            "last_errors": dict(self.last_errors),
        }


# Fetcher signature: (key, channels) -> (payload, source) or None.
FetchCallable = Callable[[DataKey, Sequence[str]], Optional[tuple]]


class DataService:
    """Single entry point for every dataset read."""

    _instance: Optional["DataService"] = None
    _instance_lock = None

    def __init__(
        self,
        *,
        cache: Optional[DataCache] = None,
        coalescer: Optional[RequestCoalescer] = None,
        router: Optional[DataRouter] = None,
    ) -> None:
        self._cache = cache or DataCache.get_instance()
        self._coalescer = coalescer or RequestCoalescer.get_instance()
        self._router = router or get_router()
        self._stats = DataServiceStats()
        self._fetchers: Dict[DataType, FetchCallable] = {}
        self._batch_fetcher_factory: Optional[Callable[[], Any]] = None

    # -- registration ------------------------------------------------------

    def register_fetcher(self, data_type: DataType | str, fetcher: FetchCallable) -> None:
        """Bind a concrete fetch implementation to a dataset."""
        self._fetchers[DataType.coerce(data_type)] = fetcher

    def register_batch_fetcher_factory(self, factory: Callable[[], Any]) -> None:
        self._batch_fetcher_factory = factory

    @property
    def stats(self) -> DataServiceStats:
        return self._stats

    @property
    def cache(self) -> DataCache:
        return self._cache

    @property
    def router(self) -> DataRouter:
        return self._router

    # -- single key --------------------------------------------------------

    def get(
        self,
        key: DataKey,
        *,
        ttl_seconds: Optional[float] = None,
        force_refresh: bool = False,
    ) -> DataResult:
        """Return one dataset, honoring cache, coalescing and the router."""
        ttl = resolve_ttl(key.data_type) if ttl_seconds is None else ttl_seconds

        if not force_refresh:
            cached = self._cache.get(key, ttl_seconds=ttl)
            if cached is not None:
                # A negative entry records a recent failure; surface it as a
                # failure instead of a hit so callers fall back exactly as they
                # would have on the original attempt.
                if isinstance(cached.payload, dict) and cached.payload.get("__failure__"):
                    self._stats.cache_hits += 1
                    return DataResult(
                        key=key,
                        payload=None,
                        error=str(cached.payload.get("error") or "recent fetch failed"),
                        quality=str(cached.payload.get("quality") or "failed"),
                        fetched_at=_to_datetime(cached.fetched_at),
                    )
                self._stats.cache_hits += 1
                return DataResult(
                    key=key,
                    payload=cached.payload,
                    source=cached.source,
                    fetched_at=_to_datetime(cached.fetched_at),
                    quality=cached.quality,
                )
        self._stats.cache_misses += 1

        fetch = self._fetchers.get(key.data_type)
        if fetch is None:
            return DataResult(
                key=key,
                payload=None,
                error=f"no fetcher registered for {key.data_type.value}",
                quality="unavailable",
            )

        channels = self._router.channels_for(key.data_type)
        try:
            with self._coalescer.claim(key) as claim:
                if not claim.owner:
                    self._stats.coalesced += 1
                    try:
                        payload, source = claim.result()
                    except CoalesceTimeout:
                        raise
                else:
                    payload, source = self._run_fetch(claim, key, channels, fetch)
        except CoalesceTimeout as exc:
            self._stats.failures += 1
            self._record_error(key, str(exc))
            self._write_failure(key, str(exc), "timeout")
            return DataResult(key=key, payload=None, error=str(exc), quality="timeout")
        except Exception as exc:
            self._stats.failures += 1
            self._record_error(key, str(exc))
            self._write_failure(key, str(exc), "failed")
            return DataResult(key=key, payload=None, error=str(exc), quality="failed")

        if payload is None:
            self._write_failure(key, "empty payload", "empty")
            return DataResult(key=key, payload=None, error="empty payload", quality="empty")

        self._cache.set(key, payload, source=source, ttl_seconds=ttl)
        return DataResult(
            key=key,
            payload=payload,
            source=source,
            fetched_at=_to_datetime(time.time()),
        )

    def _write_failure(self, key: DataKey, error: str, quality: str) -> None:
        """Cache a failure briefly so a dead upstream is not retried on every read.

        Without this, a board quote request that takes ~50s to fail would take
        another ~50s on the very next page load, because failures were never
        cached and the caller had no way to know the upstream was down.

        The negative entry is short-lived (``DATA_CACHE_FAILURE_TTL_SEC``,
        default 120s) so recovery is quick, and it is marked with
        ``quality="failed"`` so callers can tell it apart from real data.
        """
        failure_ttl = _resolve_failure_ttl()
        if failure_ttl <= 0:
            return
        self._cache.set(
            key,
            {"__failure__": True, "error": error, "quality": quality},
            source="",
            quality=quality,
            ttl_seconds=failure_ttl,
        )

    def _run_fetch(
        self,
        claim,
        key: DataKey,
        channels: Sequence[str],
        fetch: FetchCallable,
    ) -> tuple:
        def _do_fetch():
            self._stats.fetches += 1
            result = fetch(key, channels)
            if result is None:
                raise RuntimeError(f"fetcher returned nothing for {key.cache_key}")
            return result

        return claim.run(_do_fetch)

    # -- batch -------------------------------------------------------------

    def get_many(
        self,
        keys: Iterable[DataKey],
        *,
        ttl_seconds: Optional[float] = None,
        force_refresh: bool = False,
    ) -> Dict[str, DataResult]:
        """Resolve several keys, batching quote-style datasets.

        Cached hits are served first; everything else is grouped by dataset
        so batchable types make one request per channel fragment.
        """
        key_list: List[DataKey] = list(keys)
        results: Dict[str, DataResult] = {}
        pending: Dict[DataType, List[DataKey]] = {}

        for key in key_list:
            ttl = resolve_ttl(key.data_type) if ttl_seconds is None else ttl_seconds
            if not force_refresh:
                cached = self._cache.get(key, ttl_seconds=ttl)
                if cached is not None:
                    self._stats.cache_hits += 1
                    results[key.cache_key] = DataResult(
                        key=key,
                        payload=cached.payload,
                        source=cached.source,
                        fetched_at=_to_datetime(cached.fetched_at),
                        quality=cached.quality,
                    )
                    continue
            self._stats.cache_misses += 1
            pending.setdefault(key.data_type, []).append(key)

        for data_type, group in pending.items():
            if self._router.is_batchable(data_type) and self._batch_fetcher_factory is not None:
                results.update(self._fetch_batch(group, ttl_seconds))
                continue
            for key in group:
                results[key.cache_key] = self.get(key, ttl_seconds=ttl_seconds, force_refresh=True)

        return results

    def _fetch_batch(
        self,
        keys: Sequence[DataKey],
        ttl_seconds: Optional[float],
    ) -> Dict[str, DataResult]:
        factory = self._batch_fetcher_factory
        if factory is None:
            return {}
        batch_fetcher = factory()
        codes = [key.subject for key in keys]
        try:
            rows = batch_fetcher.fetch_all(codes)
        except Exception as exc:
            self._stats.failures += 1
            logger.warning("[data_service] batch fetch failed: %s", exc)
            return {
                key.cache_key: DataResult(key=key, payload=None, error=str(exc), quality="failed")
                for key in keys
            }

        self._stats.fetches += 1
        ttl = resolve_ttl(DataType.REALTIME_QUOTE) if ttl_seconds is None else ttl_seconds
        results: Dict[str, DataResult] = {}
        for key in keys:
            row = rows.get(key.subject)
            if row is None:
                results[key.cache_key] = DataResult(
                    key=key, payload=None, error="not returned by upstream", quality="empty"
                )
                continue
            source = str(row.get("_source") or "")
            self._cache.set(key, row, source=source, ttl_seconds=ttl)
            results[key.cache_key] = DataResult(
                key=key,
                payload=row,
                source=source,
                fetched_at=_to_datetime(time.time()),
            )
        return results

    # -- manifest driven ---------------------------------------------------

    def run_manifest(
        self,
        requirements: Sequence[DataRequirement],
        *,
        ttl_seconds: Optional[float] = None,
    ) -> Dict[str, DataResult]:
        """Resolve every requirement in order, degrading optional failures."""
        results: Dict[str, DataResult] = {}
        for requirement in requirements:
            result = self.get(requirement.key, ttl_seconds=requirement.ttl_seconds)
            results[requirement.key.cache_key] = result
            if not result.ok:
                if requirement.required:
                    logger.info(
                        "[data_service] required dataset failed: %s (%s)",
                        requirement.key.cache_key,
                        result.error,
                    )
                else:
                    logger.debug(
                        "[data_service] optional dataset skipped: %s (%s)",
                        requirement.key.cache_key,
                        result.error,
                    )
        return results

    # -- diagnostics -------------------------------------------------------

    def _record_error(self, key: DataKey, message: str) -> None:
        self._stats.last_errors[key.cache_key] = message
        if len(self._stats.last_errors) > 50:
            for stale in list(self._stats.last_errors.keys())[:25]:
                self._stats.last_errors.pop(stale, None)

    def describe(self) -> Dict[str, Any]:
        return {
            "stats": self._stats.as_dict(),
            "cache": self._cache.stats(),
            "coalescer": self._coalescer.stats,
            "routes": self._router.describe(),
            "registered": sorted(item.value for item in self._fetchers),
        }


def _to_datetime(epoch: Optional[float]):
    if epoch is None:
        return None
    from datetime import datetime, timezone

    return datetime.fromtimestamp(float(epoch), tz=timezone.utc)


def get_cache_diagnostics() -> Dict[str, Any]:
    """Overview of every cache layer for ``/data/describe`` and diagnostics.

    Imports stay inside the function: ``board_history`` and ``stock_history``
    depend on the cache and the trading calendar, so importing them at module
    scope would make :mod:`src.data_service.service` heavier and risk an import
    cycle through the fetcher registration path.
    """
    from src.data_service.board_history import get_board_daily_cache_stats
    from src.data_service.stock_history import get_stock_daily_cache_stats

    return {
        "cache": DataCache.get_instance().stats(),
        "board_daily": get_board_daily_cache_stats(),
        "stock_daily": get_stock_daily_cache_stats(),
    }


_default_service: Optional[DataService] = None


def get_data_service() -> DataService:
    global _default_service
    if _default_service is None:
        _default_service = DataService()
        _register_default_fetchers(_default_service)
    return _default_service


def reset_data_service() -> None:
    """Drop the singleton; used by tests and on configuration reload."""
    global _default_service
    _default_service = None


def _register_default_fetchers(service: DataService) -> None:
    """Wire the real fetchers.

    Imports stay inside the function so the pure modules (contracts, cache,
    coalescer, queue, rate_limiter) remain importable without the heavy
    fetcher stack.
    """
    from src.data_service.default_fetchers import register_default_fetchers

    register_default_fetchers(service)


__all__ = [
    "DataService",
    "DataServiceStats",
    "MARKET_SUBJECT",
    "get_cache_diagnostics",
    "get_data_service",
    "reset_data_service",
    "resolve_ttl",
]
