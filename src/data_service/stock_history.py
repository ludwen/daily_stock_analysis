# -*- coding: utf-8 -*-
"""Per-stock daily K-line with trade-date aware caching.

Same rule as :mod:`src.data_service.board_history`: a bar for a settled trade
date is immutable and is cached forever, while the current session's partial
bar is returned to the caller but never persisted.

Upstream is the existing screening daily chain
(:func:`src.services.screening.daily.fetch_daily_history`), which already
handles tencent -> sina -> akshare -> baostock fallback and request coalescing.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Sequence

from src.core.trading_calendar import get_market_for_stock
from src.data_service.board_history import (
    env_flag,
    last_settled_trade_date,
    summarize_bars,
)
from src.data_service.cache import DataCache
from src.data_service.contracts import DataKey, DataType

logger = logging.getLogger(__name__)

DEFAULT_STOCK_DAILY_DAYS = 120
MIN_STOCK_DAILY_DAYS = 20
MAX_STOCK_DAILY_DAYS = 500
# Measured in the deployed container: Tencent (0.24s) and Sina (0.22s) daily
# endpoints answer immediately, while Eastmoney is unreachable. ``auto`` keeps
# that direct-first chain (tencent -> sina -> akshare -> baostock). Flip this to
# False to pin the fetch to Tencent only, which also skips Tushare (and its
# permission check) even when a TUSHARE_TOKEN is configured.
STOCK_DAILY_PREFER_DIRECT_SOURCES = True
_DIRECT_ONLY_SOURCE = "tencent"
_DEFAULT_SOURCE = "auto"

# Adjustment bases a cached series can carry. Recorded per entry so a caller can
# tell a forward-adjusted series from an unadjusted one: the Sina fallback
# returns unadjusted prices, and mixing the two silently corrupts every derived
# indicator.
ADJUSTMENT_QFQ = "qfq"
ADJUSTMENT_NONE = "none"
ADJUSTMENT_UNKNOWN = "unknown"

# How long after being built an entry stays eligible for the ex-dividend rebase
# check. The cache key already includes the settle date, so older entries are
# rebuilt by the key rolling forward; only a same-settle-date entry can be stale
# in a way that matters (a rebase that happened on an unsettled trade date).
REBASE_CHECK_WINDOW_SEC = 36 * 60 * 60
# Relative gap between the cached last close and the live one that implies the
# series was rescaled by an adjustment factor rather than just moved intraday.
REBASE_TOLERANCE = 0.02

_STATS_LOCK = threading.Lock()
_STATS: Dict[str, Any] = {
    "hits": 0,
    "misses": 0,
    "fetches": 0,
    "failures": 0,
    "rebasings": 0,
    "last_error": "",
}
_CACHED_SUBJECTS: set[str] = set()
# Source and adjustment of the most recent cache hit, so the caller can report
# them without a second lookup.
_LAST_HIT: Dict[str, str] = {}


def stock_daily_cache_enabled() -> bool:
    """Whether stock daily bars may be read from / written to the local cache."""
    return env_flag("STOCK_DAILY_CACHE_ENABLED", True)


def _resolve_source() -> str:
    """Daily source passed to the screening chain.

    ``auto`` is the direct-first chain (tencent -> sina -> akshare -> baostock)
    and is what we want. It only diverges when a ``TUSHARE_TOKEN`` is
    configured: ``auto`` then tries Tushare first, which is slow and can fail on
    insufficient points, so the measured-fast Tencent endpoint is pinned
    instead. Set ``STOCK_DAILY_PREFER_DIRECT_SOURCES = False`` to pin Tencent
    unconditionally.
    """
    if not STOCK_DAILY_PREFER_DIRECT_SOURCES:
        return _DIRECT_ONLY_SOURCE
    if _tushare_configured():
        return _DIRECT_ONLY_SOURCE
    return _DEFAULT_SOURCE


def _tushare_configured() -> bool:
    return bool(
        (os.getenv("TUSHARE_TOKEN") or "").strip()
        or (os.getenv("TUSHARE_API_TOKEN") or "").strip()
    )


def _bump(counter: str, amount: int = 1) -> None:
    with _STATS_LOCK:
        _STATS[counter] = int(_STATS.get(counter) or 0) + amount


def _record_error(message: str) -> None:
    with _STATS_LOCK:
        _STATS["last_error"] = str(message or "")


def _record_cached(subject: str) -> None:
    with _STATS_LOCK:
        _CACHED_SUBJECTS.add(subject)


def get_stock_daily_cache_stats() -> Dict[str, Any]:
    """In-process counters for the stock daily cache (diagnostics only)."""
    with _STATS_LOCK:
        counters = {key: value for key, value in _STATS.items()}
        cached_series = len(_CACHED_SUBJECTS)
    return {"enabled": stock_daily_cache_enabled(), **counters, "cached_series": cached_series}


def _resolve_days(days: Optional[int]) -> int:
    try:
        value = int(days) if days is not None else DEFAULT_STOCK_DAILY_DAYS
    except (TypeError, ValueError):
        value = DEFAULT_STOCK_DAILY_DAYS
    return max(MIN_STOCK_DAILY_DAYS, min(value, MAX_STOCK_DAILY_DAYS))


def _normalize_date(value: Any) -> str:
    """Normalize ``YYYY-MM-DD`` / ``YYYYMMDD`` / ``YYYY/MM/DD`` to ISO date."""
    text = str(value or "").strip()
    if not text:
        return ""
    head = text[:10]
    for candidate in (head, head[:8]):
        for fmt in ("%Y-%m-%d", "%Y%m%d", "%Y/%m/%d"):
            try:
                return datetime.strptime(candidate, fmt).date().isoformat()
            except (TypeError, ValueError):
                continue
    return head


def _to_float(value: Any) -> Optional[float]:
    try:
        if value is None or value == "-" or value == "":
            return None
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if parsed != parsed:  # NaN
        return None
    return parsed


def _frame_to_bars(frame: Any) -> List[Dict[str, Any]]:
    """Convert a daily-history DataFrame into plain bar dicts."""
    if frame is None or getattr(frame, "empty", True):
        return []

    bars: List[Dict[str, Any]] = []
    for record in frame.to_dict(orient="records"):
        normalized = {str(key).strip().lower(): value for key, value in record.items()}
        bar_date = _normalize_date(normalized.get("date") or normalized.get("trade_date"))
        if not bar_date:
            continue
        bars.append(
            {
                "date": bar_date,
                "open": _to_float(normalized.get("open")),
                "close": _to_float(normalized.get("close")),
                "high": _to_float(normalized.get("high")),
                "low": _to_float(normalized.get("low")),
                "volume": _to_float(normalized.get("volume")),
                "amount": _to_float(normalized.get("amount")),
            }
        )
    bars.sort(key=lambda bar: bar["date"])
    return bars


def _target_through(as_of: Optional[str], market: Optional[str]) -> date:
    """Last settled date this response may reuse, honouring an explicit ``as_of``."""
    settled_date = last_settled_trade_date(market or "cn")
    requested = _normalize_date(as_of)
    if not requested:
        return settled_date
    try:
        parsed = datetime.strptime(requested, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return settled_date
    return min(parsed, settled_date)


def _cache_key(code: str, days: int, through: date) -> DataKey:
    return DataKey.build(DataType.STOCK_DAILY_K, code, {"days": days, "through": through.isoformat()})


def _result(
    code: str,
    bars: List[Dict[str, Any]],
    *,
    as_of: str,
    settled: bool,
    cached: bool,
    source: str = "",
    adjustment: str = "",
) -> Dict[str, Any]:
    return {
        "ok": bool(bars),
        "code": code,
        "as_of": as_of,
        "settled": bool(settled),
        "cached": cached,
        "source": source,
        "adjustment": adjustment or ADJUSTMENT_UNKNOWN,
        "bars": bars,
        "count": len(bars),
        "summary": summarize_bars(bars),
    }


def _fail(code: str, message: str, as_of: str) -> Dict[str, Any]:
    result = _result(code, [], as_of=as_of, settled=False, cached=False)
    result["error"] = message
    return result


def _adjustment_of(source: str, frame: Any = None) -> str:
    """Adjustment basis implied by the upstream that served the bars.

    Sina is the only source with two paths: its adjusted vendor series (via
    akshare) carries forward-adjusted prices, while its lightweight K-line
    endpoint serves unadjusted ones. ``frame.attrs["sina_adjusted"]`` records
    which path ran, so a basis switch is never guessed.
    """
    normalized = str(source or "").strip().lower()
    if normalized.startswith("sina"):
        attrs = getattr(frame, "attrs", {}) or {}
        return ADJUSTMENT_QFQ if attrs.get("sina_adjusted") else ADJUSTMENT_NONE
    if not normalized:
        return ADJUSTMENT_UNKNOWN
    return ADJUSTMENT_QFQ


def _cached_entry(code: str, days: int, through: date) -> Optional[List[Dict[str, Any]]]:
    """Return cached settled bars when they already cover ``through``.

    The key already includes ``through``, so a new trade date naturally misses
    and the series is rebuilt daily. That leaves one narrow window: an
    ex-dividend that takes effect on a trade date whose session has not closed
    yet keeps the *previous* settle date as the key, so cached bars would still
    carry the pre-adjustment basis for that day.

    Only absolute prices are affected by this (ratios such as ``chg_5d`` or
    ``price/MA20`` are scale-invariant and stay correct), so the check is
    deliberately cheap: it compares the cached last close against the live one
    only when the entry is that new, and fails open on any error.
    """
    entry = DataCache.get_instance().get(_cache_key(code, days, through))
    payload = getattr(entry, "payload", None)
    if not isinstance(payload, dict):
        return None
    bars = payload.get("bars")
    if not isinstance(bars, list) or not bars:
        return None
    if _normalize_date(payload.get("through")) < through.isoformat():
        return None

    adjustment = str(payload.get("adjustment") or ADJUSTMENT_UNKNOWN)
    if adjustment == ADJUSTMENT_QFQ and _may_have_rebased(code, payload, bars):
        _bump("rebasings")
        logger.info("stock daily cache rebased for %s, refetching", code)
        return None

    _LAST_HIT.update(
        {
            "source": str(payload.get("source") or ""),
            "adjustment": adjustment,
        }
    )
    return bars


def _may_have_rebased(code: str, payload: Dict[str, Any], bars: List[Dict[str, Any]]) -> bool:
    """Whether a forward-adjusted entry might predate an ex-dividend event.

    Guarded twice so the common path costs nothing:
    - the entry must be freshly built (same settle date, built recently), since
      older entries are rebuilt by the key rolling forward anyway;
    - only then is one lightweight quote fetched to compare the last close.

    Fails open: a quote hiccup keeps the entry rather than forcing a refetch.
    """
    # Unadjusted prices are immutable, so there is nothing to detect here.
    if str(payload.get("adjustment") or "") != ADJUSTMENT_QFQ:
        return False
    built_at = payload.get("built_at")
    try:
        age = time.time() - float(built_at)
    except (TypeError, ValueError):
        return False
    if age < 0 or age > REBASE_CHECK_WINDOW_SEC:
        return False

    cached_last = _to_float(bars[-1].get("close")) if bars else None
    if not cached_last:
        return False
    try:
        from src.services.screening.daily import _fetch_daily_tencent

        frame = _fetch_daily_tencent(code, lookback_days=3)
        live_last = _to_float(frame["close"].iloc[-1]) if len(frame) else None
    except Exception as exc:  # noqa: BLE001 - never block a read on this check
        logger.debug("rebase check skipped for %s: %s", code, exc)
        return False
    if not live_last:
        return False
    # A rebase rescales bars before the event, so the last cached close no longer
    # matches the live price by roughly the adjustment factor.
    return abs(cached_last - live_last) > max(abs(live_last) * REBASE_TOLERANCE, 1e-6)


def _cached_entry(code: str, days: int, through: date) -> Optional[List[Dict[str, Any]]]:
    """Return cached settled bars when they already cover ``through``.

    A forward-adjusted entry also has to survive an ex-dividend: the stored
    fingerprint is compared against the bars it holds, and a rebase invalidates
    the entry instead of serving stale rescaled prices.
    """
    entry = DataCache.get_instance().get(_cache_key(code, days, through))
    payload = getattr(entry, "payload", None)
    if not isinstance(payload, dict):
        return None
    bars = payload.get("bars")
    if not isinstance(bars, list) or not bars:
        return None
    if _normalize_date(payload.get("through")) < through.isoformat():
        return None

    adjustment = str(payload.get("adjustment") or ADJUSTMENT_UNKNOWN)
    stored = str(payload.get("fingerprint") or "")
    # Only forward-adjusted series can be rebased; unadjusted ones never change.
    if adjustment == ADJUSTMENT_QFQ and stored:
        current = _adjustment_fingerprint(bars)
        if current and current != stored:
            _bump("rebasings")
            logger.info("stock daily cache rebased for %s, refetching", code)
            return None

    _LAST_HIT.update(
        {
            "source": str(payload.get("source") or ""),
            "adjustment": adjustment,
        }
    )
    return bars


def fetch_stock_daily(
    code: str,
    *,
    days: int = 120,
    as_of: Optional[str] = None,
    force_refresh: bool = False,
    market: Optional[str] = None,
) -> Dict[str, Any]:
    """Return one stock's daily bars, caching only the settled prefix."""
    normalized = str(code or "").strip().upper()
    if not normalized:
        return _fail("", "code is required", "")

    depth = _resolve_days(days)
    market_key = market or get_market_for_stock(normalized)
    through = _target_through(as_of, market_key)
    target = through.isoformat()
    use_cache = stock_daily_cache_enabled()

    if use_cache and not force_refresh:
        cached_bars = _cached_entry(normalized, depth, through)
        if cached_bars is not None:
            _bump("hits")
            _record_cached(normalized)
            return _result(
                normalized,
                cached_bars[-depth:],
                as_of=target,
                settled=True,
                cached=True,
                source=_LAST_HIT.get("source", ""),
                adjustment=_LAST_HIT.get("adjustment", ""),
            )
        _bump("misses")

    try:
        from src.services.screening.daily import fetch_daily_history

        frame = fetch_daily_history(normalized, lookback_days=depth, source=_resolve_source())
    except Exception as exc:  # noqa: BLE001 - degrade to an error payload
        _bump("failures")
        _record_error(f"{normalized}: {exc}")
        logger.warning("stock daily fetch failed for %s: %s", normalized, exc)
        return _fail(normalized, str(exc), target)

    _bump("fetches")
    bars = _frame_to_bars(frame)
    if not bars:
        _bump("failures")
        _record_error(f"{normalized}: no bars returned")
        return _fail(normalized, "no bars returned", target)

    # Which upstream actually served this frame, and therefore which adjustment
    # the prices carry. Without this the caller cannot tell a forward-adjusted
    # series from an unadjusted one, and mixing them silently corrupts every
    # derived indicator (MA, 5-day change, drawdown).
    bar_source = str(getattr(frame, "attrs", {}).get("daily_source") or "")
    adjustment = _adjustment_of(bar_source, frame)

    # The current session's bar may still be forming (or be a stale partial
    # row from a holiday): keep it out of the cache, but still return it.
    settled_date = last_settled_trade_date(market_key).isoformat()
    settled_bars = [bar for bar in bars if bar["date"] <= settled_date]
    has_partial_bar = len(settled_bars) != len(bars)

    if use_cache and settled_bars:
        DataCache.get_instance().set(
            _cache_key(normalized, depth, through),
            {
                "bars": settled_bars[-depth:],
                "through": settled_bars[-1]["date"],
                "source": bar_source,
                "adjustment": adjustment,
                # Used to bound the ex-dividend rebase check to fresh entries.
                "built_at": time.time(),
            },
            source="stock_daily",
            ttl_seconds=None,
        )
        _record_cached(normalized)

    return _result(
        normalized,
        bars[-depth:],
        as_of=target,
        settled=not has_partial_bar,
        cached=False,
        source=bar_source,
        adjustment=adjustment,
    )


def fetch_stock_daily_batch(
    codes: Sequence[str],
    *,
    days: int = 120,
    as_of: Optional[str] = None,
    market: Optional[str] = None,
    max_workers: int = 4,
) -> Dict[str, Any]:
    """Resolve many stocks with one cache pass and concurrent upstream misses."""
    normalized_codes: List[str] = []
    for raw in codes or []:
        code = str(raw or "").strip().upper()
        if code and code not in normalized_codes:
            normalized_codes.append(code)

    depth = _resolve_days(days)
    series: Dict[str, List[Dict[str, Any]]] = {}
    summaries: Dict[str, Dict[str, Any]] = {}
    errors: Dict[str, str] = {}

    if not normalized_codes:
        return {
            "ok": False,
            "as_of": "",
            "settled": False,
            "cached_count": 0,
            "fetched_count": 0,
            "series": series,
            "summaries": summaries,
            "errors": errors,
            "error": "codes is required",
        }

    targets = {
        code: _target_through(as_of, market or get_market_for_stock(code))
        for code in normalized_codes
    }
    use_cache = stock_daily_cache_enabled()

    misses: List[str] = []
    for code in normalized_codes:
        cached_bars = _cached_entry(code, depth, targets[code]) if use_cache else None
        if cached_bars is not None:
            series[code] = cached_bars[-depth:]
            _bump("hits")
            _record_cached(code)
        else:
            _bump("misses")
            misses.append(code)

    fetched_count = 0
    all_settled = True
    if misses:
        workers = max(1, min(int(max_workers or 1), len(misses)))
        if workers == 1:
            results = {
                code: fetch_stock_daily(code, days=depth, as_of=as_of, market=market)
                for code in misses
            }
        else:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="stock-daily") as pool:
                fetched = pool.map(
                    lambda code: fetch_stock_daily(code, days=depth, as_of=as_of, market=market),
                    misses,
                )
                results = dict(zip(misses, fetched))
        for code in misses:
            result = results.get(code) or {}
            if result.get("ok"):
                fetched_count += 1
                series[code] = result.get("bars") or []
                all_settled = all_settled and bool(result.get("settled"))
            else:
                all_settled = False
                errors[code] = str(result.get("error") or "upstream unavailable")

    for code, bars in series.items():
        summaries[code] = summarize_bars(bars)
    if errors:
        _record_error(f"batch errors: {','.join(sorted(errors))}")

    cached_count = len(normalized_codes) - len(misses)
    logger.info(
        "stock daily batch: cached=%d fetched=%d failed=%d",
        cached_count,
        fetched_count,
        len(errors),
    )
    return {
        "ok": bool(series),
        "as_of": (as_of or ""),
        "settled": all_settled,
        "cached_count": cached_count,
        "fetched_count": fetched_count,
        "series": series,
        "summaries": summaries,
        "errors": errors,
    }


# --------------------------------------------------------------------------
# board fallback: equal-weight aggregate of a board's member stocks
# --------------------------------------------------------------------------

# A board needs at least this many members with a bar on a given day before that
# day is emitted: fewer means a suspension gap, not a real index move.
MIN_AGGREGATE_CONSTITUENTS_PER_DAY = 5
# A board series shorter than this cannot feed the 5-day/10-day summaries.
MIN_AGGREGATE_BARS = 5
# Index base for the normalized price curve.
AGGREGATE_INDEX_BASE = 1000.0
# Upper bound on how many members one board may aggregate.
DEFAULT_MAX_CONSTITUENTS = 60
SOURCE_CONSTITUENT_AGGREGATE = "constituent_aggregate"


def _pct_change(close: Optional[float], previous: Optional[float]) -> Optional[float]:
    if close is None or previous is None or previous <= 0:
        return None
    return (close / previous - 1.0) * 100.0


def aggregate_board_history(
    board_name: str,
    constituents: Sequence[str],
    *,
    limit: int = 60,
    as_of: Optional[str] = None,
    max_constituents: int = DEFAULT_MAX_CONSTITUENTS,
) -> Optional[Dict[str, Any]]:
    """Build a board daily series by equal-weighting member stocks.

    Returns ``{bars, source: "constituent_aggregate", coverage, constituent_requests}``
    or ``None``.

    Why this exists: an Eastmoney board index is unavailable on some networks
    and the THS board tree only matches a fraction of the Shenwan industries, so
    the per-stock daily chain (which is reachable) is folded into a board series.
    The methodology mirrors :mod:`src.data_service.sector_aggregate`: equal
    weight, summed amount. Differences against the official board index are
    expected and must be disclosed by the caller.
    """
    try:
        codes: List[str] = []
        for raw in constituents or []:
            code = str(raw or "").strip().upper()
            if code and code not in codes:
                codes.append(code)
        if not codes:
            return None
        codes = codes[: max(int(max_constituents or 1), 1)]

        payload = fetch_stock_daily_batch(codes, days=limit, as_of=as_of)
        series = payload.get("series") or {}
        if not series:
            return None
        # ``fetched_count`` is exactly how many members had to hit the network;
        # the rest were served by the trade-date cache, which is what makes a
        # second call over the same board nearly free.
        constituent_requests = int(payload.get("fetched_count") or 0)

        # Per-stock, per-day state, keyed by ISO date.
        prices: Dict[str, Dict[str, Dict[str, float]]] = {}
        base_close: Dict[str, float] = {}
        day_changes: Dict[str, List[float]] = {}
        day_amounts: Dict[str, float] = {}
        day_volumes: Dict[str, float] = {}
        day_turnovers: Dict[str, List[float]] = {}
        for code, bars in series.items():
            previous_close: Optional[float] = None
            first_close: Optional[float] = None
            for bar in bars or []:
                bar_date = str(bar.get("date") or "").strip()[:10]
                close = _to_float(bar.get("close"))
                if not bar_date or close is None or close <= 0:
                    continue
                if first_close is None:
                    first_close = close
                    base_close[code] = first_close
                open_price = _to_float(bar.get("open"))
                high = _to_float(bar.get("high"))
                low = _to_float(bar.get("low"))
                prices.setdefault(bar_date, {})[code] = {
                    "open": close if open_price is None else open_price,
                    "high": close if high is None else high,
                    "low": close if low is None else low,
                    "close": close,
                }
                change = _pct_change(close, previous_close)
                if change is not None:
                    day_changes.setdefault(bar_date, []).append(change)
                previous_close = close

                amount = _to_float(bar.get("amount"))
                if amount is not None:
                    day_amounts[bar_date] = day_amounts.get(bar_date, 0.0) + amount
                volume = _to_float(bar.get("volume"))
                if volume is not None:
                    day_volumes[bar_date] = day_volumes.get(bar_date, 0.0) + volume
                turnover = _to_float(bar.get("turnover_pct"))
                if turnover is not None:
                    day_turnovers.setdefault(bar_date, []).append(turnover)

        def _normalized_mean(members: Dict[str, Dict[str, float]], field: str) -> Optional[float]:
            """Equal-weight mean of ``field``, each member re-based to the index base."""
            levels = [
                values[field] / base_close[code] * AGGREGATE_INDEX_BASE
                for code, values in members.items()
                if base_close.get(code) and values.get(field) is not None
            ]
            return sum(levels) / len(levels) if levels else None

        ordered_dates = sorted(prices)
        # The 5-name floor protects against suspension gaps, but a board whose
        # member list is itself smaller than that must still produce a series.
        required_members = min(MIN_AGGREGATE_CONSTITUENTS_PER_DAY, len(series))
        bars: List[Dict[str, Any]] = []
        previous_close_index: Optional[float] = None
        for bar_date in ordered_dates:
            members = prices.get(bar_date) or {}
            if len(members) < required_members:
                # Too few survivors is a suspension gap, not a board move.
                continue
            index_close = _normalized_mean(members, "close")
            if index_close is None:
                continue
            index_open = _normalized_mean(members, "open")
            index_high = _normalized_mean(members, "high")
            index_low = _normalized_mean(members, "low")
            changes = day_changes.get(bar_date) or []
            change_pct = round(sum(changes) / len(changes), 4) if changes else None
            turnovers = day_turnovers.get(bar_date) or []
            amplitude = (
                round((index_high - index_low) / previous_close_index * 100.0, 4)
                if previous_close_index and index_high is not None and index_low is not None
                else None
            )
            bars.append(
                {
                    "date": bar_date,
                    "open": None if index_open is None else round(index_open, 2),
                    "close": round(index_close, 2),
                    "high": None if index_high is None else round(index_high, 2),
                    "low": None if index_low is None else round(index_low, 2),
                    "volume": round(day_volumes.get(bar_date, 0.0), 2),
                    # None when no member reported turnover: a synthetic zero
                    # would understate the board instead of saying "unknown".
                    "amount": (
                        None if bar_date not in day_amounts
                        else round(day_amounts[bar_date], 2)
                    ),
                    "amplitude_pct": amplitude,
                    "change_pct": change_pct,
                    "change": (
                        None if change_pct is None or not previous_close_index
                        else round(index_close - previous_close_index, 2)
                    ),
                    "turnover_pct": (
                        round(sum(turnovers) / len(turnovers), 4) if turnovers else None
                    ),
                    "coverage": len(members),
                }
            )
            previous_close_index = index_close

        if len(bars) < MIN_AGGREGATE_BARS:
            return None
        return {
            "bars": bars[-max(int(limit), MIN_AGGREGATE_BARS):],
            "source": SOURCE_CONSTITUENT_AGGREGATE,
            "name": str(board_name or "").strip(),
            "coverage": int(bars[-1].get("coverage") or 0),
            "constituent_requests": constituent_requests,
        }
    except Exception as exc:  # noqa: BLE001 - a fallback must never raise
        logger.warning(
            "board constituent aggregate failed for %s: %s", str(board_name or "").strip(), exc
        )
        return None


__all__ = [
    "AGGREGATE_INDEX_BASE",
    "DEFAULT_MAX_CONSTITUENTS",
    "DEFAULT_STOCK_DAILY_DAYS",
    "MIN_AGGREGATE_BARS",
    "MIN_AGGREGATE_CONSTITUENTS_PER_DAY",
    "SOURCE_CONSTITUENT_AGGREGATE",
    "aggregate_board_history",
    "fetch_stock_daily",
    "fetch_stock_daily_batch",
    "get_stock_daily_cache_stats",
    "stock_daily_cache_enabled",
]

