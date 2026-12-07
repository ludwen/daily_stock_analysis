# -*- coding: utf-8 -*-
"""Board daily K-line with trade-date aware caching.

Caching rule (product requirement):

- A **settled** trade date (any date up to and including
  ``effective_daily_bar_date``) is immutable and is cached indefinitely; once
  stored it is never fetched again.
- The **current** session is always refetched. An intraday bar is partial and
  must never be persisted, otherwise the history table would freeze a
  half-formed day.

"Settled" is decided by :func:`src.core.trading_calendar.build_market_phase_context`
(``effective_daily_bar_date``), not by naive natural-day arithmetic, so exchange
holidays are handled correctly.

Timeout budget, because one board list can hold ~500 symbols:

- a single upstream socket timeout is ``DIRECT_TIMEOUT_SECONDS`` (8s). Eastmoney's
  ``push2his`` host is unreachable from some networks and containers: the TCP
  connection and TLS handshake succeed, then the peer returns an empty reply.
  A long timeout therefore buys nothing and only delays the fallback;
- the proxy hop is capped at ``PROXY_TIMEOUT_SECONDS`` (12s). The shared push2
  proxy only serves ``clist``; its ``kline`` path stalls until the client
  disconnects, so this must not use the cold-start allowance meant for quotes;
- one batch call is capped at ``DEFAULT_BATCH_TIMEOUT_SECONDS`` (25s) and every
  in-flight request is clamped to the remaining budget, so a dead upstream can
  never multiply a per-request timeout into tens of minutes.

When Eastmoney fails for ``EASTMONEY_FAILURE_STREAK`` boards in a row the batch
trips a circuit breaker and serves the rest from the THS industry index
(``akshare.stock_board_industry_index_ths``), which is reachable in these
environments and returns the same OHLC shape.

Boards that fail or fall outside the budget are reported in ``errors`` as
``eastmoney_unreachable`` with ``degraded=True``, letting the strategy center
fall back to today's quote only.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import date, datetime, time as time_of_day, timedelta
from statistics import stdev
from typing import Any, Dict, List, Optional, Sequence

from src.core.trading_calendar import (
    MarketPhase,
    MarketPhaseContext,
    build_market_phase_context,
)
from src.data_service.cache import DataCache
from src.data_service.contracts import DataKey, DataType

logger = logging.getLogger(__name__)

# Single upstream socket timeout. Kept short on purpose: Eastmoney's kline host
# is unreachable from some networks/containers (connection accepted, then the
# TLS peer returns an empty reply), so a long timeout only burns the batch
# budget before the THS fallback can run.
DIRECT_TIMEOUT_SECONDS = 8.0
# Proxy hop. The shared push2 proxy only serves ``clist``; its ``kline`` path
# stalls until the client gives up, so this is deliberately far below the cold
# start allowance used for board quotes.
PROXY_TIMEOUT_SECONDS = 12.0
# Wall-clock ceiling for one batch call: covers the Eastmoney attempt plus the
# THS fallback and still bounds the whole call, so a dead upstream cannot
# multiply 500 boards x timeout.
DEFAULT_BATCH_TIMEOUT_SECONDS = 25.0
# Upstream failures are reported with this code instead of an empty string.
ERROR_UPSTREAM_UNREACHABLE = "eastmoney_unreachable"
# Both the Eastmoney series and the THS fallback failed for one board.
ERROR_ALL_SOURCES_UNREACHABLE = "all_sources_unreachable"
# Source labels surfaced to callers so the UI can disclose the index basis.
SOURCE_EASTMONEY = "eastmoney"
SOURCE_THS = "ths"
# Third level: no board index available, so the series is folded from members.
SOURCE_CONSTITUENT_AGGREGATE = "constituent_aggregate"
# Human-readable basis note, so the UI never presents an aggregate as an index.
SOURCE_NOTES: Dict[str, str] = {
    SOURCE_CONSTITUENT_AGGREGATE: "板块历史由成分股等权聚合，与东财板块指数存在偏差",
}
# Adjustment basis per source. Eastmoney is queried with ``fqt=1`` (forward
# adjusted); THS industry indices are price indices without adjustment, and the
# aggregate is folded from member bars carrying whatever basis those bars had.
SOURCE_ADJUSTMENT: Dict[str, str] = {
    SOURCE_EASTMONEY: "qfq",
    SOURCE_THS: "none",
    SOURCE_CONSTITUENT_AGGREGATE: "qfq",
}
# Eastmoney circuit breaker: after this many consecutive board failures the
# batch switches to THS and skips Eastmoney entirely for the cooldown window,
# instead of paying 8+12s per board over a 500-board list.
EASTMONEY_FAILURE_STREAK = 2
EASTMONEY_COOLDOWN_SECONDS = 300.0
# THS breaker is independent: a THS miss is usually just a name mismatch (only
# ~5% of Shenwan level-3 industries have a THS counterpart), so it must trip
# fast and stop costing a serialized 0.3-1.6s call per board.
THS_FAILURE_STREAK = 3
THS_COOLDOWN_SECONDS = 300.0
# Default fan-out for batch upstream misses; board series are I/O bound and the
# THS fallback serializes internally, so extra workers only help the Eastmoney
# path while keeping the whole batch inside the budget.
DEFAULT_BATCH_MAX_WORKERS = 8
# Default lookback depth; BOARD_DAILY_CACHE_LIMIT overrides it.
DEFAULT_BOARD_DAILY_LIMIT = 120
# Configured depth floor: fewer bars cannot drive the strategy center's MA20.
MIN_CONFIGURED_LIMIT = 20
MAX_BOARD_DAILY_LIMIT = 500
# Upper bound for the diagnostic subject registry (boards never exceed ~500).
_MAX_TRACKED_SUBJECTS = 2000

_SECID_PREFIX = "90."
_KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
_UT = "8fa82fefe8754e2f9f6b563017f916f"
_FIELDS1 = "f1,f2,f3,f4,f5,f6"
_FIELDS2 = "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
_BAR_KEYS = (
    "date",
    "open",
    "close",
    "high",
    "low",
    "volume",
    "amount",
    "amplitude_pct",
    "change_pct",
    "change",
    "turnover_pct",
)

_STATS_LOCK = threading.Lock()
_STATS: Dict[str, Any] = {
    "hits": 0,
    "misses": 0,
    "fetches": 0,
    "failures": 0,
    "last_error": "",
}
_CACHED_SUBJECTS: set[str] = set()
# Process-wide Eastmoney health memory for the batched fallback decision.
_HEALTH_LOCK = threading.Lock()
_eastmoney_healthy = True
_eastmoney_failure_streak = 0
_eastmoney_cooldown_until = 0.0
# THS health is tracked separately: its failures are usually name mismatches and
# must not be confused with Eastmoney being down.
_ths_healthy = True
_ths_failure_streak = 0
_ths_cooldown_until = 0.0


# --------------------------------------------------------------------------
# environment switches
# --------------------------------------------------------------------------


def env_flag(name: str, default: bool = True) -> bool:
    """Read a boolean environment switch; unset or blank means ``default``."""
    raw = os.getenv(name)
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() not in ("false", "0", "no", "off", "disabled")


def board_daily_cache_enabled() -> bool:
    """Whether board daily bars may be read from / written to the local cache."""
    return env_flag("BOARD_DAILY_CACHE_ENABLED", True)


def _configured_limit() -> int:
    raw = os.getenv("BOARD_DAILY_CACHE_LIMIT")
    if raw is None or str(raw).strip() == "":
        return DEFAULT_BOARD_DAILY_LIMIT
    try:
        value = int(float(str(raw).strip()))
    except (TypeError, ValueError):
        logger.warning("invalid BOARD_DAILY_CACHE_LIMIT=%r, using default", raw)
        return DEFAULT_BOARD_DAILY_LIMIT
    return max(MIN_CONFIGURED_LIMIT, min(value, MAX_BOARD_DAILY_LIMIT))


def _resolve_limit(limit: Optional[int]) -> int:
    """Resolve the lookback depth for one request.

    ``BOARD_DAILY_CACHE_LIMIT`` replaces the built-in default, so callers that
    rely on the signature default (the strategy center and the batch helper)
    still honour the configured depth.
    """
    try:
        value = int(limit) if limit is not None else 0
    except (TypeError, ValueError):
        value = 0
    configured = _configured_limit()
    if value <= 0 or value == DEFAULT_BOARD_DAILY_LIMIT:
        return configured
    return max(1, min(value, MAX_BOARD_DAILY_LIMIT))


# --------------------------------------------------------------------------
# trade-date helpers
# --------------------------------------------------------------------------


def _phase_context(market: str, today: Optional[date] = None) -> MarketPhaseContext:
    """Build the market phase context used to decide "settled".

    When ``today`` is given the context is evaluated at that day's midnight, so
    the answer only depends on the trading calendar and never on the wall clock.
    """
    current_time = datetime.combine(today, time_of_day(0, 0)) if today is not None else None
    return build_market_phase_context(market=market, current_time=current_time)


def _previous_weekday(base: date) -> date:
    candidate = base - timedelta(days=1)
    while candidate.weekday() >= 5:
        candidate -= timedelta(days=1)
    return candidate


def last_settled_trade_date(market: str = "cn", today: Optional[date] = None) -> date:
    """Most recent trade date whose daily bar is final.

    Uses ``effective_daily_bar_date`` from the trading calendar, which already
    accounts for weekends, holidays and the current session's close.
    """
    try:
        context = _phase_context(market, today)
    except Exception as exc:  # noqa: BLE001 - calendar must never break a read
        logger.warning("market phase context unavailable for %s: %s", market, exc)
        return _previous_weekday(today or date.today())
    if context.phase is MarketPhase.UNKNOWN:
        # Calendar missing or market unknown: never treat the current day as
        # settled, otherwise a partial bar could be persisted.
        return _previous_weekday(today or date.today())
    return context.effective_daily_bar_date


def _parse_trade_date(value: Any) -> Optional[date]:
    text = str(value or "").strip()[:10]
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def is_settled(trade_date: str, market: str = "cn", today: Optional[date] = None) -> bool:
    """Whether ``trade_date`` (``YYYY-MM-DD``) already has a final daily bar."""
    parsed = _parse_trade_date(trade_date)
    if parsed is None:
        return False
    try:
        return parsed <= last_settled_trade_date(market, today)
    except Exception as exc:  # noqa: BLE001 - fail closed: refetch instead
        logger.warning("settled check failed for %s: %s", trade_date, exc)
        return False


# --------------------------------------------------------------------------
# bars & summary
# --------------------------------------------------------------------------


def _as_float(value: Any) -> Optional[float]:
    try:
        if value is None or value == "-" or value == "":
            return None
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if parsed != parsed:  # NaN
        return None
    return parsed


def _bar_date(bar: Dict[str, Any]) -> str:
    return str((bar or {}).get("date") or "").strip()[:10]


def _safe_round(value: Optional[float]) -> Optional[float]:
    return None if value is None else round(float(value), 2)


def _change_pct_series(ordered: List[Dict[str, Any]]) -> List[Optional[float]]:
    """Per-bar change percent, falling back to close-to-close when absent."""
    changes: List[Optional[float]] = []
    previous_close: Optional[float] = None
    for bar in ordered:
        change = _as_float(bar.get("change_pct"))
        close = _as_float(bar.get("close"))
        if change is None and close is not None and previous_close:
            change = (close / previous_close - 1.0) * 100.0
        changes.append(change)
        if close is not None:
            previous_close = close
    return changes


def summarize_bars(bars: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Compact multi-horizon metrics for one daily-bar series."""
    summary: Dict[str, Any] = {
        "chg_5d": None,
        "chg_10d": None,
        "rise_days_5d": None,
        "amount_ma5": None,
        "turnover_ma5": None,
        "volatility_5d": None,
        "bars_count": 0,
        "last_date": None,
    }
    ordered = sorted(
        [bar for bar in (bars or []) if isinstance(bar, dict) and _bar_date(bar)],
        key=_bar_date,
    )
    if not ordered:
        return summary

    summary["bars_count"] = len(ordered)
    summary["last_date"] = _bar_date(ordered[-1])

    closes = [_as_float(bar.get("close")) for bar in ordered]

    def _window_change(window: int) -> Optional[float]:
        if len(closes) < window:
            return None
        start = closes[-window]
        end = closes[-1]
        if not start or end is None:
            return None
        return _safe_round((end / start - 1.0) * 100.0)

    summary["chg_5d"] = _window_change(5)
    summary["chg_10d"] = _window_change(10)

    recent = ordered[-5:]
    changes = [value for value in _change_pct_series(recent) if value is not None]
    if changes:
        summary["rise_days_5d"] = sum(1 for value in changes if value > 0)

    amounts = [value for value in (_as_float(bar.get("amount")) for bar in recent) if value is not None]
    if amounts:
        summary["amount_ma5"] = _safe_round(sum(amounts) / len(amounts))

    turnovers = [
        value for value in (_as_float(bar.get("turnover_pct")) for bar in recent) if value is not None
    ]
    if turnovers:
        summary["turnover_ma5"] = _safe_round(sum(turnovers) / len(turnovers))

    if len(changes) >= 2:
        summary["volatility_5d"] = _safe_round(stdev(changes))

    return summary


# --------------------------------------------------------------------------
# upstream
# --------------------------------------------------------------------------


def _parse_bars(payload: dict) -> List[Dict[str, Any]]:
    data = payload.get("data") or {}
    rows: List[Dict[str, Any]] = []
    for line in data.get("klines") or []:
        parts = str(line).split(",")
        if len(parts) < len(_BAR_KEYS):
            continue
        bar: Dict[str, Any] = {}
        for key, raw in zip(_BAR_KEYS, parts):
            bar[key] = raw if key == "date" else _as_float(raw)
        rows.append(bar)
    rows.sort(key=_bar_date)
    return rows


def _request_kline(
    bk_code: str,
    end_date: str,
    limit: int,
    timeout_cap: Optional[float] = None,
) -> Optional[dict]:
    """Fetch board kline directly, falling back to the configured proxy.

    ``timeout_cap`` shortens both hops to whatever is left of a batch budget, so
    work started near the deadline cannot keep a socket open after it.
    """
    import requests

    def _budget(default: float) -> float:
        if timeout_cap is None:
            return default
        return max(0.5, min(default, float(timeout_cap)))

    headers = {
        "User-Agent": "Mozilla/5.0",
        "Referer": "https://quote.eastmoney.com/",
    }
    params = {
        "secid": f"{_SECID_PREFIX}{bk_code}",
        "klt": "101",
        "fqt": "1",
        "lmt": str(max(int(limit), 1)),
        "end": end_date,
        "fields1": _FIELDS1,
        "fields2": _FIELDS2,
        "ut": _UT,
    }
    try:
        response = requests.get(
            _KLINE_URL, params=params, headers=headers, timeout=_budget(DIRECT_TIMEOUT_SECONDS)
        )
        response.raise_for_status()
        return response.json()
    except Exception as exc:  # noqa: BLE001 - try the proxy path
        direct_error = exc

    proxy_base = (os.getenv("DYNAMIC_THEME_PROXY") or "").strip().rstrip("/")
    if not proxy_base:
        logger.warning("board kline %s failed: %s", bk_code, direct_error)
        return None
    try:
        path = _KLINE_URL.split("push2his.eastmoney.com", 1)[-1]
        proxied = requests.get(
            f"{proxy_base}{path}",
            params=params,
            headers=headers,
            timeout=_budget(PROXY_TIMEOUT_SECONDS),
        )
        proxied.raise_for_status()
        return proxied.json()
    except Exception as exc:  # noqa: BLE001 - degrade to no data
        logger.warning("board kline %s failed: direct=%s proxy=%s", bk_code, direct_error, exc)
        return None


def eastmoney_available() -> bool:
    """Whether Eastmoney should still be attempted in this process.

    Trips open after ``EASTMONEY_FAILURE_STREAK`` consecutive board failures and
    stays open for ``EASTMONEY_COOLDOWN_SECONDS``; then one probe is allowed and
    a success closes it again.
    """
    with _HEALTH_LOCK:
        if _eastmoney_healthy:
            return True
        return time.monotonic() >= _eastmoney_cooldown_until


def _mark_eastmoney_success() -> None:
    global _eastmoney_healthy, _eastmoney_failure_streak, _eastmoney_cooldown_until
    with _HEALTH_LOCK:
        was_open = not _eastmoney_healthy
        _eastmoney_healthy = True
        _eastmoney_failure_streak = 0
        _eastmoney_cooldown_until = 0.0
    if was_open:
        logger.info("eastmoney board kline recovered, breaker closed")


def _mark_eastmoney_failure() -> None:
    global _eastmoney_healthy, _eastmoney_failure_streak, _eastmoney_cooldown_until
    with _HEALTH_LOCK:
        _eastmoney_failure_streak += 1
        if _eastmoney_healthy and _eastmoney_failure_streak >= EASTMONEY_FAILURE_STREAK:
            _eastmoney_healthy = False
            _eastmoney_cooldown_until = time.monotonic() + EASTMONEY_COOLDOWN_SECONDS
            logger.info(
                "eastmoney board kline breaker open for %ss after %d failures",
                int(EASTMONEY_COOLDOWN_SECONDS),
                _eastmoney_failure_streak,
            )


def reset_eastmoney_health() -> None:
    """Reset the breaker; tests and manual retries use this."""
    global _eastmoney_healthy, _eastmoney_failure_streak, _eastmoney_cooldown_until
    with _HEALTH_LOCK:
        _eastmoney_healthy = True
        _eastmoney_failure_streak = 0
        _eastmoney_cooldown_until = 0.0


def ths_available() -> bool:
    """Whether the THS board index should still be attempted in this process."""
    with _HEALTH_LOCK:
        if _ths_healthy:
            return True
        return time.monotonic() >= _ths_cooldown_until


def _mark_ths_success() -> None:
    global _ths_healthy, _ths_failure_streak, _ths_cooldown_until
    with _HEALTH_LOCK:
        was_open = not _ths_healthy
        _ths_healthy = True
        _ths_failure_streak = 0
        _ths_cooldown_until = 0.0
    if was_open:
        logger.info("ths board index recovered, breaker closed")


def _mark_ths_failure() -> None:
    global _ths_healthy, _ths_failure_streak, _ths_cooldown_until
    with _HEALTH_LOCK:
        _ths_failure_streak += 1
        if _ths_healthy and _ths_failure_streak >= THS_FAILURE_STREAK:
            _ths_healthy = False
            _ths_cooldown_until = time.monotonic() + THS_COOLDOWN_SECONDS
            logger.info(
                "ths board index breaker open for %ss after %d failures",
                int(THS_COOLDOWN_SECONDS),
                _ths_failure_streak,
            )


def reset_ths_health() -> None:
    """Reset the THS breaker; tests and manual retries use this."""
    global _ths_healthy, _ths_failure_streak, _ths_cooldown_until
    with _HEALTH_LOCK:
        _ths_healthy = True
        _ths_failure_streak = 0
        _ths_cooldown_until = 0.0


def reset_health() -> None:
    """Reset every breaker (Eastmoney and THS)."""
    reset_eastmoney_health()
    reset_ths_health()


# --------------------------------------------------------------------------
# THS fallback
# --------------------------------------------------------------------------


# THS/aKShare board index goes through py_mini_racer, whose native JS engine is
# not thread-safe: concurrent calls crash the interpreter. All THS requests are
# therefore serialized; they are ~0.3-1.6s each, so a batch stays within budget.
_THS_LOCK = threading.Lock()


def _ths_window(as_of: Optional[str], limit: int) -> tuple[str, str]:
    """Start/end dates (``YYYYMMDD``) covering ``limit`` sessions plus slack."""
    end = date.fromisoformat(as_of) if as_of else date.today()
    # ~1.6 calendar days per trading day, plus holiday slack.
    start = end - timedelta(days=max(int(limit) * 2, 60))
    return start.strftime("%Y%m%d"), end.strftime("%Y%m%d")


def _ths_frame_to_bars(frame: Any) -> List[Dict[str, Any]]:
    """Map the THS Chinese columns onto the Eastmoney bar schema."""
    if frame is None or getattr(frame, "empty", True):
        return []
    columns = {str(column).strip(): column for column in frame.columns}
    if "日期" not in columns or "收盘价" not in columns:
        logger.warning("THS board index missing expected columns: %s", list(frame.columns))
        return []

    rows: List[Dict[str, Any]] = []
    previous_close: Optional[float] = None
    for _, row in frame.iterrows():
        close = _as_float(row.get(columns["收盘价"]))
        if close is None:
            continue
        bar_date = _normalize_ths_date(row.get(columns["日期"]))
        if not bar_date:
            continue
        high = _as_float(row.get(columns.get("最高价"))) if "最高价" in columns else None
        low = _as_float(row.get(columns.get("最低价"))) if "最低价" in columns else None
        change = None if previous_close is None else close - previous_close
        change_pct = None if not previous_close else round((close / previous_close - 1.0) * 100.0, 4)
        amplitude = (
            round((high - low) / previous_close * 100.0, 4)
            if previous_close and high is not None and low is not None
            else None
        )
        rows.append(
            {
                "date": bar_date,
                "open": _as_float(row.get(columns.get("开盘价"))) if "开盘价" in columns else None,
                "close": close,
                "high": high,
                "low": low,
                "volume": _as_float(row.get(columns.get("成交量"))) if "成交量" in columns else None,
                "amount": _as_float(row.get(columns.get("成交额"))) if "成交额" in columns else None,
                "amplitude_pct": amplitude,
                "change_pct": change_pct,
                "change": None if change is None else round(change, 4),
                # THS exposes no turnover ratio for a board index.
                "turnover_pct": None,
            }
        )
        previous_close = close
    rows.sort(key=_bar_date)
    return rows


def _normalize_ths_date(value: Any) -> str:
    """Render a THS date cell (``date`` / ``YYYYMMDD``) as ``YYYY-MM-DD``."""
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


def _request_kline_ths(
    board_name: str, limit: int, *, as_of: Optional[str] = None
) -> Optional[List[Dict[str, Any]]]:
    """Board daily bars from THS via akshare, used when Eastmoney is unreachable.

    THS returns a board *index* with a different base and weighting than the
    Eastmoney board index, so a series must never mix the two sources. Relative
    measures (``chg_5d`` / ``chg_10d``) stay comparable across sources.

    Never raises: any upstream/parse problem returns ``None``.
    """
    name = str(board_name or "").strip()
    if not name:
        return None
    start_date, end_date = _ths_window(as_of, limit)
    try:
        import akshare as ak

        # Serialized: py_mini_racer's native engine crashes under concurrency.
        with _THS_LOCK:
            frame = ak.stock_board_industry_index_ths(
                symbol=name, start_date=start_date, end_date=end_date
            )
    except Exception as exc:  # noqa: BLE001 - fallback must never raise
        logger.warning("THS board index %s failed: %s", name, exc)
        return None

    bars = _ths_frame_to_bars(frame)
    if not bars:
        return None
    return bars[-max(int(limit), 1):]


# --------------------------------------------------------------------------
# stats
# --------------------------------------------------------------------------


def _bump(counter: str, amount: int = 1) -> None:
    with _STATS_LOCK:
        _STATS[counter] = int(_STATS.get(counter) or 0) + amount


def _record_error(message: str) -> None:
    with _STATS_LOCK:
        _STATS["last_error"] = str(message or "")


def _record_cached(subject: str) -> None:
    with _STATS_LOCK:
        _CACHED_SUBJECTS.add(subject)
        if len(_CACHED_SUBJECTS) > _MAX_TRACKED_SUBJECTS:
            _CACHED_SUBJECTS.clear()
            _CACHED_SUBJECTS.add(subject)


def get_board_daily_cache_stats() -> Dict[str, Any]:
    """In-process counters for the board daily cache (diagnostics only)."""
    with _STATS_LOCK:
        counters = {key: value for key, value in _STATS.items()}
        cached_series = len(_CACHED_SUBJECTS)
    return {
        "enabled": board_daily_cache_enabled(),
        "default_limit": _configured_limit(),
        "settled_through": last_settled_trade_date("cn").isoformat(),
        "cached_series": cached_series,
        **counters,
    }


def _cached_bars(entry: Any) -> List[Dict[str, Any]]:
    payload = getattr(entry, "payload", None)
    if not isinstance(payload, dict):
        return []
    bars = payload.get("bars")
    return bars if isinstance(bars, list) else []


def _cache_key(bk_code: str, target: str, limit: int) -> DataKey:
    return DataKey.build(DataType.BOARD_DAILY_K, bk_code, {"as_of": target, "limit": limit})


def _build_result(
    bk_code: str,
    bars: List[Dict[str, Any]],
    *,
    name: str,
    target: str,
    settled: bool,
    cached: bool,
    source: str,
    source_chain: Sequence[str],
    coverage: Optional[int] = None,
    constituent_requests: int = 0,
) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "ok": bool(bars),
        "bk_code": bk_code,
        "name": name,
        "as_of": target,
        "settled": settled,
        "cached": cached,
        "source": source,
        "source_chain": list(source_chain),
        "source_note": SOURCE_NOTES.get(source, ""),
        "adjustment": SOURCE_ADJUSTMENT.get(source, "unknown"),
        "bars": bars,
        "count": len(bars),
        "summary": summarize_bars(bars),
    }
    if coverage is not None:
        result["coverage"] = coverage
    if constituent_requests:
        result["constituent_requests"] = constituent_requests
    return result


def _aggregate_series(
    board_name: str,
    constituents: Sequence[str],
    limit: int,
    as_of: Optional[str],
) -> Optional[Dict[str, Any]]:
    """Third fallback: equal-weight the board's member stocks.

    Imported lazily: ``stock_history`` imports this module for
    ``summarize_bars``/trade-date helpers, so a module-level import would cycle.
    """
    if not constituents:
        return None
    from src.data_service.stock_history import aggregate_board_history

    return aggregate_board_history(
        str(board_name or "").strip(), constituents, limit=limit, as_of=as_of
    )


def fetch_board_daily(
    bk_code: str,
    *,
    limit: int = 120,
    as_of: Optional[str] = None,
    force_refresh: bool = False,
    market: str = "cn",
    board_name: Optional[str] = None,
    constituents: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Return board daily bars, using the cache for settled dates only.

    Fallback chain, each level only attempted when the previous one produced
    nothing: **Eastmoney board kline -> THS board index (needs
    ``board_name``) -> equal-weight constituent aggregate (needs
    ``constituents``)**. The result reports which level answered via
    ``source``/``source_chain``, and ``source_note`` explains the basis so a
    synthetic series is never presented as an official board index.
    """
    bk = str(bk_code or "").strip().upper()
    if not bk:
        return {
            "ok": False,
            "bk_code": "",
            "name": "",
            "as_of": "",
            "settled": False,
            "cached": False,
            "source": "",
            "source_chain": [],
            "source_note": "",
            "bars": [],
            "count": 0,
            "summary": summarize_bars([]),
            "error": "bk_code is required",
        }

    requested = _resolve_limit(limit)
    target = str(as_of or last_settled_trade_date(market).isoformat()).strip()
    settled = is_settled(target, market)
    use_cache = board_daily_cache_enabled()
    key = _cache_key(bk, target, requested)
    member_codes = [str(code or "").strip().upper() for code in (constituents or []) if str(code or "").strip()]
    chain: List[str] = [SOURCE_EASTMONEY]
    if str(board_name or "").strip():
        chain.append(SOURCE_THS)
    if member_codes:
        chain.append(SOURCE_CONSTITUENT_AGGREGATE)

    # A settled date is immutable: a cache hit ends the request without any
    # network call, which is the whole point of this module.
    if settled and use_cache and not force_refresh:
        entry = DataCache.get_instance().get(key)
        bars = _cached_bars(entry)
        if bars:
            _bump("hits")
            _record_cached(bk)
            payload = entry.payload or {}
            source = str(payload.get("source") or SOURCE_EASTMONEY)
            resolved_chain = chain[: max(chain.index(source) + 1, 1)] if source in chain else [source]
            return _build_result(
                bk,
                bars,
                name=str(payload.get("name") or ""),
                target=target,
                settled=True,
                cached=True,
                source=source,
                source_chain=resolved_chain,
            )
        _bump("misses")

    bars: List[Dict[str, Any]] = []
    name = ""
    source = ""
    coverage: Optional[int] = None
    constituent_requests = 0

    if eastmoney_available():
        _bump("fetches")
        payload = _request_kline(bk, target.replace("-", ""), requested)
        if payload is None:
            _mark_eastmoney_failure()
            _bump("failures")
        else:
            _mark_eastmoney_success()
            bars = _parse_bars(payload)
            name = str((payload.get("data") or {}).get("name") or "")
            if bars:
                source = SOURCE_EASTMONEY

    if not bars and str(board_name or "").strip() and ths_available():
        ths_bars = _request_kline_ths(str(board_name), requested, as_of=target)
        if ths_bars:
            _mark_ths_success()
            bars = ths_bars
            name = str(board_name).strip()
            source = SOURCE_THS
        else:
            _mark_ths_failure()

    if not bars and member_codes:
        aggregated = _aggregate_series(str(board_name or ""), member_codes, requested, target)
        if aggregated and aggregated.get("bars"):
            bars = aggregated["bars"]
            name = str(aggregated.get("name") or board_name or "").strip()
            source = SOURCE_CONSTITUENT_AGGREGATE
            coverage = int(aggregated.get("coverage") or 0)
            constituent_requests = int(aggregated.get("constituent_requests") or 0)

    if not bars:
        error = ERROR_ALL_SOURCES_UNREACHABLE if len(chain) > 1 else ERROR_UPSTREAM_UNREACHABLE
        _record_error(f"{bk}: {error}")
        return {
            "ok": False,
            "bk_code": bk,
            "name": "",
            "as_of": target,
            "settled": settled,
            "cached": False,
            "source": "",
            "source_chain": chain,
            "source_note": "",
            "bars": [],
            "count": 0,
            "summary": summarize_bars([]),
            "error": error,
        }

    result = _build_result(
        bk, bars, name=name, target=target, settled=settled, cached=False,
        source=source, source_chain=chain,
        coverage=coverage, constituent_requests=constituent_requests,
    )

    # Persist only settled data: an intraday bar must never enter the cache,
    # and a settled bar never changes once written. The key is source-agnostic
    # so one trade date never splits into two entries; the payload records which
    # source produced it.
    if settled and use_cache:
        DataCache.get_instance().set(
            key,
            {"bars": bars, "name": name, "as_of": target, "source": source},
            source=source,
            ttl_seconds=None,
        )
        _record_cached(bk)
    return result


def _fetch_one(
    kb_code: str,
    target: str,
    limit: int,
    timeout_cap: Optional[float] = None,
    board_name: Optional[str] = None,
    constituents: Optional[Sequence[str]] = None,
) -> Optional[Dict[str, Any]]:
    """Resolve one board: Eastmoney, then THS, then member aggregate."""
    if eastmoney_available():
        payload = _request_kline(kb_code, target.replace("-", ""), limit, timeout_cap)
        if payload is not None:
            bars = _parse_bars(payload)
            if bars:
                _mark_eastmoney_success()
                return {
                    "bars": bars,
                    "name": str((payload.get("data") or {}).get("name") or ""),
                    "source": SOURCE_EASTMONEY,
                }
        _mark_eastmoney_failure()

    if str(board_name or "").strip() and ths_available():
        ths_bars = _request_kline_ths(str(board_name), limit, as_of=target)
        if ths_bars:
            _mark_ths_success()
            return {"bars": ths_bars, "name": str(board_name).strip(), "source": SOURCE_THS}
        _mark_ths_failure()

    if constituents:
        aggregated = _aggregate_series(str(board_name or ""), constituents, limit, target)
        if aggregated and aggregated.get("bars"):
            return {
                "bars": aggregated["bars"],
                "name": str(aggregated.get("name") or board_name or "").strip(),
                "source": SOURCE_CONSTITUENT_AGGREGATE,
                "coverage": int(aggregated.get("coverage") or 0),
                "constituent_requests": int(aggregated.get("constituent_requests") or 0),
            }
    return None


def _fetch_many(
    codes: Sequence[str],
    target: str,
    limit: int,
    max_workers: int,
    deadline: float,
    board_names: Optional[Dict[str, str]] = None,
    board_constituents: Optional[Dict[str, Sequence[str]]] = None,
) -> tuple[Dict[str, Optional[Dict[str, Any]]], List[str]]:
    """Fetch ``codes`` concurrently without ever running past ``deadline``.

    Returns ``(results, skipped)``: ``results[bk] is None`` means every source
    failed for that board, ``bk in skipped`` means the budget ran out before the
    request was even attempted.
    """
    results: Dict[str, Optional[Dict[str, Any]]] = {}
    if not codes:
        return results, []

    names = {str(k).upper(): v for k, v in (board_names or {}).items() if v}
    members = {
        str(k).upper(): list(v)
        for k, v in (board_constituents or {}).items()
        if v
    }
    workers = max(1, min(int(max_workers or 1), len(codes)))
    _bump("fetches", len(codes))

    def _run(bk: str) -> Optional[Dict[str, Any]]:
        return _fetch_one(
            bk,
            target,
            limit,
            deadline - time.monotonic(),
            names.get(bk),
            members.get(bk),
        )

    if workers == 1:
        for bk in codes:
            if time.monotonic() >= deadline:
                break
            results[bk] = _run(bk)
    else:
        queue = list(codes)
        pending: Dict[Any, str] = {}
        pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="board-daily")
        try:
            while queue and len(pending) < workers and time.monotonic() < deadline:
                bk = queue.pop(0)
                pending[pool.submit(_run, bk)] = bk

            while pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                done, _ = wait(list(pending), timeout=remaining, return_when=FIRST_COMPLETED)
                if not done:
                    break
                for future in done:
                    bk = pending.pop(future)
                    try:
                        results[bk] = future.result()
                    except Exception as exc:  # noqa: BLE001 - one board failing is fine
                        logger.warning("board daily fetch failed for %s: %s", bk, exc)
                        results[bk] = None
                    while queue and len(pending) < workers and time.monotonic() < deadline:
                        nxt = queue.pop(0)
                        pending[pool.submit(_run, nxt)] = nxt
        finally:
            # Never wait for in-flight requests: the whole point of the budget
            # is that the caller gets an answer in bounded time. Queued work is
            # reported as skipped; work already running holds a socket that
            # ``timeout_cap`` has clamped to the remaining budget.
            for future in pending:
                future.cancel()
            pool.shutdown(wait=False, cancel_futures=True)

    skipped = [bk for bk in codes if bk not in results]
    return results, skipped


def fetch_board_daily_batch(
    bk_codes: Sequence[str],
    *,
    limit: int = 120,
    as_of: Optional[str] = None,
    market: str = "cn",
    max_workers: int = DEFAULT_BATCH_MAX_WORKERS,
    total_budget_seconds: float = DEFAULT_BATCH_TIMEOUT_SECONDS,
    board_names: Optional[Dict[str, str]] = None,
    board_constituents: Optional[Dict[str, Sequence[str]]] = None,
) -> Dict[str, Any]:
    """Resolve many boards with one cache scan and budget-capped concurrency.

    ``board_names`` maps ``BK code -> THS board name`` and
    ``board_constituents`` maps ``BK code -> member stock codes``; each is only
    consulted after the level before it produced nothing, so a healthy
    Eastmoney path keeps its own index basis. When sources mix within one
    response the payload sets ``mixed_sources=True`` and ``source_note``
    describes the synthetic basis, so the caller can disclose it.
    """
    started = time.monotonic()
    deadline = started + max(float(total_budget_seconds or 0.0), 0.1)
    names = {str(k).strip().upper(): str(v).strip() for k, v in (board_names or {}).items() if str(v or "").strip()}
    members = {
        str(k).strip().upper(): [str(code or "").strip().upper() for code in v if str(code or "").strip()]
        for k, v in (board_constituents or {}).items()
        if v
    }

    codes: List[str] = []
    for raw in bk_codes or []:
        bk = str(raw or "").strip().upper()
        if bk and bk not in codes:
            codes.append(bk)

    requested = _resolve_limit(limit)
    target = str(as_of or last_settled_trade_date(market).isoformat()).strip()
    settled = is_settled(target, market)
    use_cache = board_daily_cache_enabled()

    series: Dict[str, List[Dict[str, Any]]] = {}
    summaries: Dict[str, Dict[str, Any]] = {}
    errors: Dict[str, str] = {}
    sources: Dict[str, str] = {}
    coverage: Dict[str, int] = {}
    constituent_requests = 0

    if not codes:
        return {
            "ok": False,
            "as_of": target,
            "settled": settled,
            "cached_count": 0,
            "fetched_count": 0,
            "series": series,
            "summaries": summaries,
            "errors": errors,
            "sources": sources,
            "source_counts": {},
            "mixed_sources": False,
            "source_note": "",
            "eastmoney_skipped": False,
            "degraded": True,
            "elapsed_ms": 0,
            "error": "bk_codes is required",
        }

    misses: List[str] = []
    cache = DataCache.get_instance() if use_cache and settled else None
    if cache is not None:
        # Single cache pass for every requested board before any network call.
        for bk in codes:
            entry = cache.get(_cache_key(bk, target, requested))
            bars = _cached_bars(entry)
            if bars:
                series[bk] = bars
                sources[bk] = str((getattr(entry, "payload", None) or {}).get("source") or SOURCE_EASTMONEY)
                _bump("hits")
                _record_cached(bk)
            else:
                _bump("misses")
                misses.append(bk)
    else:
        misses = list(codes)

    # A board without a THS name (or without constituents) cannot fall back, so
    # only boards with a fallback path justify the retry round.
    eastmoney_skipped = not eastmoney_available() and any(bk in names for bk in misses)
    fallback_codes = set(names) | set(members)

    fetched: Dict[str, Optional[Dict[str, Any]]] = {}
    skipped: List[str] = []
    if misses:
        fetched, skipped = _fetch_many(
            misses, target, requested, max_workers, deadline, names, members
        )
        retry = [bk for bk in misses if bk in fetched and not fetched[bk] and bk in fallback_codes]
        retry = [bk for bk in retry if time.monotonic() < deadline]
        if retry:
            # A cold THS session may need one warm-up round; retry once, but
            # never beyond the batch budget.
            logger.info("board daily batch: retrying %d board(s) once", len(retry))
            retried, skipped_retry = _fetch_many(
                retry, target, requested, max_workers, deadline, names, members
            )
            fetched.update(retried)
            skipped.extend(bk for bk in skipped_retry if bk not in skipped)

    fetched_count = 0
    for bk in misses:
        item = fetched.get(bk)
        if not item:
            # Budget-skipped and genuinely-failed boards share one error code so
            # callers (web UI, strategy center) key off a single stable string
            # and degrade to today's quote; ``skipped`` says which were cut off.
            errors[bk] = (
                ERROR_ALL_SOURCES_UNREACHABLE if bk in fallback_codes else ERROR_UPSTREAM_UNREACHABLE
            )
            _bump("failures")
            continue
        fetched_count += 1
        series[bk] = item["bars"]
        source = str(item.get("source") or SOURCE_EASTMONEY)
        sources[bk] = source
        if item.get("coverage"):
            coverage[bk] = int(item["coverage"])
        constituent_requests += int(item.get("constituent_requests") or 0)
        if settled and cache is not None:
            cache.set(
                _cache_key(bk, target, requested),
                {"bars": item["bars"], "name": item["name"], "as_of": target, "source": source},
                source=source,
                ttl_seconds=None,
            )
            _record_cached(bk)

    for bk, bars in series.items():
        summaries[bk] = summarize_bars(bars)
    degraded = bool(errors) or bool(skipped)
    if errors:
        _record_error(f"batch errors: {','.join(sorted(errors))}")

    source_counts: Dict[str, int] = {}
    for source in sources.values():
        source_counts[source] = source_counts.get(source, 0) + 1
    mixed_sources = len(source_counts) > 1
    # One note per response: the synthetic basis is what a caller must disclose,
    # and it is the only source whose numbers are not an official index.
    source_note = (
        SOURCE_NOTES[SOURCE_CONSTITUENT_AGGREGATE]
        if source_counts.get(SOURCE_CONSTITUENT_AGGREGATE)
        else ""
    )

    cached_count = len(codes) - len(misses)
    elapsed_ms = int((time.monotonic() - started) * 1000)
    logger.info(
        "board daily batch: cached=%d fetched=%d failed=%d skipped=%d "
        "as_of=%s settled=%s degraded=%s sources=%s constituents=%d elapsed_ms=%d",
        cached_count,
        fetched_count,
        len(errors),
        len(skipped),
        target,
        settled,
        degraded,
        source_counts or {},
        constituent_requests,
        elapsed_ms,
    )
    return {
        "ok": bool(series),
        "as_of": target,
        "settled": settled,
        "cached_count": cached_count,
        "fetched_count": fetched_count,
        "series": series,
        "summaries": summaries,
        "errors": errors,
        "sources": sources,
        "source_counts": source_counts,
        "mixed_sources": mixed_sources,
        "source_note": source_note,
        "coverage": coverage,
        "constituent_requests": constituent_requests,
        "eastmoney_skipped": eastmoney_skipped,
        "degraded": degraded,
        "elapsed_ms": elapsed_ms,
    }


__all__ = [
    "DEFAULT_BATCH_MAX_WORKERS",
    "DEFAULT_BATCH_TIMEOUT_SECONDS",
    "DEFAULT_BOARD_DAILY_LIMIT",
    "DIRECT_TIMEOUT_SECONDS",
    "EASTMONEY_COOLDOWN_SECONDS",
    "EASTMONEY_FAILURE_STREAK",
    "ERROR_ALL_SOURCES_UNREACHABLE",
    "ERROR_UPSTREAM_UNREACHABLE",
    "PROXY_TIMEOUT_SECONDS",
    "SOURCE_CONSTITUENT_AGGREGATE",
    "SOURCE_EASTMONEY",
    "SOURCE_NOTES",
    "SOURCE_THS",
    "THS_COOLDOWN_SECONDS",
    "THS_FAILURE_STREAK",
    "board_daily_cache_enabled",
    "eastmoney_available",
    "env_flag",
    "fetch_board_daily",
    "fetch_board_daily_batch",
    "get_board_daily_cache_stats",
    "is_settled",
    "last_settled_trade_date",
    "reset_eastmoney_health",
    "reset_health",
    "reset_ths_health",
    "summarize_bars",
    "ths_available",
]
