# -*- coding: utf-8 -*-
"""Limit-up ladder: one day's limit-up pool grouped by consecutive-board height.

The ladder is assembled by :mod:`src.services.industry.limit_up_ladder`; this
module only resolves the two pools it needs (the session being shown and the
session before it) and hands them over. Every failure path degrades to
``{"ok": False, ...}`` instead of a 500: a page that cannot show a ladder must
say so, not break.

The pool is read from :class:`DataFetcherManager` rather than through
``DataService`` on purpose. ``DataType.LIMIT_UP_POOL`` is served with the
fetcher's default page size (20 rows), which is roughly a quarter of the first
ladder level on an average day; the manager accepts an explicit ``date`` and
``n``, so one wide read per session is enough. Results are cached locally under
the same 30-minute TTL the data service uses for this dataset.
"""

from __future__ import annotations

import logging
from datetime import date as date_type
from datetime import datetime, time as time_type, timedelta
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Query

from src.core.trading_calendar import get_market_now, get_trading_dates
from src.services.industry.limit_up_ladder import build_ladder

logger = logging.getLogger(__name__)

router = APIRouter()

LADDER_POOL_LIMIT = 500
# Wall-clock ceiling for one upstream pool read. The endpoint answers in a few
# seconds when warm; a cold upstream must not hold the page open longer.
LADDER_FETCH_DEADLINE_SEC = 20.0
# TTL for the *current* session's pool. It changes intraday, so it is kept
# short. A settled session is cached with no expiry instead: that pool is the
# final set of names that closed at the limit and can never change again, so
# refetching it would only add upstream calls for an identical answer.
LADDER_POOL_TTL_SEC = 1800.0
# How old a *settled* entry may be and still be accepted (and then promoted to
# no-expiry). Entries written before the settled-session rule existed carry the
# 30-minute TTL above; this lets them be reused instead of refetching history.
SETTLED_POOL_STALE_SEC = 30 * 24 * 3600.0

DEGRADED_POOL_UNAVAILABLE = "limit_up_pool_unavailable"
DEGRADED_REQUESTED_DATE_EMPTY = "requested_date_unavailable"
DEGRADED_POOL_TIMEOUT = "limit_up_pool_timeout"
DEGRADED_CURRENT_SESSION_EMPTY = "current_session_pool_empty"
DEGRADED_PREVIOUS_DATE_UNKNOWN = "previous_trade_date_unavailable"


def _manager():
    from data_provider.base import DataFetcherManager

    return DataFetcherManager.get_instance()


def _call_with_deadline(func, timeout_sec: float, label: str) -> Tuple[bool, Any]:
    """Run ``func`` with a caller-side deadline; return ``(ok, value)``, never raise."""
    from src.services.screening.source_guard import call_with_timeout

    try:
        return True, call_with_timeout(func, timeout_sec=timeout_sec, label=label)
    except Exception as exc:  # noqa: BLE001 - degrade to the fallback path
        logger.warning("%s failed or timed out: %s", label, exc)
        return False, None


def _pool_cache_key(trade_date: str):
    from src.data_service.contracts import DataKey, DataType

    return DataKey.build(DataType.LIMIT_UP_POOL, f"ladder:{trade_date}")


def _is_settled_session(trade_date: str, *, fetched_at: Optional[float] = None) -> bool:
    """Whether ``trade_date``'s pool was final when it was fetched.

    Two different questions are easy to conflate here:

    - *is this date in the past relative to now?* — true for yesterday's pool,
      but also true for a pool fetched this morning that was still incomplete;
    - *was the pool complete when we fetched it?* — the one that actually decides
      whether the snapshot may be cached forever.

    ``fetched_at`` (the cache entry's write time) answers the second. Without it
    a mid-session snapshot from this morning would be promoted to permanent once
    the close passed, freezing a partial ladder. When ``fetched_at`` is omitted we
    fall back to the now-based check, which is correct for a value we are about
    to write *now*.
    """
    try:
        from src.data_service.board_history import last_settled_trade_date

        target = date_type.fromisoformat(trade_date)
        if target > last_settled_trade_date("cn"):
            return False
        if fetched_at is None:
            return True

        # The snapshot is only final if it was taken at or after that session's
        # close. Before the close the pool was still accumulating names.
        written = datetime.fromtimestamp(fetched_at)
        if written.date() < target:
            return True  # fetched on a later date: the session was long closed
        close_at = datetime.combine(target, time_type(15, 0))
        return written >= close_at
    except Exception as exc:  # noqa: BLE001 - an unsure calendar means "keep short TTL"
        logger.debug("settled-session check unavailable for %s: %s", trade_date, exc)
        return False


def _pool_ttl_for(trade_date: str) -> Optional[float]:
    """Cache TTL for one session's pool.

    ``None`` means "never expires", which is right for a settled session: the
    ladder for a closed day is immutable, so refetching it every 30 minutes only
    adds upstream calls and latency for a result that cannot change.
    """
    return None if _is_settled_session(trade_date) else LADDER_POOL_TTL_SEC


def _read_cached_pool(trade_date: str) -> Optional[List[Dict[str, Any]]]:
    from src.data_service.cache import DataCache

    cache = DataCache.get_instance()
    try:
        entry = cache.get(_pool_cache_key(trade_date))
    except Exception as exc:  # noqa: BLE001 - a cache miss must never fail a page
        logger.debug("ladder pool cache read skipped: %s", exc)
        return None

    # A settled session's pool is immutable, so an entry written before this rule
    # existed (30-minute TTL) is still valid. Accept it regardless of age and
    # promote it to a no-expiry entry so ``purge_expired`` cannot drop history
    # that would then have to be refetched.
    #
    # The promote decision uses the entry's own write time: a snapshot taken
    # mid-session is NOT final even though its date is now in the past, so it must
    # keep the short TTL and be refreshed once the session closes.
    if entry is None and _is_settled_session(trade_date):
        try:
            entry = cache.get(_pool_cache_key(trade_date), ttl_seconds=SETTLED_POOL_STALE_SEC)
        except Exception as exc:  # noqa: BLE001 - best effort
            logger.debug("ladder settled pool stale read skipped: %s", exc)
            return None
        if entry is not None:
            _promote_settled_pool(trade_date, entry)

    payload = getattr(entry, "payload", None)
    if isinstance(payload, list) and payload:
        return [row for row in payload if isinstance(row, dict)]
    return None


def _promote_settled_pool(trade_date: str, entry: Any) -> None:
    """Rewrite a *complete* settled entry without an expiry.

    A snapshot taken before that session's close is incomplete and must keep the
    short TTL: promoting it would freeze a partial ladder forever.
    """
    from src.data_service.cache import DataCache

    payload = getattr(entry, "payload", None)
    if not isinstance(payload, list) or not payload:
        return
    if not _is_settled_session(trade_date, fetched_at=getattr(entry, "fetched_at", None)):
        return
    try:
        DataCache.get_instance().set(
            _pool_cache_key(trade_date),
            payload,
            source=str(getattr(entry, "source", "") or "ladder"),
            ttl_seconds=None,
        )
    except Exception as exc:  # noqa: BLE001 - promotion is best effort
        logger.debug("ladder settled pool promote skipped: %s", exc)


def _write_cached_pool(trade_date: str, rows: List[Dict[str, Any]]) -> None:
    from src.data_service.cache import DataCache

    if not rows:
        return
    try:
        DataCache.get_instance().set(
            _pool_cache_key(trade_date),
            rows,
            source="ladder",
            ttl_seconds=_pool_ttl_for(trade_date),
        )
    except Exception as exc:  # noqa: BLE001 - caching is optional
        logger.debug("ladder pool cache write skipped: %s", exc)


def _fetch_pool(trade_date: date_type) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Fetch one session's pool. Returns ``(rows, degraded_code)``.

    An empty or failed read is reported through the returned code instead of
    raised, so the caller can try an earlier session and still explain itself.
    """
    key = trade_date.isoformat()
    cached = _read_cached_pool(key)
    if cached is not None:
        return cached, None

    ok, rows = _call_with_deadline(
        lambda: _manager().get_limit_up_pool(date=trade_date.strftime("%Y%m%d"), n=LADDER_POOL_LIMIT),
        LADDER_FETCH_DEADLINE_SEC,
        "limit_up_pool",
    )
    if ok and isinstance(rows, list) and rows:
        cleaned = [row for row in rows if isinstance(row, dict)]
        _write_cached_pool(key, cleaned)
        return cleaned, None
    return [], None if ok else DEGRADED_POOL_TIMEOUT


def _session_dates() -> Tuple[date_type, Optional[date_type]]:
    """Return ``(current_session, previous_session)`` for the A-share market.

    "Current" is the most recent session at or before the market-local date, so
    a weekend request shows the last real ladder instead of an empty one.
    ``previous_session`` is ``None`` when the calendar cannot say; the caller
    then reports the promotion as unavailable instead of guessing a date.
    """
    today = get_market_now("cn").date()
    sessions = get_trading_dates("cn", today - timedelta(days=30), today)
    if sessions is None:
        return today, None
    earlier = [session.date() for session in sessions if session.date() <= today]
    if not earlier:
        return today, None
    return earlier[-1], (earlier[-2] if len(earlier) > 1 else None)


def _previous_session_before(reference: date_type) -> Optional[date_type]:
    """Session immediately before ``reference``, or ``None`` if unknowable."""
    sessions = get_trading_dates("cn", reference - timedelta(days=30), reference)
    if sessions is None:
        return None
    earlier = [session.date() for session in sessions if session.date() < reference]
    return earlier[-1] if earlier else None


def _parse_date(raw: str) -> Optional[date_type]:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def _failure(error: str, degraded: List[str]) -> Dict[str, Any]:
    return {
        "ok": False,
        "as_of": "",
        "total": 0,
        "levels": [],
        "max_level": 0,
        "distribution": {},
        "promotion": {"available": False},
        "broken_count": 0,
        "yizi_count": 0,
        "degraded": degraded,
        "error": error,
    }


def _assemble(requested: Optional[date_type]) -> Dict[str, Any]:
    """Resolve both pools and build the ladder. Raises only on programming errors."""
    degraded: List[str] = []
    current_session, previous_session = _session_dates()
    target = requested or current_session

    rows, failure = _fetch_pool(target)
    if failure:
        degraded.append(failure)
    if not rows and requested is None and previous_session is not None:
        # Before the open (or on a session whose pool has not published yet) the
        # current session is legitimately empty. Showing the last completed
        # ladder is more useful than an empty page, and the label says so.
        rows, failure = _fetch_pool(previous_session)
        if rows:
            degraded.append(DEGRADED_CURRENT_SESSION_EMPTY)
            target, previous_session = previous_session, _previous_session_before(previous_session)

    if not rows:
        # An explicitly requested day that has no pool is a different message
        # from "the live upstream is down": one is a wrong/empty date, the
        # other is a data outage. The page shows them differently.
        code = DEGRADED_REQUESTED_DATE_EMPTY if requested is not None else DEGRADED_POOL_UNAVAILABLE
        if code not in degraded:
            degraded.append(code)
        return {**_failure(code, degraded), "as_of": target.isoformat()}

    if requested is not None and requested != current_session:
        # An explicit historical day compares against the session before it.
        previous_session = _previous_session_before(requested)

    previous_rows: List[Dict[str, Any]] = []
    if previous_session is None:
        degraded.append(DEGRADED_PREVIOUS_DATE_UNKNOWN)
    else:
        previous_rows, failure = _fetch_pool(previous_session)
        if failure and failure not in degraded:
            degraded.append(failure)

    ladder = build_ladder(rows, previous_pool=previous_rows or None, as_of=target.isoformat())
    merged = list(ladder.get("degraded") or [])
    for code in degraded:
        if code not in merged:
            merged.append(code)
    ladder["degraded"] = merged
    return ladder


@router.get(
    "/",
    summary="连板天梯",
    description=(
        "把当日涨停池按连板数分层，高位在上、低位在下，并给出每层的封板强度、行业分布"
        "与昨日→今日的晋级情况。昨日池取上一交易日；取不到时 promotion.available=false "
        "并在 degraded 中说明，不编造晋级率。任何异常都返回 ok=false 而不会 500。"
    ),
)
def get_ladder(
    date: str = Query("", description="交易日 YYYY-MM-DD，留空取最近交易日"),
) -> Dict[str, Any]:
    try:
        if str(date or "").strip():
            requested = _parse_date(date)
            if requested is None:
                return _failure("invalid_date", ["invalid_date"])
        else:
            requested = None
        return _assemble(requested)
    except Exception as exc:  # noqa: BLE001 - the page must degrade, not 500
        logger.warning("ladder build failed: %s", exc)
        return _failure(str(exc), ["ladder_error"])


@router.get(
    "/levels",
    summary="连板天梯分布",
    description="只返回连板高度分布，用于前端画柱状图。",
)
def get_ladder_levels(
    date: str = Query("", description="交易日 YYYY-MM-DD，留空取最近交易日"),
) -> Dict[str, Any]:
    try:
        requested = _parse_date(date)
        ladder = _assemble(requested)
        return {
            "distribution": ladder.get("distribution") or {},
            "max_level": ladder.get("max_level") or 0,
            "total": ladder.get("total") or 0,
        }
    except Exception as exc:  # noqa: BLE001 - same contract as the ladder itself
        logger.warning("ladder levels failed: %s", exc)
        return {"distribution": {}, "max_level": 0, "total": 0, "ok": False, "error": str(exc)}


__all__ = ["router"]
