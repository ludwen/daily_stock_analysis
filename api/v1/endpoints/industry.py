# -*- coding: utf-8 -*-
"""Shenwan industry tree, board quotes and the board strategy centre.

Two layers live here and are deliberately kept apart:

- **data glue** (``_load_board_quotes``, ``_resolve_board_constituents``,
  ``_load_quotes_batch``): every function returns a partial payload plus a
  ``degraded`` code instead of raising, so one unavailable upstream can never
  turn a page into a 500.
- **assembly** (``_assemble_strategy_context``): builds one shared snapshot of
  boards, board history and stock quotes, so ``/strategy/overview`` runs four
  strategies without four quote requests.
"""

from __future__ import annotations

import logging
import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date as date_type
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Query

from src.services.industry import dynamic_themes as dt
from src.services.industry import board_metrics as bm
from src.services.industry import board_strategy as bs
from src.services.industry.sw_taxonomy import get_taxonomy

logger = logging.getLogger(__name__)

router = APIRouter()

# Bounds the whole strategy assembly: any phase that exceeds its slice is
# dropped (and reported in ``degraded``) instead of holding the request open.
STRATEGY_DEADLINE_SEC = 25.0
# The batch quote feed is rate limited per channel (2-5s jitter per ~50
# symbols), so 400 codes can need 40s. The strategy page cannot wait that long:
# past this budget the run returns the picks it could score and says why.
QUOTE_DEADLINE_SEC = 20.0
DEGRADED_BOARD_QUOTE_PARTIAL = "board_quote_partial"
BOARD_HISTORY_MAX_BOARDS = 24
# Ceiling for resolving board history on the request path. Boards it cannot
# reach are filled by the background warmer, so a tight budget costs freshness
# on the tail, never a blocked page.
BOARD_HISTORY_DEADLINE_SEC = 14.0
HISTORICAL_BOARD_DAILY_LIMIT = 5
HISTORICAL_BOARD_DAILY_BUDGET_SEC = 45.0
THEME_CLIST_TIMEOUT_SEC = 10.0
THEME_PROXY_TIMEOUT_SEC = 30.0
BOARD_HISTORY_LIMIT = 60
STOCK_HISTORY_DAYS = 60
# One daily-bar request per board, so only the boards that carry signal get
# history on the request path. The rest keep today's snapshot and report
# ``metrics_available=false`` per row instead of holding the page for hundreds
# of upstream calls. The background warmer fills the remaining boards.
# Request-side ceiling for the aggregated fallback. A full-market scan needs
# ~100s (15 rate-limited fragments), which is far too long to hold a page open.
# Past this budget the request returns the local snapshot list immediately and
# the scan continues in the background, so the next load hits the cache.
AGGREGATED_DEADLINE_SEC = 25.0
# How long an aggregated snapshot is reused. Aggregation is a full-market scan,
# so without this the Eastmoney-down fallback would pay ~85s on every page load.
AGGREGATED_CACHE_SEC = 600.0
# Stale window: a snapshot this old is still served while a refresh is pending,
# so a slow rebuild never turns into an empty page.
AGGREGATED_STALE_SEC = 7200.0
# A strategy run resolves member quotes for hundreds of symbols. Reusing the
# result within a session keeps tab switching instant; the key is scoped by
# trade date so a new session always recomputes.
STRATEGY_RUN_CACHE_SEC = 900.0
# How many selected boards to prefetch quotes for. Derived from the engine's own
# caps (universe / per-board) plus headroom, because a prefetch costs one clist
# call per board and the tail only adds latency.
PREFETCH_BOARD_MIN = 8
PREFETCH_BOARD_MAX = 24
# Budget for the serial retry of boards that lost the parallel round. Small by
# design: it recovers a couple of boards, it does not re-run the whole fetch.
_BOARD_QUOTE_RETRY_SEC = 4.0

_THEME_CLIST_FIELDS = "f2,f3,f6,f8,f10,f12,f14,f62,f184"


def _split_csv(value: Optional[str]) -> List[str]:
    if not value:
        return []
    return [item.strip() for item in str(value).split(",") if item.strip()]


def _num(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, str):
            value = value.strip()
            if value in ("", "-", "--"):
                return None
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return None if parsed != parsed else parsed


def _call_with_deadline(
    func: Callable[[], Any],
    timeout_sec: float,
    label: str,
) -> Tuple[bool, Any]:
    """Run ``func`` with a hard caller-side deadline.

    Returns ``(True, value)`` when it finished in time, ``(False, None)`` when
    it timed out or raised. Reuses ``source_guard.call_with_timeout`` so the
    worker is a *daemon* thread: a stuck upstream call can neither hold the
    response open nor block process exit.
    """
    from src.services.screening.source_guard import call_with_timeout

    if timeout_sec <= 0:
        logger.warning("deadline exhausted before %s", label)
        return False, None
    try:
        return True, call_with_timeout(func, timeout_sec=timeout_sec, label=label)
    except Exception as exc:  # noqa: BLE001 - degrade, never raise to the caller
        logger.warning("%s failed or timed out: %s", label, exc)
        return False, None


# --------------------------------------------------------------------------
# static reference data
# --------------------------------------------------------------------------


@router.get(
    "/tree",
    summary="申万行业三级树",
    description=(
        "返回申万一/二/三级行业树，含每个三级行业的成分股数量与东财 BK 映射。"
        "数据来自本地快照 data/industry/，离线可用。"
    ),
)
def get_industry_tree(
    l1: Optional[str] = Query(None, description="只返回指定一级行业的子树"),
) -> Dict[str, Any]:
    taxonomy = get_taxonomy()
    if not taxonomy.is_loaded:
        return {
            "loaded": False,
            "level1": [],
            "message": "申万行业快照未加载，请先执行 python main.py --sync-industry",
        }

    industries = list(taxonomy.industries.values())
    if l1:
        industries = [item for item in industries if item.l1 == l1]

    # Group into L1 -> L2 -> L3 while preserving the taxonomy's own ordering.
    tree: List[Dict[str, Any]] = []
    seen_l1: Dict[str, Dict[str, Any]] = {}
    seen_l2: Dict[tuple, Dict[str, Any]] = {}
    for item in industries:
        l1_node = seen_l1.get(item.l1)
        if l1_node is None:
            l1_node = {"name": item.l1, "children": [], "industry_count": 0, "stock_count": 0}
            seen_l1[item.l1] = l1_node
            tree.append(l1_node)

        l2_key = (item.l1, item.l2)
        l2_node = seen_l2.get(l2_key)
        if l2_node is None:
            l2_node = {"name": item.l2, "children": [], "industry_count": 0, "stock_count": 0}
            seen_l2[l2_key] = l2_node
            l1_node["children"].append(l2_node)

        l2_node["children"].append(
            {
                "name": item.l3,
                "code": item.l3_code,
                "index_code": item.index_code,
                "bk_code": item.bk_code,
                "stock_count": item.constituent_count,
            }
        )
        l2_node["industry_count"] += 1
        l2_node["stock_count"] += item.constituent_count
        l1_node["industry_count"] += 1
        l1_node["stock_count"] += item.constituent_count

    return {
        "loaded": True,
        "level1": tree,
        "level1_count": len(tree),
        "level3_count": sum(node["industry_count"] for node in tree),
        "stock_count": len(taxonomy.stock_to_l3),
        "source_dir": taxonomy.source_dir,
        "loaded_at": taxonomy.loaded_at,
    }


@router.get(
    "/constituents",
    summary="行业成分股",
    description=(
        "按申万一级/二级/三级行业名或代码查成分股。一级和二级返回其下所有三级行业合并去重后的成分股。"
    ),
)
def get_industry_constituents(
    industry: str = Query(..., description="行业名、行业代码或东财 BK 代码"),
) -> Dict[str, Any]:
    taxonomy = get_taxonomy()
    if not taxonomy.is_loaded:
        raise HTTPException(
            status_code=503,
            detail={"error": "industry_snapshot_missing", "message": "申万行业快照未加载"},
        )

    resolved = taxonomy.resolve_constituents(industry)
    if resolved is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "industry_not_found", "message": f"未找到行业: {industry}"},
        )

    level, name, code, stocks = resolved
    detail = taxonomy.resolve_industry(industry)
    payload: Dict[str, Any] = {
        "level": level,
        "name": name,
        "code": code,
        "stock_count": len(stocks),
        "stocks": stocks,
    }
    if level == "l3" and detail is not None:
        payload.update(
            {
                "sw_l1": detail.l1,
                "sw_l2": detail.l2,
                "sw_l3": detail.l3,
                "sw_l3_code": detail.l3_code,
                "bk_code": detail.bk_code,
                "index_code": detail.index_code,
            }
        )
    return payload


@router.get(
    "/leaders",
    summary="板块龙头与强势个股",
    description=(
        "按申万行业返回三类个股：leader（综合得分最高且成交额达标）、"
        "strong（真实上涨且量能确认）、capital（换手与资金活跃）。"
        "三类判据不同，同一只股票可能同时出现在多个分类中。"
    ),
)
def get_board_leaders(
    industry: str = Query(..., description="行业名或代码，支持一/二/三级"),
    limit: int = Query(3, ge=1, le=10, description="每类返回的股票数"),
) -> Dict[str, Any]:
    from src.services.industry.board_leaders import classify_with_taxonomy

    result = classify_with_taxonomy(industry, limit=limit)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "industry_not_found", "message": f"未找到行业或无成分股: {industry}"},
        )
    return result


# --------------------------------------------------------------------------
# dynamic theme board (BK1717)
# --------------------------------------------------------------------------


@router.get(
    "/dynamic-themes",
    summary="动态题材板块（BK1717）",
    description=(
        "返回东财 BK1717「题材股」的成分股及当日行情。该板块是滚动热点池，"
        "与申万行业树分开存储，可独立刷新。行情优先用一次东财 clist 请求"
        "（含主力资金流）拿到全部成分股，失败才回退到批量行情接口。"
    ),
)
def get_dynamic_themes(
    include_quotes: bool = Query(True, description="是否附带当日行情"),
) -> Dict[str, Any]:
    started = time.monotonic()
    themes = dt.get_dynamic_themes()
    stocks = [dict(item) for item in (themes.stocks if themes.is_loaded else [])]

    quotes_ok = False
    source = ""
    if include_quotes and stocks:
        quotes, source = _fetch_theme_quotes_fast([item["code"] for item in stocks])
        if quotes:
            quotes_ok = True
            _apply_theme_quotes(stocks, quotes)
            stocks.sort(
                key=lambda item: -(item.get("change_pct") if item.get("change_pct") is not None else -9999)
            )

    return {
        "enabled": dt.is_enabled(),
        "refresh_hours": dt.refresh_hours(),
        **themes.describe(),
        "quotes_available": quotes_ok,
        "source": source or "batch_quote",
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "stocks": stocks,
    }


def _apply_theme_quotes(stocks: List[Dict[str, Any]], quotes: Dict[str, Dict[str, Any]]) -> None:
    """Copy quote fields onto theme rows and label each stock's activity.

    The activity label is computed against this board's own median turnover
    and amount, so "活跃" always means active *for this theme*.
    """
    turnovers = [_num((quotes.get(item["code"]) or {}).get("turnover_rate")) for item in stocks]
    amounts = [_num((quotes.get(item["code"]) or {}).get("amount")) for item in stocks]
    turnover_median = bm.median_of(turnovers)
    amount_median = bm.median_of(amounts)

    for item in stocks:
        quote = quotes.get(item["code"]) or {}
        item["price"] = quote.get("price")
        item["change_pct"] = quote.get("change_pct")
        item["turnover_rate"] = quote.get("turnover_rate")
        item["volume_ratio"] = quote.get("volume_ratio")
        item["amount"] = quote.get("amount")
        activity = bm.compute_stock_activity(
            quote,
            board_turnover_median=turnover_median,
            board_amount_median=amount_median,
        )
        item["main_net_inflow"] = activity.get("main_net_inflow")
        item["main_inflow_pct"] = activity.get("main_inflow_pct")
        item["activity_label"] = activity.get("activity_label")


def _fetch_theme_quotes_fast(codes: List[str]) -> Tuple[Dict[str, Dict[str, Any]], str]:
    """Fetch the whole theme board with one Eastmoney clist request.

    The clist path carries main capital flow, which the batch quote feed cannot
    provide, so it is tried first. It is however the slower of the two on a
    cold proxy (the proxy has to warm a browser session), and the board is only
    54 symbols: when clist does not answer within its own budget the batch feed
    is already running in parallel, so the page never pays both wait times.
    """
    if not codes:
        return {}, ""

    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="theme-quote")
    try:
        clist_future = pool.submit(_theme_clist_rows, dt.DYNAMIC_THEME_BK)
        batch_future = pool.submit(_fetch_theme_quotes, codes)
        try:
            payload = clist_future.result(timeout=THEME_CLIST_TIMEOUT_SEC)
            if payload:
                batch_future.cancel()
                return payload, "eastmoney_clist"
        except Exception as exc:  # noqa: BLE001 - the batch feed is the fallback
            logger.info("theme clist unavailable, using batch quotes: %s", exc)
        try:
            return batch_future.result(), "batch_quote"
        except Exception as exc:  # noqa: BLE001 - report "no quotes" instead of raising
            logger.warning("theme batch quotes failed: %s", exc)
            return {}, "batch_quote"
    finally:
        # Never wait for a slow clist request: its own HTTP timeout bounds the
        # worker thread, and the response must not be held hostage by it.
        pool.shutdown(wait=False, cancel_futures=True)


def _theme_clist_rows(bk_code: str) -> Dict[str, Dict[str, Any]]:
    """Fetch every constituent quote of one board in a single clist call."""
    from src.data_service.default_fetchers import _get_eastmoney_board_payload

    params = {
        "pn": 1,
        "pz": 100,
        "po": 1,
        "np": 1,
        "fltt": 2,
        "invt": 2,
        "fid": "f3",
        "fs": f"b:{bk_code}",
        "fields": _THEME_CLIST_FIELDS,
        "ut": "8fa82fefe8754e2f9f6b563017f916f",
    }
    payload = _get_eastmoney_board_payload(
        params,
        "concept",
        proxy_timeout=THEME_PROXY_TIMEOUT_SEC,
    )
    if not payload:
        return {}

    rows = _parse_clist_quotes(payload)
    data = payload.get("data") or {}
    total = int(data.get("total") or 0)
    # The endpoint caps a page at 100 rows, so a board larger than that needs
    # the remaining pages. 54-symbol theme boards always fit in one request.
    pages = min(4, (total + 99) // 100) if total > len(rows) else 1
    if pages < 2:
        return rows

    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="theme-page") as pool:
        futures = [
            pool.submit(
                _get_eastmoney_board_payload,
                dict(params, pn=page),
                "concept",
                proxy_timeout=THEME_PROXY_TIMEOUT_SEC,
            )
            for page in range(2, pages + 1)
        ]
        for future in futures:
            try:
                rows.update(_parse_clist_quotes(future.result()))
            except Exception as exc:  # noqa: BLE001 - partial pages are acceptable
                logger.warning("theme page fetch failed: %s", exc)
    return rows


def _parse_clist_quotes(payload: Optional[dict]) -> Dict[str, Dict[str, Any]]:
    """Map a clist payload page to ``{code: quote}`` with capital flow fields."""
    if not payload:
        return {}
    data = payload.get("data") or {}
    diff = data.get("diff") or []
    if isinstance(diff, dict):
        diff = list(diff.values())

    result: Dict[str, Dict[str, Any]] = {}
    for item in diff:
        if not isinstance(item, dict):
            continue
        code = str(item.get("f12") or "").strip()
        if not code:
            continue
        result[code] = {
            "code": code,
            "name": str(item.get("f14") or "").strip(),
            "price": _num(item.get("f2")),
            "change_pct": _num(item.get("f3")),
            "amount": _num(item.get("f6")),
            "turnover_rate": _num(item.get("f8")),
            "volume_ratio": _num(item.get("f10")),
            "main_net_inflow": _num(item.get("f62")),
            "main_inflow_pct": _num(item.get("f184")),
            "source": "eastmoney_clist",
        }
    return result


def _fetch_theme_quotes(codes: List[str]) -> Dict[str, Dict[str, Any]]:
    """Batch quote fetch for theme constituents, through the data service.

    Routed through ``DataService.get_many`` so the 60s quote cache and the
    per-channel limiter apply. Used only as the fallback path now that the
    clist request covers the whole board at once.
    """
    if not codes:
        return {}
    try:
        from src.data_service.contracts import DataKey, DataType
        from src.data_service.service import get_data_service

        keys = [DataKey.build(DataType.REALTIME_QUOTE, code) for code in codes]
        results = get_data_service().get_many(keys)
    except Exception as exc:  # noqa: BLE001 - theme page must not fail on quotes
        logger.warning("theme quotes unavailable: %s", exc)
        return {}

    quotes: Dict[str, Dict[str, Any]] = {}
    for key in keys:
        result = results.get(key.cache_key)
        if result is None or not result.ok or not isinstance(result.payload, dict):
            continue
        quotes[key.subject] = result.payload
    return quotes


# --------------------------------------------------------------------------
# board quotes
# --------------------------------------------------------------------------


@router.get(
    "/board-quotes",
    summary="板块行情（东财口径，聚合兜底）",
    description=(
        "返回东财板块行情：BK 代码、名称、涨跌幅、成交额、涨跌家数、领涨股。"
        "东财直连被拒时先走配置的代理；代理也不可用则用成分股等权聚合兜底，"
        "此时 source 为 aggregated，口径与东财板块指数存在差异。"
        "include_metrics=true 时额外附加涨跌家数占比、主力净流入、5/10 日涨幅"
        "与板块阶段（一次批量日线请求，失败则整列置空并标记 metrics_available=false）。"
    ),
)
def get_board_quotes(
    board_type: str = Query("industry", pattern="^(industry|concept)$", description="industry=行业板块，concept=概念板块"),
    force_refresh: bool = Query(False, description="绕过缓存强制拉取"),
    include_metrics: bool = Query(True, description="是否附带多周期指标与板块阶段"),
    trade_date: str = Query("", description="交易日 YYYY-MM-DD，留空为最近/盘中快照"),
) -> Dict[str, Any]:
    _, parse_err = _parse_board_trade_date(trade_date)
    if parse_err == "invalid_format":
        raise HTTPException(
            status_code=422,
            detail={"error": "invalid_date", "message": "trade_date 须为 YYYY-MM-DD"},
        )
    return _load_board_quotes(
        board_type,
        force_refresh=force_refresh,
        include_metrics=include_metrics,
        trade_date=trade_date,
    )


def _load_board_quotes(
    board_type: str,
    *,
    force_refresh: bool = False,
    include_metrics: bool = True,
    trade_date: str = "",
) -> Dict[str, Any]:
    """Board snapshot rows plus optional multi-period metrics."""
    parsed, parse_err = _parse_board_trade_date(trade_date)
    if parse_err == "future":
        iso = parsed.isoformat() if parsed else str(trade_date or "").strip()
        return {
            "ok": False,
            "status": "unavailable",
            "view_mode": "live",
            "board_type": board_type,
            "boards": [],
            "count": 0,
            "as_of": "",
            "trade_date": iso,
            "error": "invalid_date",
            "message": "不能查询未来交易日",
            "degraded": ["invalid_date"],
        }
    result, _ = _build_board_table(
        board_type,
        force_refresh=force_refresh,
        include_metrics=include_metrics,
        trade_date=trade_date,
    )
    return result


def _build_board_table(
    board_type: str,
    *,
    force_refresh: bool = False,
    include_metrics: bool = True,
    trade_date: str = "",
    series_payload: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Build the board table and also return the raw history payload.

    Single source of truth for the board table and the strategy centre: the
    enrichment logic (breadth, capital flow, phase) exists only once, and the
    caller that already needs the daily-bar payload (strategy assembly) gets it
    back instead of fetching it a second time. ``series_payload`` lets that
    caller inject history it already fetched.
    """
    payload = _raw_board_quotes(
        board_type,
        force_refresh=force_refresh,
        trade_date=trade_date,
    )
    rows = [row for row in (payload.get("boards") or []) if isinstance(row, dict)]
    as_of = str(payload.get("as_of") or "")

    metrics_as_of = ""
    metrics_available = False
    history = dict(series_payload or {})
    metrics_cutoff = _board_metrics_as_of(trade_date, payload)
    if include_metrics and rows and not history:
        history_codes = _boards_needing_history(rows)
        if len(history_codes) < len(rows):
            payload = {**payload, "degraded": _merge_degraded(payload, ["board_history_truncated"])}
        metrics_ok, fetched = _call_with_deadline(
            lambda: bm.build_board_multi_period(
                history_codes,
                limit=BOARD_HISTORY_LIMIT,
                budget_seconds=BOARD_HISTORY_DEADLINE_SEC,
                as_of=metrics_cutoff or None,
            ),
            BOARD_HISTORY_DEADLINE_SEC,
            "board_history",
        )
        if metrics_ok and fetched:
            history = fetched
        else:
            payload = {**payload, "degraded": ["board_history_unavailable"]}
        _schedule_remaining_warmup(rows, history)

    if history:
        metrics_available = bool(history.get("ok"))
        metrics_as_of = str(history.get("as_of") or "")

    enriched = [
        _enrich_board_row(
            row,
            history,
            include_metrics=include_metrics,
            metrics_available=metrics_available,
        )
        for row in rows
    ]

    result: Dict[str, Any] = {
        **payload,
        "boards": enriched,
        "count": len(enriched),
        "as_of": as_of or _series_as_of(history),
        "metrics_as_of": metrics_as_of,
        "metrics_available": metrics_available,
    }
    if not include_metrics:
        result.pop("degraded", None)
    return result, history


def _schedule_remaining_warmup(rows: List[Dict[str, Any]], history: Dict[str, Any]) -> None:
    """Queue boards without history for background warming.

    The request path only resolves the largest boards. Everything else is filled
    later so the next page load shows more metrics without paying for them
    synchronously. Warming is best effort: a failure here must never surface.
    """
    try:
        resolved = set((history.get("series") or {}).keys())
        remaining = [
            str(row.get("bk_code") or "").strip().upper()
            for row in rows
            if str(row.get("bk_code") or "").strip().upper() not in resolved
        ]
        remaining = [code for code in remaining if code]
        if not remaining:
            return
        from src.services.industry.board_warmer import schedule

        schedule(remaining)
    except Exception as exc:  # noqa: BLE001 - warming is optional
        logger.debug("board history warmup scheduling skipped: %s", exc)


def _boards_needing_history(rows: List[Dict[str, Any]]) -> List[str]:
    """BK codes to fetch daily bars for, ranked by signal value then capped.

    There are ~500 Eastmoney boards and a daily-bar request costs one upstream
    call each, so fetching all of them cannot finish inside a page budget. The
    cap keeps the board table useful (the boards that matter most carry
    metrics); rows beyond it report ``metrics_available=false``.

    Ranking is by signal value, not raw turnover. Turnover alone would spend the
    whole budget on a handful of giant banks and never look at the movers, which
    leaves every strategy empty. The key blends today's move (both directions,
    since a falling board is just as interesting to the rebound strategy) with
    turnover as a liquidity gate, so the boards most likely to fire a strategy
    are resolved first. Before the open every turnover figure is ``None``, so the
    change term alone decides.
    """
    ordered = sorted(rows, key=_history_priority)
    codes: List[str] = []
    for row in ordered[:BOARD_HISTORY_MAX_BOARDS]:
        code = str(row.get("bk_code") or "").strip().upper()
        if code:
            codes.append(code)
    return codes


def _history_priority(row: Dict[str, Any]) -> float:
    """Sort key for history resolution: hot movers first, then liquidity.

    ``abs(change_pct)`` leads because a strategy needs boards at the extremes
    (strong for momentum, weak for rebound). Turnover adds a bounded tiebreak so
    a 0.1% move on a huge board does not outrank a real 3% move on a mid board.
    """
    change = abs(_num(row.get("change_pct")) or 0.0)
    amount = _num(row.get("amount")) or 0.0
    # log10 keeps a 100x turnover difference worth about as much as 1% of move.
    liquidity = math.log10(amount + 1.0) if amount > 0 else 0.0
    breadth = _num(row.get("breadth")) or 0.0
    return -(change * 100.0 + liquidity * 2.0 + breadth * 3.0)


def _series_as_of(series_payload: Dict[str, Any]) -> str:
    return str((series_payload or {}).get("as_of") or "")


def _merge_degraded(payload: Dict[str, Any], codes: List[str]) -> List[str]:
    merged: List[str] = []
    seen: set[str] = set()
    for source in (payload.get("degraded"), codes):
        if not source:
            continue
        for item in source:
            key = str(item or "").strip()
            if key and key not in seen:
                seen.add(key)
                merged.append(key)
    return merged


def _parse_board_trade_date(raw: str) -> Tuple[Optional[date_type], Optional[str]]:
    """Parse ``trade_date``; errors are ``invalid_format`` or ``future``."""
    text = str(raw or "").strip()
    if not text:
        return None, None
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None, "invalid_format"
    current_session, _ = _board_session_dates()
    if parsed > current_session:
        return parsed, "future"
    return parsed, None


def _board_session_dates() -> Tuple[date_type, Optional[date_type]]:
    """Most recent A-share session at or before the market-local calendar day."""
    from src.core.trading_calendar import get_market_now, get_trading_dates

    today = get_market_now("cn").date()
    sessions = get_trading_dates("cn", today - timedelta(days=30), today)
    if sessions is None:
        return today, None
    earlier = [session.date() for session in sessions if session.date() <= today]
    if not earlier:
        return today, None
    return earlier[-1], (earlier[-2] if len(earlier) > 1 else None)


def _board_quotes_use_live_path(trade_date: Optional[date_type]) -> bool:
    if trade_date is None:
        return True
    current_session, _ = _board_session_dates()
    return trade_date >= current_session


def _board_metrics_as_of(trade_date: str, payload: Dict[str, Any]) -> str:
    parsed, _ = _parse_board_trade_date(trade_date)
    if parsed is not None and not _board_quotes_use_live_path(parsed):
        return parsed.isoformat()
    explicit = str(payload.get("trade_date") or "").strip()
    return explicit


def _read_board_quotes_archive(trade_date: str, board_type: str) -> Optional[Dict[str, Any]]:
    from src.data_service.cache import DataCache
    from src.data_service.contracts import DataKey, DataType

    key = DataKey.build(
        DataType.SECTOR_QUOTE_EM,
        "ARCHIVE",
        {"date": trade_date, "board_type": board_type},
    )
    try:
        entry = DataCache.get_instance().get(key)
    except Exception as exc:  # noqa: BLE001 - archive is optional
        logger.debug("board quote archive read skipped: %s", exc)
        return None
    if entry is None or not isinstance(entry.payload, dict):
        return None
    boards = entry.payload.get("boards")
    if not isinstance(boards, list) or not boards:
        return None
    cleaned = [row for row in boards if isinstance(row, dict)]
    if not cleaned:
        return None
    return {
        "ok": True,
        "status": "archived",
        "view_mode": "archived",
        "board_type": board_type,
        "source": str(entry.source or "eastmoney"),
        "boards": cleaned,
        "count": len(cleaned),
        "as_of": trade_date,
        "trade_date": trade_date,
    }


def _bar_on_trade_date(bars: List[Dict[str, Any]], trade_date: str) -> Optional[Dict[str, Any]]:
    target = str(trade_date or "").strip()[:10]
    if not target:
        return None
    for bar in reversed(bars or []):
        if str(bar.get("date") or "")[:10] == target:
            return bar
    return None


def _board_row_from_daily(
    bk_code: str,
    name: str,
    bar: Optional[Dict[str, Any]],
    *,
    stock_count: Optional[int] = None,
) -> Dict[str, Any]:
    amount = _num((bar or {}).get("amount"))
    change_pct = _num((bar or {}).get("change_pct"))
    return {
        "bk_code": bk_code,
        "name": name,
        "change_pct": change_pct,
        "amount": amount,
        "amount_yi": None if amount is None else round(amount / 1e8, 2),
        "turnover_rate": _num((bar or {}).get("turnover_pct")),
        "main_net_inflow": None,
        "main_net_inflow_yi": None,
        "main_inflow_pct": None,
        "rise_count": None,
        "fall_count": None,
        "flat_count": None,
        "breadth": None,
        "leader_stock": "",
        "leader_code": "",
        "leader_change_pct": None,
        "stock_count": stock_count,
        "source": "board_daily",
    }


def _rebuild_board_quotes_from_daily(
    board_type: str,
    trade_date: str,
) -> Dict[str, Any]:
    """Rebuild a settled day's board table from per-board daily bars."""
    from src.data_service import board_history

    if board_type == "concept":
        return {
            "ok": True,
            "status": "unavailable",
            "view_mode": "historical_daily",
            "board_type": board_type,
            "boards": [],
            "count": 0,
            "as_of": trade_date,
            "trade_date": trade_date,
            "message": "概念板块无本地清单，仅能查看已归档的交易日快照",
            "degraded": ["concept_archive_required"],
        }

    catalog = _local_shenwan_boards("industry")
    if not catalog:
        return {
            "ok": False,
            "status": "unavailable",
            "view_mode": "historical_daily",
            "board_type": board_type,
            "boards": [],
            "count": 0,
            "as_of": trade_date,
            "trade_date": trade_date,
            "error": "board_catalog_unavailable",
            "message": "申万行业清单不可用，无法由日线重建板块涨跌榜",
        }

    codes = [str(row.get("bk_code") or "").strip().upper() for row in catalog if row.get("bk_code")]
    name_map = {
        str(row.get("bk_code") or "").strip().upper(): str(row.get("name") or "")
        for row in catalog
        if row.get("bk_code")
    }
    stock_counts = {
        str(row.get("bk_code") or "").strip().upper(): int(row.get("stock_count") or 0)
        for row in catalog
        if row.get("bk_code")
    }
    try:
        batch = board_history.fetch_board_daily_batch(
            codes,
            limit=HISTORICAL_BOARD_DAILY_LIMIT,
            as_of=trade_date,
            total_budget_seconds=HISTORICAL_BOARD_DAILY_BUDGET_SEC,
            board_names=name_map,
            board_constituents=_board_constituent_map(codes),
        )
    except Exception as exc:  # noqa: BLE001 - degrade instead of 500
        logger.warning("historical board quotes rebuild failed: %s", exc)
        batch = {}

    series = dict((batch or {}).get("series") or {})
    boards: List[Dict[str, Any]] = []
    for code in codes:
        bar = _bar_on_trade_date(series.get(code) or [], trade_date)
        if bar is None:
            continue
        boards.append(
            _board_row_from_daily(
                code,
                name_map.get(code, ""),
                bar,
                stock_count=stock_counts.get(code) or None,
            )
        )
    boards.sort(
        key=lambda row: (
            row.get("change_pct") is None,
            -float(row.get("change_pct") or 0.0),
        )
    )
    note = "归档快照缺失，已用板块日线重建涨跌与成交额；涨跌家数/领涨股未收录"
    if not boards:
        return {
            "ok": False,
            "status": "historical_daily",
            "view_mode": "historical_daily",
            "board_type": board_type,
            "source": "board_daily_rebuild",
            "boards": [],
            "count": 0,
            "as_of": trade_date,
            "trade_date": trade_date,
            "degraded": ["archive_miss_rebuilt_from_daily"],
            "message": "未能从板块日线重建该交易日的涨跌榜",
        }
    return {
        "ok": True,
        "status": "historical_daily",
        "view_mode": "historical_daily",
        "board_type": board_type,
        "source": "board_daily_rebuild",
        "boards": boards,
        "count": len(boards),
        "as_of": trade_date,
        "trade_date": trade_date,
        "degraded": ["archive_miss_rebuilt_from_daily"],
        "note": note,
    }


def _raw_board_quotes_historical(
    board_type: str,
    trade_date: str,
    *,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    if not force_refresh:
        archived = _read_board_quotes_archive(trade_date, board_type)
        if archived:
            return archived
    rebuilt = _rebuild_board_quotes_from_daily(board_type, trade_date)
    if force_refresh and rebuilt.get("ok"):
        rebuilt = {
            **rebuilt,
            "degraded": _merge_degraded(rebuilt, ["archive_force_rebuilt_from_daily"]),
        }
    return rebuilt


def _raw_board_quotes(
    board_type: str,
    *,
    force_refresh: bool = False,
    trade_date: str = "",
) -> Dict[str, Any]:
    """Cached Eastmoney board quotes, with the aggregated fallback."""
    parsed, parse_err = _parse_board_trade_date(trade_date)
    if parse_err == "future":
        iso = parsed.isoformat() if parsed else str(trade_date or "").strip()
        return {
            "ok": False,
            "status": "unavailable",
            "view_mode": "live",
            "board_type": board_type,
            "boards": [],
            "count": 0,
            "as_of": "",
            "trade_date": iso,
            "error": "invalid_date",
            "degraded": ["invalid_date"],
        }
    if parsed is not None and not _board_quotes_use_live_path(parsed):
        return _raw_board_quotes_historical(
            board_type,
            parsed.isoformat(),
            force_refresh=force_refresh,
        )

    from src.data_service.contracts import DataKey, DataType
    from src.data_service.service import get_data_service

    key = DataKey.build(DataType.SECTOR_QUOTE_EM, "MARKET", {"board_type": board_type})
    try:
        result = get_data_service().get(key, force_refresh=force_refresh)
    except Exception as exc:  # noqa: BLE001 - fall back to aggregation below
        logger.warning("board quotes unavailable: %s", exc)
        result = None

    if result is not None and result.ok:
        raw = result.payload or {}
        return {
            "ok": True,
            "status": "eastmoney",
            "view_mode": "live",
            "board_type": board_type,
            "source": result.source,
            "boards": raw.get("boards") or [],
            "count": raw.get("count") or 0,
            "as_of": str(raw.get("as_of") or ""),
        }

    # Aggregating members means many rate-limited batch-quote requests, so it
    # runs behind the same hard deadline as everything else on this path. A
    # timeout degrades to "board quotes unavailable" rather than holding the
    # request open for minutes.
    # Eastmoney unreachable: derive the whole board set from constituent quotes.
    # This is a full-market scan (~5.6k symbols, ~15 rate-limited fragments), so
    # the result is cached and served stale-while-revalidate instead of being
    # recomputed on every page load. The first request after a cold start pays
    # the cost once; later requests are instant and a background thread refreshes.
    cached_aggregate = _read_aggregate_cache(board_type, allow_stale=True)
    if cached_aggregate:
        if _aggregate_cache_is_stale(board_type):
            _refresh_aggregate_in_background(board_type)
        return {**cached_aggregate, "view_mode": cached_aggregate.get("view_mode") or "live"}
    aggregated_ok, aggregated = _call_with_deadline(
        lambda: _aggregate_shenwan_boards(board_type),
        AGGREGATED_DEADLINE_SEC,
        "board_aggregate",
    )
    if aggregated_ok and aggregated:
        _write_aggregate_cache(board_type, aggregated)
        return {
            "ok": True,
            "status": "aggregated",
            "view_mode": "live",
            "board_type": board_type,
            "source": "shenwan_aggregated",
            "boards": aggregated,
            "count": len(aggregated),
            "as_of": "",
            "note": "东财不可用，已用成分股等权聚合；口径与东财板块指数存在差异",
        }

    # The scan ran past its request-side budget. Let it finish in the background
    # so the *next* load hits the cache, instead of throwing the work away and
    # paying the full cost again. The current request degrades to the local
    # snapshot list below.
    _refresh_aggregate_in_background(board_type)

    error = getattr(result, "error", "") if result is not None else ""
    # Last resort: a board list from the local Shenwan snapshot. It carries no
    # live quote (change_pct/amount stay None), but it keeps the board table,
    # the multi-period metrics and the strategy centre usable when both upstream
    # quote paths are down. Rows are explicitly marked so the UI can say so.
    local_boards = _local_shenwan_boards(board_type)
    if local_boards:
        return {
            "ok": True,
            "status": "local_only",
            "view_mode": "live",
            "board_type": board_type,
            "source": "shenwan_snapshot",
            "boards": local_boards,
            "count": len(local_boards),
            "as_of": "",
            "error": error,
            "degraded": ["board_quotes_unavailable"],
            "note": "行情源暂不可用，仅显示申万行业清单；涨跌幅与资金流请稍后刷新",
        }

    return {
        "ok": False,
        "status": "unavailable",
        "board_type": board_type,
        "boards": [],
        "count": 0,
        "as_of": "",
        "error": error or "板块行情获取失败",
        "message": "东财与成分股聚合均不可用；板块行情不参与选股主链路。",
    }


def _local_shenwan_boards(board_type: str) -> List[Dict[str, Any]]:
    """Board rows built from the local Shenwan snapshot, no network at all.

    Used only when every quote path fails, so the board table and the strategy
    centre still have names to show. Quote fields are ``None`` on purpose: a
    fabricated zero would look like a flat board and mislead the phase logic.
    """
    if board_type != "industry":
        return []
    taxonomy = get_taxonomy()
    if not taxonomy.is_loaded:
        return []
    rows: List[Dict[str, Any]] = []
    for item in taxonomy.industries.values():
        if not item.l3:
            continue
        rows.append(
            {
                "bk_code": str(item.bk_code or ""),
                "name": item.l3,
                "change_pct": None,
                "amount": None,
                "amount_yi": None,
                "turnover_rate": None,
                "main_net_inflow": None,
                "main_net_inflow_yi": None,
                "main_inflow_pct": None,
                "rise_count": None,
                "fall_count": None,
                "flat_count": None,
                "breadth": None,
                "leader_stock": "",
                "leader_code": "",
                "leader_change_pct": None,
                "stock_count": item.constituent_count,
                "source": "shenwan_snapshot",
            }
        )
    rows.sort(key=lambda row: -int(row.get("stock_count") or 0))
    return rows


def _enrich_board_row(
    row: Dict[str, Any],
    series_payload: Dict[str, Any],
    *,
    include_metrics: bool,
    metrics_available: bool,
) -> Dict[str, Any]:
    """Add breadth/flow/phase fields to one board row, keeping the old keys."""
    bk_code = str(row.get("bk_code") or "").strip().upper()
    series = (series_payload or {}).get("series") or {}
    summaries = (series_payload or {}).get("summaries") or {}
    bars = series.get(bk_code) or []
    summary = summaries.get(bk_code)

    metrics = bm.compute_board_metrics(row, bars, history_summary=summary)
    leader_code = _leader_code_of(bk_code, str(row.get("leader_stock") or ""))

    merged = dict(row)
    merged.setdefault("leader_stock", "")
    merged.setdefault("rise_count", None)
    merged.setdefault("fall_count", None)
    merged.update(
        {
            "breadth": metrics.get("breadth"),
            "amount_yi": metrics.get("amount_yi"),
            "turnover_rate": metrics.get("turnover_rate"),
            "main_net_inflow": metrics.get("main_net_inflow"),
            "main_inflow_pct": metrics.get("main_inflow_pct"),
            "main_net_inflow_yi": metrics.get("main_net_inflow_yi"),
            "leader_code": leader_code,
            "leader_change_pct": _num(row.get("leader_change_pct")),
            "chg_5d": metrics.get("chg_5d"),
            "chg_10d": metrics.get("chg_10d"),
            "rise_days_5d": metrics.get("rise_days_5d"),
            "amount_ma5": metrics.get("amount_ma5"),
            "phase": metrics.get("phase"),
            "phase_label": metrics.get("phase_label"),
            "metrics_available": bool(metrics_available and metrics.get("metrics_available")),
        }
    )
    if not include_metrics:
        merged["phase"] = None
        merged["phase_label"] = None
        merged["metrics_available"] = False
    return merged


def _leader_code_of(bk_code: str, leader_name: str) -> Optional[str]:
    """Resolve the leader stock name of a board to its code via Shenwan data."""
    if not leader_name:
        return None
    taxonomy = get_taxonomy()
    if not taxonomy.is_loaded:
        return None
    try:
        stocks = taxonomy.constituents_of(bk_code) if bk_code else []
    except Exception as exc:  # noqa: BLE001 - leader code is a nicety, not required
        logger.warning("leader lookup failed for %s: %s", bk_code, exc)
        return None
    for stock in stocks:
        if str(stock.get("name") or "") == leader_name:
            return str(stock.get("code") or "") or None
    return None


# --------------------------------------------------------------------------
# board daily bars
# --------------------------------------------------------------------------


@router.get(
    "/board-daily",
    summary="板块历史日线",
    description=(
        "按板块返回日 K 线。已收盘的交易日落本地缓存且不再重复拉取；"
        "当日（未收盘）始终实时请求、不写入缓存，避免把盘中不完整的 K 线固化。"
        "响应附带该窗口的派生统计 summary 与缓存/收盘状态。"
    ),
)
def get_board_daily(
    bk_code: str = Query(..., description="板块 BK 代码，如 BK1575"),
    limit: int = Query(60, ge=1, le=500, description="返回的 K 线根数"),
    as_of: str = Query("", description="截止交易日 YYYY-MM-DD，留空取最近已收盘日"),
    force_refresh: bool = Query(False, description="忽略缓存强制拉取"),
) -> Dict[str, Any]:
    from src.data_service.board_history import fetch_board_daily

    try:
        name_map = _board_name_map([bk_code])
        constituent_map = _board_constituent_map([bk_code])
        key = bk_code.strip().upper()
        result = fetch_board_daily(
            bk_code,
            limit=limit,
            as_of=as_of or None,
            force_refresh=force_refresh,
            board_name=name_map.get(key),
            constituents=constituent_map.get(key),
        )
    except Exception as exc:  # noqa: BLE001 - never 500 on a history outage
        logger.warning("board daily failed for %s: %s", bk_code, exc)
        return {
            "ok": False,
            "bk_code": bk_code,
            "bars": [],
            "count": 0,
            "summary": {},
            "error": str(exc),
            "message": "板块日线暂不可用",
        }

    if not isinstance(result, dict):
        return {"ok": False, "bk_code": bk_code, "bars": [], "summary": {}, "error": "invalid payload"}

    bars = result.get("bars") or []
    summary = result.get("summary")
    if not summary and bars:
        summary = bm.summarize_bars_fallback(bars)
    payload = {
        **result,
        "summary": summary or {},
        "cached": bool(result.get("cached", False)),
        "settled": bool(result.get("settled", False)),
    }
    if not payload.get("ok"):
        payload["message"] = payload.get("error") or "板块日线暂不可用"
    return payload


@router.get(
    "/board-daily-batch",
    summary="板块历史日线（批量）",
    description=(
        "一次请求返回多个板块的日线与派生统计。多周期板块指标页与策略中心都走这里，"
        "避免按板块逐个请求。任一板块失败只影响自己的 series/summaries 条目。"
    ),
)
def get_board_daily_batch(
    bk_codes: str = Query(..., description="逗号分隔的板块 BK 代码，如 BK1575,BK0475"),
    limit: int = Query(BOARD_HISTORY_LIMIT, ge=1, le=500, description="每个板块返回的 K 线根数"),
    as_of: str = Query("", description="截止交易日 YYYY-MM-DD，留空取最近已收盘日"),
) -> Dict[str, Any]:
    from src.data_service import board_history

    codes = [code.upper() for code in _split_csv(bk_codes)]
    if not codes:
        raise HTTPException(
            status_code=422,
            detail={"error": "bk_codes_required", "message": "bk_codes 不能为空"},
        )

    batch = getattr(board_history, "fetch_board_daily_batch", None)
    if not callable(batch):
        return {
            "ok": False,
            "as_of": as_of or "",
            "settled": False,
            "series": {},
            "summaries": {},
            "error": "board_daily_batch_unavailable",
            "message": "数据层暂不支持批量板块日线",
        }

    try:
        result = batch(
            codes,
            limit=limit,
            as_of=as_of or None,
            board_names=_board_name_map(codes),
            board_constituents=_board_constituent_map(codes),
        )
    except Exception as exc:  # noqa: BLE001 - degrade to an empty batch
        logger.warning("board daily batch failed: %s", exc)
        return {
            "ok": False,
            "as_of": as_of or "",
            "settled": False,
            "series": {},
            "summaries": {},
            "error": str(exc),
        }
    return result if isinstance(result, dict) else {"ok": False, "series": {}, "summaries": {}}


def _board_name_map(bk_codes: List[str]) -> Dict[str, str]:
    """Map BK codes to Shenwan level-3 names for the THS fallback.

    The THS industry index endpoint addresses a board by name, not by BK code,
    so the fallback chain needs this mapping to run at all. Missing entries are
    simply omitted: the caller then reports ``eastmoney_unreachable`` instead
    of guessing a name that might resolve to a different board.
    """
    taxonomy = get_taxonomy()
    if not taxonomy.is_loaded:
        return {}
    wanted = {code.upper() for code in bk_codes}
    mapping: Dict[str, str] = {}
    for item in taxonomy.industries.values():
        code = str(item.bk_code or "").strip().upper()
        if code and code in wanted and item.l3:
            mapping[code] = item.l3
    return mapping


def _board_constituent_map(bk_codes: List[str]) -> Dict[str, List[str]]:
    """Map BK codes to member stock codes for the aggregate fallback.

    Eastmoney's board kline host is unreachable from some networks, and the THS
    industry index only covers ~90 coarse boards against 346 Shenwan level-3
    industries. Equal-weighting the members is the last resort, and it needs the
    member list up front. Stocks are ordered by liquidity proxy is unavailable
    here, so the local snapshot order is kept and the depth is capped inside the
    aggregation helper.
    """
    taxonomy = get_taxonomy()
    if not taxonomy.is_loaded:
        return {}
    wanted = {code.upper() for code in bk_codes}
    mapping: Dict[str, List[str]] = {}
    for item in taxonomy.industries.values():
        code = str(item.bk_code or "").strip().upper()
        if not code or code not in wanted:
            continue
        stocks = taxonomy.constituents_of(item.l3_code) or []
        codes = [str(stock.get("code") or "").strip() for stock in stocks]
        codes = [item_code for item_code in codes if item_code]
        if codes:
            mapping[code] = codes
    return mapping


def _aggregate_cache_key(board_type: str):
    """Cache key for the aggregated board snapshot."""
    from src.data_service.contracts import DataKey, DataType

    return DataKey.build(DataType.SECTOR_QUOTE_EM, "AGGREGATED", {"board_type": board_type})


def _read_aggregate_cache(board_type: str, *, allow_stale: bool = False) -> Optional[Dict[str, Any]]:
    """Return a cached aggregated snapshot.

    ``allow_stale`` lets the caller reuse a snapshot past its TTL so an
    Eastmoney outage never leaves the page empty while a refresh is computed:
    a full-market aggregation costs ~15 rate-limited fragments, which is far too
    slow to sit on the request path.
    """
    from src.data_service.cache import DataCache

    try:
        entry = DataCache.get_instance().get(_aggregate_cache_key(board_type))
    except Exception as exc:  # noqa: BLE001 - a cache miss must never fail a page
        logger.debug("aggregate cache read skipped: %s", exc)
        return None
    if entry is None and allow_stale:
        try:
            entry = DataCache.get_instance().get(
                _aggregate_cache_key(board_type),
                ttl_seconds=AGGREGATED_STALE_SEC,
            )
        except Exception as exc:  # noqa: BLE001 - best effort
            logger.debug("aggregate stale read skipped: %s", exc)
            return None
    payload = getattr(entry, "payload", None)
    return payload if isinstance(payload, dict) else None


def _aggregate_cache_is_stale(board_type: str) -> bool:
    """Whether the cached aggregate is past its refresh interval."""
    from src.data_service.cache import DataCache

    try:
        entry = DataCache.get_instance().get(_aggregate_cache_key(board_type))
    except Exception:  # noqa: BLE001 - treat unknown as fresh, avoid a stampede
        return False
    return entry is None


_aggregate_refreshing: set = set()
_aggregate_refresh_lock = threading.Lock()


def _refresh_aggregate_in_background(board_type: str) -> None:
    """Rebuild the aggregate on a daemon thread, at most once at a time.

    A full-market aggregation is ~85s of rate-limited fragments. Serving the
    stale snapshot immediately and refreshing behind the request keeps an
    Eastmoney outage from turning every page load into a two-minute wait.
    """
    if "PYTEST_CURRENT_TEST" in os.environ:
        return
    with _aggregate_refresh_lock:
        if board_type in _aggregate_refreshing:
            return
        _aggregate_refreshing.add(board_type)

    def _work() -> None:
        try:
            boards = _aggregate_shenwan_boards(board_type)
            if boards:
                _write_aggregate_cache(board_type, boards)
        except Exception as exc:  # noqa: BLE001 - background work must not raise
            logger.warning("background aggregate refresh failed: %s", exc)
        finally:
            with _aggregate_refresh_lock:
                _aggregate_refreshing.discard(board_type)

    threading.Thread(target=_work, name="aggregate-refresh", daemon=True).start()


def _write_aggregate_cache(board_type: str, boards: List[Dict[str, Any]]) -> None:
    from src.data_service.cache import DataCache

    if not boards:
        return
    payload = {
        "ok": True,
        "status": "aggregated",
        "board_type": board_type,
        "source": "shenwan_aggregated",
        "boards": boards,
        "count": len(boards),
        "as_of": "",
        "note": "东财不可用，已用成分股等权聚合；口径与东财板块指数存在差异",
    }
    try:
        DataCache.get_instance().set(
            _aggregate_cache_key(board_type),
            payload,
            source="shenwan_aggregated",
            ttl_seconds=AGGREGATED_CACHE_SEC,
        )
    except Exception as exc:  # noqa: BLE001 - caching is optional
        logger.debug("aggregate cache write skipped: %s", exc)


def _aggregate_shenwan_boards(board_type: str) -> List[Dict[str, Any]]:
    """Build board payloads from Shenwan level-3 industries and aggregate them."""
    if board_type != "industry":
        # Shenwan only covers industries; concept boards have no local snapshot.
        return []
    from src.data_service.sector_aggregate import aggregate_board_quotes

    taxonomy = get_taxonomy()
    if not taxonomy.is_loaded:
        return []

    # Aggregate the largest boards first: they carry the most signal and keep
    # the constituent union bounded.
    ordered = sorted(
        taxonomy.industries.values(),
        key=lambda item: -item.constituent_count,
    )
    boards = [
        {
            "name": item.l3,
            "bk_code": item.bk_code,
            "stocks": taxonomy.constituents_of(item.l3_code),
        }
        for item in ordered
        if item.constituent_count > 0
    ]
    # Cap the constituent union hard. The batch quote endpoint takes ~400
    # symbols per request behind a 2-5s per-channel limiter, so the union decides
    # the wall clock: all ~5.6k constituents is ~15 fragments. No cap here on
    # purpose - the whole board set should be computable from constituent quotes
    # when Eastmoney is down, and callers cache the result instead of recomputing.
    return aggregate_board_quotes(boards)


# --------------------------------------------------------------------------
# strategy centre
# --------------------------------------------------------------------------


@router.get(
    "/strategy/list",
    summary="策略清单",
    description=(
        "返回策略中心全部策略元数据：四套板块策略（family=board）与两套断板一进二策略"
        "（family=break_1to2，只保留流通市值 60 亿以下的标的）。前端按 family 分组展示。"
    ),
)
def get_strategy_list() -> Dict[str, Any]:
    board_items = [{**item, "family": "board"} for item in bs.list_strategies()]
    break_items: List[Dict[str, Any]] = []
    try:
        from api.v1.endpoints import break_strategy_glue as break_glue

        break_items = break_glue.list_break_strategies()
    except Exception as exc:  # noqa: BLE001 - a broken family must not hide the rest
        logger.warning("break strategy catalogue unavailable: %s", exc)
    return {"strategies": [*board_items, *break_items]}


@router.get(
    "/strategy/run",
    summary="运行单个策略",
    description=(
        "以板块行情与板块历史为锚，筛出今日候选个股并给出买点判定（追高/低吸/突破/回避）。"
        "数据装配全部批量：板块快照来自缓存、板块历史一次批量、候选股行情一次批量。"
        "任一环节超时或失败都会降级并在 degraded 中说明，不会返回 500。"
    ),
)
def run_strategy_endpoint(
    strategy_id: str = Query(..., description="策略 ID，见 /strategy/list"),
    limit: int = Query(bs.DEFAULT_LIMIT, ge=1, le=20, description="返回的候选股数量"),
    board_type: str = Query("industry", pattern="^(industry|concept)$", description="板块类型"),
    trade_date: str = Query("", description="断板策略专用：交易日 YYYYMMDD，留空表示最近一个交易日"),
    use_popularity: bool = Query(False, description="断板策略专用：是否叠加东财人气加分（仅竞价模拟用）"),
) -> Dict[str, Any]:
    break_ids = _break_strategy_ids()
    if strategy_id in break_ids:
        return _run_break_strategy(
            strategy_id,
            limit=limit,
            trade_date=trade_date,
            use_popularity=use_popularity,
        )

    if strategy_id not in bs.STRATEGIES:
        raise HTTPException(
            status_code=404,
            detail={"error": "strategy_not_found", "message": f"未找到策略: {strategy_id}"},
        )

    cached = _read_strategy_run_cache(strategy_id, board_type, limit)
    if cached is not None:
        return cached

    context = _assemble_strategy_context(board_type)
    selection = bs.select_strategy_boards(
        strategy_id,
        context["boards"],
        context["board_series"],
    )
    # Prefetch is one clist call per board, so only the boards that can actually
    # contribute candidates are worth fetching: the engine caps the universe at
    # MAX_STOCKS codes and takes MAX_STOCKS_PER_BOARD per board, so a long tail
    # of boards adds requests without adding candidates.
    prefetch_boards = selection["selected"][: _prefetch_board_cap()]
    prefetched, skipped = _fetch_board_quotes(prefetch_boards)
    result = bs.run_strategy(
        strategy_id,
        boards=context["boards"],
        board_series=context["board_series"],
        stock_loader=context["stock_loader"],
        quote_loader=context["quote_loader"],
        limit=limit,
        quote_deadline_seconds=QUOTE_DEADLINE_SEC,
        prefetched_quotes=prefetched,
    )
    _attach_stock_trends(result.get("picks") or [])
    _merge_degraded(result, context["degraded"])
    _merge_degraded(result, selection["degraded"])
    if skipped:
        _merge_degraded(result, [DEGRADED_BOARD_QUOTE_PARTIAL])
        result["boards_without_quotes"] = skipped[:20]
    _report_unresolved(result, context["unresolved"])
    _write_strategy_run_cache(strategy_id, board_type, limit, "", result)
    return result


def _prefetch_board_cap() -> int:
    """Number of boards worth a clist prefetch.

    One clist call per board, while the engine caps the candidate universe at
    ``MAX_STOCKS`` and takes ``MAX_STOCKS_PER_BOARD`` per board. Fetching more
    boards than that ratio cannot add a candidate, it only adds latency.
    """
    try:
        per_board = max(1, int(getattr(bs, "MAX_STOCKS_PER_BOARD", 60) or 60))
        universe = max(per_board, int(getattr(bs, "MAX_STOCKS", 400) or 400))
    except Exception:  # noqa: BLE001 - fall back to the sane default
        return PREFETCH_BOARD_MIN
    needed = (universe + per_board - 1) // per_board
    # Some boards return fewer than the per-board quota, so add headroom.
    return max(PREFETCH_BOARD_MIN, min(PREFETCH_BOARD_MAX, needed * 2))


def _break_strategy_ids() -> set:
    """Ids handled by the break-1to2 engine rather than the board engine."""
    try:
        from src.services import break_1to2 as break_engine

        return set(break_engine.STRATEGY_IDS)
    except Exception as exc:  # noqa: BLE001 - fall back to board strategies only
        logger.warning("break strategy ids unavailable: %s", exc)
        return set()


def _run_break_strategy(
    strategy_id: str,
    *,
    limit: int,
    trade_date: str = "",
    use_popularity: bool = False,
) -> Dict[str, Any]:
    """Delegate to the break-1to2 engine; it owns pool resolution and scoring."""
    from api.v1.endpoints import break_strategy_glue as break_glue

    cached = _read_strategy_run_cache(strategy_id, "break", limit, trade_date)
    if cached is not None:
        return cached
    outcome = break_glue.run_break_strategy(
        strategy_id,
        trade_date=trade_date,
        use_popularity=use_popularity,
        limit=limit,
    )
    _write_strategy_run_cache(strategy_id, "break", limit, trade_date, outcome)
    return outcome


def _strategy_run_cache_key(strategy_id: str, board_type: str, limit: int, trade_date: str = ""):
    """Cache key for one strategy run, scoped by the requested trade date.

    A run resolves member quotes for hundreds of symbols, so recomputing it on
    every tab switch costs tens of seconds. The trade date is part of the key so
    a historical replay never reuses today's result: board strategies pass an
    empty date and fall back to the latest settled session.
    """
    from src.data_service.contracts import DataKey, DataType

    requested = str(trade_date or "").strip().replace("-", "").replace("/", "")
    as_of = requested if len(requested) == 8 and requested.isdigit() else _current_trade_date()
    return DataKey.build(
        DataType.SECTOR_QUOTE_EM,
        "STRATEGY_RUN",
        {"strategy": strategy_id, "board_type": board_type, "limit": limit, "as_of": as_of},
    )


def _current_trade_date() -> str:
    """Latest reusable trade date, used to scope the run cache."""
    try:
        from src.core.trading_calendar import build_market_phase_context

        return build_market_phase_context(market="cn").effective_daily_bar_date.isoformat()
    except Exception:  # noqa: BLE001 - cache scoping is best effort
        return ""


def _read_strategy_run_cache(
    strategy_id: str,
    board_type: str,
    limit: int,
    trade_date: str = "",
) -> Optional[Dict[str, Any]]:
    from src.data_service.cache import DataCache

    try:
        key = _strategy_run_cache_key(strategy_id, board_type, limit, trade_date)
        entry = DataCache.get_instance().get(key)
    except Exception as exc:  # noqa: BLE001 - a cache miss must never fail a run
        logger.debug("strategy run cache read skipped: %s", exc)
        return None
    if entry is None or not isinstance(entry.payload, dict):
        return None
    return entry.payload


def _write_strategy_run_cache(
    strategy_id: str,
    board_type: str,
    limit: int,
    trade_date: str,
    result: Dict[str, Any],
) -> None:
    from src.data_service.cache import DataCache

    # Only a run that actually resolved something is worth caching; caching an
    # empty result would freeze a transient upstream outage for the whole day.
    if not result.get("ok") or not result.get("picks"):
        return
    try:
        DataCache.get_instance().set(
            _strategy_run_cache_key(strategy_id, board_type, limit, trade_date),
            result,
            source="strategy_center",
            ttl_seconds=STRATEGY_RUN_CACHE_SEC,
        )
    except Exception as exc:  # noqa: BLE001 - caching is optional
        logger.debug("strategy run cache write skipped: %s", exc)


@router.get(
    "/strategy/overview",
    summary="策略中心总览",
    description=(
        "返回板块阶段分布、资金流入与上涨家数排名，以及四个策略各自的命中数量。"
        "四个策略共享同一份板块快照、板块历史与个股行情，只做一次数据装配。"
    ),
)
def get_strategy_overview(
    board_type: str = Query("industry", pattern="^(industry|concept)$", description="板块类型"),
    limit: int = Query(3, ge=1, le=10, description="每个策略返回的候选数量"),
) -> Dict[str, Any]:
    context = _assemble_strategy_context(board_type)
    selection = bs.select_all_strategy_boards(context["boards"], context["board_series"])
    prefetched, skipped = _fetch_board_quotes(selection["union"])
    payload = bs.run_all_strategies(
        boards=context["boards"],
        board_series=context["board_series"],
        stock_loader=context["stock_loader"],
        quote_loader=context["quote_loader"],
        limit=limit,
        quote_deadline_seconds=QUOTE_DEADLINE_SEC,
        prefetched_quotes=prefetched,
    )
    _merge_degraded(payload, selection["degraded"])
    if skipped:
        _merge_degraded(payload, [DEGRADED_BOARD_QUOTE_PARTIAL])

    strategies = payload.get("strategies") or {}
    for result in strategies.values():
        _attach_stock_trends(result.get("picks") or [])

    board_metrics = [_board_metrics_row(board) for board in context["boards"]]
    phase_counts = {phase: 0 for phase in bm.BOARD_PHASES}
    for row in board_metrics:
        phase = str(row.get("phase") or "neutral")
        phase_counts[phase] = phase_counts.get(phase, 0) + 1

    inflow_sorted = sorted(
        (row for row in board_metrics if row.get("main_net_inflow_yi") is not None),
        key=lambda row: -float(row.get("main_net_inflow_yi") or 0.0),
    )
    breadth_sorted = sorted(
        (row for row in board_metrics if row.get("breadth") is not None),
        key=lambda row: -float(row.get("breadth") or 0.0),
    )

    all_strategies: Dict[str, Any] = {}
    for spec_id, result in strategies.items():
        picks = result.get("picks") or []
        # Report the candidate population, not the truncated page. The run
        # endpoint defaults to a larger limit, so counting the sliced list here
        # made the overview disagree with what the card actually opens.
        total = result.get("candidate_count")
        if not isinstance(total, int):
            total = len(picks)
        all_strategies[spec_id] = {
            "picks_count": total,
            "top3_explain": [str(pick.get("explain") or "") for pick in picks[:3]],
        }

    return {
        "as_of": payload.get("as_of") or _series_as_of(context["board_series"]),
        "board_phase_counts": phase_counts,
        "top_inflow_boards": inflow_sorted[:5],
        "top_breadth_boards": breadth_sorted[:5],
        "all_strategies": all_strategies,
        "degraded": _dedupe([*(payload.get("degraded") or []), *context["degraded"]]),
    }


def _board_metrics_row(board: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "bk_code": str(board.get("bk_code") or ""),
        "name": str(board.get("name") or ""),
        "change_pct": _num(board.get("change_pct")),
        "main_net_inflow_yi": _num(board.get("main_net_inflow_yi")),
        "breadth": _num(board.get("breadth")),
        "phase": str(board.get("phase") or "neutral"),
        "phase_label": str(board.get("phase_label") or ""),
    }


def _assemble_strategy_context(board_type: str) -> Dict[str, Any]:
    """Fetch boards and board history exactly once, then hand them to the engine.

    The two phases get separate budgets: the snapshot alone may wait up to
    ``STRATEGY_DEADLINE_SEC``, but history gets whatever remains inside
    ``BOARD_HISTORY_DEADLINE_SEC``. Binding the whole table to one deadline made
    a slow history fetch discard a perfectly good snapshot.

    ``stock_loader`` and ``quote_loader`` are lazy closures: constituents are
    resolved from the local Shenwan snapshot (no network) and quotes are
    fetched in a single batch by the strategy engine.
    """
    started = time.monotonic()
    degraded: List[str] = []

    quotes_ok, raw = _call_with_deadline(
        lambda: _raw_board_quotes(board_type),
        STRATEGY_DEADLINE_SEC,
        "board_quotes",
    )
    if not quotes_ok or not raw:
        degraded.append("board_quotes_unavailable")
        return _empty_strategy_context(degraded)

    rows = [row for row in (raw.get("boards") or []) if isinstance(row, dict)]
    if not rows:
        degraded.append("board_quotes_unavailable")
        return _empty_strategy_context(degraded)
    if raw.get("degraded"):
        degraded.extend(raw["degraded"])

    remaining = max(0.0, STRATEGY_DEADLINE_SEC - (time.monotonic() - started))
    history_budget = min(BOARD_HISTORY_DEADLINE_SEC, remaining) if remaining else 0.0
    board_series: Dict[str, Any] = {}
    if history_budget > 0:
        history_ok, history = _call_with_deadline(
            lambda: bm.build_board_multi_period(
                _boards_needing_history(rows),
                limit=BOARD_HISTORY_LIMIT,
                budget_seconds=history_budget,
            ),
            history_budget,
            "board_history",
        )
        if history_ok and history:
            board_series = history
    if not board_series:
        degraded.append("board_history_unavailable")

    boards = [
        _enrich_board_row(
            row,
            board_series,
            include_metrics=True,
            metrics_available=bool(board_series.get("ok")),
        )
        for row in rows
    ]

    unresolved: List[str] = []

    def stock_loader(token: str) -> List[Dict[str, Any]]:
        resolved = _resolve_board_constituents(boards, token)
        if not resolved:
            if token and token not in unresolved:
                unresolved.append(token)
            return []
        return resolved

    def quote_loader(codes: List[str]) -> Dict[str, Dict[str, Any]]:
        return _load_quotes_batch(codes)

    return {
        "boards": boards,
        "board_series": board_series,
        "stock_loader": stock_loader,
        "quote_loader": quote_loader,
        "degraded": degraded,
        "unresolved": unresolved,
    }


def _empty_strategy_context(degraded: List[str]) -> Dict[str, Any]:
    """Context with no boards: the engine then reports zero matches honestly."""

    def stock_loader(token: str) -> List[Dict[str, Any]]:
        return []

    def quote_loader(codes: List[str]) -> Dict[str, Dict[str, Any]]:
        return {}

    return {
        "boards": [],
        "board_series": {},
        "stock_loader": stock_loader,
        "quote_loader": quote_loader,
        "degraded": degraded,
        "unresolved": [],
    }


def _resolve_board_constituents(
    boards: List[Dict[str, Any]],
    token: str,
) -> List[Dict[str, Any]]:
    """Map an Eastmoney board to its Shenwan constituents.

    Eastmoney board names and Shenwan L3 names mostly overlap but are not
    identical, so resolution is ordered: exact BK code, then exact name, then
    name containment. A board that cannot be resolved is dropped, and the
    caller records it in ``degraded`` rather than silently mixing sectors.
    """
    taxonomy = get_taxonomy()
    if not taxonomy.is_loaded:
        return []

    key = str(token or "").strip()
    if not key:
        return []

    industry = taxonomy.industry_by_bk(key.upper())
    if industry is not None:
        return list(taxonomy.constituents_of(industry.l3_code))

    name = str(_find_board(boards, key).get("name") or key).strip()
    industry = taxonomy.by_l3_name.get(name)
    if industry is not None:
        return list(taxonomy.constituents_of(industry.l3_code))

    for candidate in taxonomy.industries.values():
        if not candidate.l3:
            continue
        if name and (name in candidate.l3 or candidate.l3 in name):
            return list(taxonomy.constituents_of(candidate.l3_code))
    return []


def _find_board(boards: List[Dict[str, Any]], token: str) -> Dict[str, Any]:
    for board in boards:
        if str(board.get("bk_code") or "") == token:
            return board
    return {}


def _fetch_board_quotes(
    boards: List[Dict[str, Any]],
    limit_per_board: int = 60,
    deadline_seconds: float = 10.0,
) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """Fetch the quotes of the selected boards, one clist call per board.

    A board clist request returns every constituent with price, change,
    turnover, volume ratio **and** main capital flow in one call, and a warm
    proxy answers in ~0.5-1.5s. That is far cheaper than the symbol-batch feed,
    whose per-channel rate limiter costs seconds per 50 codes and carries no
    capital-flow fields.

    A board whose clist fails is **skipped** rather than retried through the
    batch feed: the strategy engine already degrades per board, and one batch
    request per failing board would reintroduce the rate-limiter wait this path
    exists to avoid.

    ``deadline_seconds`` caps the whole round, because a cold proxy can make a
    single board take many seconds and the page must not inherit that. Boards
    still running at the deadline are reported as skipped.

    Returns ``(quotes, skipped_bk_codes)``.
    """
    quotes: Dict[str, Dict[str, Any]] = {}
    if not boards:
        return quotes, []

    def _one(board: Dict[str, Any]) -> Optional[Dict[str, Dict[str, Any]]]:
        bk_code = str(board.get("bk_code") or "").strip().upper()
        if not bk_code:
            return None
        try:
            rows = _theme_clist_rows(bk_code)
        except Exception as exc:  # noqa: BLE001 - one board must not fail the run
            logger.warning("board quote clist failed for %s: %s", bk_code, exc)
            return None
        if not rows:
            return None
        # Keep the per-board quota aligned with the engine's own budget.
        return {
            code: quote
            for index, (code, quote) in enumerate(rows.items())
            if index < limit_per_board
        }

    skipped: List[str] = []
    # The proxy answers a warm clist in ~0.5-1.5s, so concurrency is what turns
    # "one board per second" into a usable request. 8 keeps the proxy session
    # busy without tripping its own rate limiting.
    workers = min(8, len(boards))
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="board-quote")
    try:
        futures = {pool.submit(_one, board): board for board in boards}
        done, pending = wait(list(futures), timeout=max(float(deadline_seconds), 0.1))
        for future in pending:
            board = futures[future]
            code = str(board.get("bk_code") or "").strip().upper()
            if code:
                skipped.append(code)
            future.cancel()
        for future in done:
            board = futures[future]
            try:
                rows = future.result()
            except Exception as exc:  # noqa: BLE001 - partial quotes are acceptable
                logger.warning("board quote failed for %s: %s", board.get("bk_code"), exc)
                rows = None
            if not rows:
                code = str(board.get("bk_code") or "").strip().upper()
                if code and code not in skipped:
                    skipped.append(code)
                continue
            for code, quote in rows.items():
                quotes.setdefault(code, quote)
    finally:
        # Never wait for slow boards; their own HTTP timeout bounds the worker.
        pool.shutdown(wait=False, cancel_futures=True)

    # A few boards usually lose the race against the deadline or a transient
    # proxy hiccup. Retrying exactly those, serially and without extending the
    # round, is cheap and recovers boards that would otherwise be dropped from
    # a strategy while 12 were requested and only 8 survived.
    if skipped:
        quotes = _retry_skipped_boards(boards, skipped, quotes, limit_per_board)
    return quotes, skipped


def _retry_skipped_boards(
    boards: List[Dict[str, Any]],
    skipped: List[str],
    quotes: Dict[str, Dict[str, Any]],
    limit_per_board: int,
) -> Dict[str, Dict[str, Any]]:
    """One serial pass over the boards that failed, bounded by the retry budget.

    Serial on purpose: the parallel round may have lost to proxy rate limiting,
    and hammering it again with the same burst would fail the same way.
    """
    retry_budget = min(_BOARD_QUOTE_RETRY_SEC, max(1.0, len(skipped) * 2.0))
    started = time.monotonic()
    recovered: Dict[str, Dict[str, Any]] = {}
    for bk_code in list(skipped):
        if time.monotonic() - started > retry_budget:
            break
        try:
            rows = _theme_clist_rows(bk_code)
        except Exception as exc:  # noqa: BLE001 - the board simply stays skipped
            logger.debug("board quote retry failed for %s: %s", bk_code, exc)
            continue
        if not rows:
            continue
        for index, (code, quote) in enumerate(rows.items()):
            if index >= limit_per_board:
                break
            recovered.setdefault(code, quote)
        skipped.remove(bk_code)
    for code, quote in recovered.items():
        quotes.setdefault(code, quote)
    return quotes


def _board_token(board: Dict[str, Any]) -> str:
    """Key used to look up constituents: BK code first, name as fallback."""
    return str(board.get("bk_code") or board.get("name") or "").strip()


def _append_once(items: List[str], value: str) -> None:
    if value not in items:
        items.append(value)


def _load_quotes_batch(codes: List[str]) -> Dict[str, Dict[str, Any]]:
    """One batched quote request for every candidate code."""
    if not codes:
        return {}
    from src.data_service.batch_quote import get_batch_quote_fetcher

    return get_batch_quote_fetcher().fetch_all(codes)


def _attach_stock_trends(picks: List[Dict[str, Any]]) -> None:
    """Fill ``trend`` for the picks only (bounded to the returned candidates)."""
    if not picks:
        return
    codes = [str(pick.get("code") or "") for pick in picks if str(pick.get("code") or "")]
    if not codes:
        return
    try:
        from src.data_service.stock_history import fetch_stock_daily_batch
    except Exception as exc:  # noqa: BLE001 - trend is optional enrichment
        logger.warning("stock history unavailable: %s", exc)
        return
    try:
        result = fetch_stock_daily_batch(codes, days=STOCK_HISTORY_DAYS)
    except Exception as exc:  # noqa: BLE001 - trend is optional enrichment
        logger.warning("stock history batch failed: %s", exc)
        return
    if not isinstance(result, dict):
        return
    bs.apply_stock_trends(picks, result.get("series") or {})


def _merge_degraded(result: Dict[str, Any], extra: List[str]) -> None:
    if not isinstance(result, dict):
        return
    merged = _dedupe([*(result.get("degraded") or []), *extra])
    result["degraded"] = merged


def _report_unresolved(result: Dict[str, Any], unresolved: List[str]) -> None:
    """Explain boards whose Eastmoney name had no Shenwan counterpart.

    Resolution is attempted by BK code, then exact L3 name, then containment.
    A board left over is listed with its own code so the user can tell
    "this board has no local constituents" from "nothing qualified today".
    """
    if not isinstance(result, dict) or not unresolved:
        return
    _merge_degraded(result, ["board_unmapped"])
    result["unmapped_boards"] = list(unresolved)


def _dedupe(values: List[str]) -> List[str]:
    seen: Dict[str, None] = {}
    for value in values:
        if value:
            seen.setdefault(str(value), None)
    return list(seen.keys())


__all__ = ["router"]
