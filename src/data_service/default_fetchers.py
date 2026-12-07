# -*- coding: utf-8 -*-
"""Bridge the existing fetchers into :class:`DataService`.

Only the scheduling layer is new: every fetch delegates to the current
``DataFetcherManager`` methods, so scraping logic, fallback order inside a
single provider, and circuit breakers stay untouched.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Optional, Sequence
from zoneinfo import ZoneInfo

from src.data_service.contracts import MARKET_SUBJECT, DataKey, DataType
from src.data_service.router import SINA, TENCENT

logger = logging.getLogger(__name__)

# Eastmoney caps one clist page at 100 rows; 20 pages covers every board class.
_BOARD_PAGE_SIZE = 100
_BOARD_MAX_PAGES = 20
# A board list below this share of the reported total is treated as a failed
# fetch rather than a smaller market. Partial lists used to be cached for the
# full TTL, which silently hid ~80% of the boards from every board view.
_BOARD_MIN_COVERAGE = 0.9
# Extended board fields, measured against the live push2 clist endpoint:
# f2/f3/f4 price-change triple, f6 amount, f8 turnover, f12/f14 board identity,
# f20 market cap, f22 change speed, f62 main net inflow, f66/f72/f78/f84
# super-large/large/medium/small net inflow, f104/f105/f106 rise/fall/flat
# counts, f128/f140 leader name+code, f136 leader change, f141 leader price,
# f184 main inflow ratio. ``f140`` is included so leader_code matches
# leader_stock within one row.
_BOARD_FIELDS = (
    "f2,f3,f4,f6,f8,f12,f14,f20,f22,f62,f66,f69,f72,f78,f81,f84,f87,f104,"
    "f105,f106,f128,f136,f140,f141,f184"
)


def _manager():
    """Return the shared manager.

    ``DataFetcherManager.get_instance`` is added in this change; fall back to
    constructing one so this module also works with older call sites.
    """
    from data_provider.base import DataFetcherManager

    get_instance = getattr(DataFetcherManager, "get_instance", None)
    if callable(get_instance):
        return get_instance()
    return DataFetcherManager()


# --------------------------------------------------------------------------
# per-dataset adapters
# --------------------------------------------------------------------------


def _fetch_daily_k(key: DataKey, channels: Sequence[str]):
    days = 30
    for name, value in key.params:
        if name == "days":
            try:
                days = int(value)
            except (TypeError, ValueError):
                pass
    df, source = _manager().get_daily_data(key.subject, days=days)
    if df is None or getattr(df, "empty", True):
        return None
    records = df.to_dict(orient="records")
    return records, source or "unknown"


def _fetch_chip(key: DataKey, channels: Sequence[str]):
    chip = _manager().get_chip_distribution(key.subject)
    if chip is None:
        return None
    payload = chip.to_dict() if hasattr(chip, "to_dict") else chip
    return payload, "eastmoney"


def _fetch_fundamental(key: DataKey, channels: Sequence[str]):
    context = _manager().get_fundamental_context(key.subject)
    if not context:
        return None
    status = str(context.get("coverage") or context.get("status") or "")
    return context, status or "eastmoney"


def _fetch_stock_name(key: DataKey, channels: Sequence[str]):
    name = _manager().get_stock_name(key.subject)
    if not name:
        return None
    return name, "name_lookup"


def _fetch_sector_rank(key: DataKey, channels: Sequence[str]):
    top, bottom = _manager().get_sector_rankings(5)
    if not top and not bottom:
        return None
    return {"top": top, "bottom": bottom}, "eastmoney"


def _fetch_concept_rank(key: DataKey, channels: Sequence[str]):
    top, bottom = _manager().get_concept_rankings(5)
    if not top and not bottom:
        return None
    return {"top": top, "bottom": bottom}, "eastmoney"


def _fetch_market_stats(key: DataKey, channels: Sequence[str]):
    stats = _manager().get_market_stats(purpose="data_service", include_provider=True)
    if not stats:
        return None
    return stats, str(stats.get("source") or "eastmoney")


def _fetch_main_indices(key: DataKey, channels: Sequence[str]):
    region = "cn"
    for name, value in key.params:
        if name == "region":
            region = str(value or "cn")
    data = _manager().get_main_indices(region=region)
    if not data:
        return None
    return data, "index_chain"


def _fetch_limit_up_pool(key: DataKey, channels: Sequence[str]):
    pool = _manager().get_limit_up_pool()
    if not pool:
        return None
    return pool, "eastmoney"


def _fetch_belong_boards(key: DataKey, channels: Sequence[str]):
    boards = _manager().get_belong_boards(key.subject)
    if not boards:
        return None
    return boards, "eastmoney"


def _get_eastmoney_board_payload(
    params: dict,
    board_type: str,
    *,
    proxy_timeout: float = 150.0,
) -> Optional[dict]:
    """Fetch one board page directly, falling back to the configured proxy.

    Returns the parsed JSON payload, or ``None`` when both paths fail.

    The proxy runs Playwright behind the scenes: its first request has to warm
    up a browser and can take ~70s, while subsequent calls reuse the session
    and complete in a few seconds. The proxy timeout therefore has to be
    generous, otherwise the very first board fetch always fails.
    """
    import os

    import requests

    url = "https://push2.eastmoney.com/api/qt/clist/get"
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Referer": "https://quote.eastmoney.com/",
    }
    try:
        response = requests.get(url, params=params, headers=headers, timeout=12)
        response.raise_for_status()
        return response.json()
    except Exception as exc:  # noqa: BLE001 - try the proxy path below
        direct_error = exc

    proxy_base = (os.getenv("DYNAMIC_THEME_PROXY") or "").strip().rstrip("/")
    if not proxy_base:
        logger.warning("sector quote (%s) failed: %s", board_type, direct_error)
        return None

    try:
        proxied = requests.get(
            f"{proxy_base}/api/qt/clist/get",
            params=params,
            headers=headers,
            timeout=proxy_timeout,
        )
        proxied.raise_for_status()
        payload = proxied.json()
        logger.info("sector quote (%s) served via proxy %s", board_type, proxy_base)
        return payload
    except Exception as exc:  # noqa: BLE001 - adapter degrades to empty
        logger.warning(
            "sector quote (%s) failed: direct=%s proxy=%s", board_type, direct_error, exc
        )
        return None


def _board_row(item: dict) -> Optional[dict]:
    """Map one Eastmoney clist row onto the extended board payload."""
    name = str(item.get("f14") or "").strip()
    if not name:
        return None
    rise = _to_int(item.get("f104"))
    fall = _to_int(item.get("f105"))
    flat = _to_int(item.get("f106"))
    amount = _to_float(item.get("f6"))
    breadth = None
    counted = (rise or 0) + (fall or 0) + (flat or 0)
    if counted > 0:
        breadth = round((rise or 0) / counted, 4)
    return {
        "bk_code": str(item.get("f12") or "").strip(),
        "name": name,
        "change_pct": _to_float(item.get("f3")),
        "amount": amount,
        "turnover_rate": _to_float(item.get("f8")),
        "main_net_inflow": _to_float(item.get("f62")),
        "rise_count": rise,
        "fall_count": fall,
        "flat_count": flat,
        "leader_stock": str(item.get("f128") or "").strip(),
        "leader_code": str(item.get("f140") or "").strip(),
        "leader_change_pct": _to_float(item.get("f136")),
        "market_cap": _to_float(item.get("f20")),
        "main_inflow_pct": _to_float(item.get("f184")),
        "change_speed": _to_float(item.get("f22")),
        "super_large_inflow": _to_float(item.get("f66")),
        "large_inflow": _to_float(item.get("f72")),
        "medium_inflow": _to_float(item.get("f78")),
        "small_inflow": _to_float(item.get("f84")),
        "breadth": breadth,
        "amount_yi": None if amount is None else round(amount / 1e8, 2),
    }


def _snapshot_date() -> str:
    """Archive date label in the same timezone the A-share session uses."""
    return datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()


def archive_board_snapshot(payload: dict, board_type: str = "") -> bool:
    """Store today's board snapshot under the archival cache key.

    One row per (date, board class), overwritten on every refresh: the strategy
    center walks several days of snapshots for multi-horizon comparison, so
    only the latest reading of each day is kept.
    """
    from src.data_service.cache import DataCache

    rows = (payload or {}).get("boards")
    if not rows:
        return False
    resolved_type = str(board_type or (payload or {}).get("board_type") or "industry").strip().lower()
    snapshot_date = _snapshot_date()
    key = DataKey.build(
        DataType.SECTOR_QUOTE_EM,
        "ARCHIVE",
        {"date": snapshot_date, "board_type": resolved_type},
    )
    try:
        DataCache.get_instance().set(
            key,
            {
                "date": snapshot_date,
                "board_type": resolved_type,
                "boards": rows,
                "count": len(rows),
            },
            source="eastmoney",
            ttl_seconds=None,
        )
    except Exception as exc:  # noqa: BLE001 - archival must never break a quote
        logger.warning("board snapshot archive failed: %s", exc)
        return False
    return True


def _fetch_sector_quote_em(key: DataKey, channels: Sequence[str]) -> Optional[tuple]:
    """Eastmoney board quote: BK code, amount, rise/fall counts, leader stock.

    Pulled directly from ``push2 clist`` because the manager's
    ``get_sector_rankings`` only returns ``{name, change_pct}`` and truncates
    to the top/bottom N. ``subject`` selects the board class:
    ``industry`` (default) or ``concept``.

    Eastmoney rejects direct connections from some networks
    (``RemoteDisconnected``). When a proxy is configured via
    ``DYNAMIC_THEME_PROXY`` the request is retried through it, because the
    whole board page is useless otherwise.
    """
    board_type = "industry"
    for name, value in key.params:
        if name == "board_type":
            board_type = str(value or "industry").strip().lower()
    fs = "m:90 t:2 f:!50" if board_type == "industry" else "m:90 t:3 f:!50"
    params = {
        "pn": 1,
        "pz": _BOARD_PAGE_SIZE,
        "po": 1,
        "np": 1,
        "fltt": 2,
        "invt": 2,
        "fid": "f3",
        "fs": fs,
        "fields": _BOARD_FIELDS,
        "ut": "8fa82fefe8754e2f9f6b563017f916f",
    }

    first_payload = _get_eastmoney_board_payload(params, board_type)
    if first_payload is None:
        return None

    rows: list[dict] = []
    seen: set[str] = set()

    def _absorb(payload: Optional[dict]) -> int:
        """Merge one page into ``rows``; return the reported total."""
        if payload is None:
            return 0
        data = payload.get("data") or {}
        diff = data.get("diff") or []
        if isinstance(diff, dict):
            diff = list(diff.values())
        for item in diff:
            if not isinstance(item, dict):
                continue
            row = _board_row(item)
            if row is None:
                continue
            bk_code = row["bk_code"]
            if bk_code in seen:
                continue
            seen.add(bk_code)
            rows.append(row)
        return int(data.get("total") or 0)

    total = _absorb(first_payload)
    failed_pages = 0
    if total > len(rows):
        # The endpoint caps a single page at 100 rows regardless of pz, so the
        # page count must come from the reported total. The proxy session is
        # warm after the first call, making the follow-up pages fast.
        page_count = min(_BOARD_MAX_PAGES, (total + _BOARD_PAGE_SIZE - 1) // _BOARD_PAGE_SIZE)
        pages = range(2, page_count + 1)
        if pages:
            with ThreadPoolExecutor(max_workers=4, thread_name_prefix="board-page") as pool:
                futures = [
                    pool.submit(_get_eastmoney_board_payload, dict(params, pn=page), board_type)
                    for page in pages
                ]
                for future in futures:
                    try:
                        if _absorb(future.result()) <= 0:
                            failed_pages += 1
                    except Exception as exc:  # noqa: BLE001 - partial pages are fine
                        failed_pages += 1
                        logger.warning("board page fetch failed: %s", exc)

    if not rows:
        return None
    # A partial page set must not be cached as the whole board list: the caller
    # would then serve 100 boards for the next five minutes, hide most of the
    # market, and make every board-based strategy look empty. Reporting a
    # coverage gap lets DataService record a short-lived failure instead.
    if total and len(rows) < total * _BOARD_MIN_COVERAGE and failed_pages:
        logger.warning(
            "board list incomplete: got %d of %d across %d failed pages",
            len(rows),
            total,
            failed_pages,
        )
        return None
    rows.sort(key=lambda row: -(row["change_pct"] if row["change_pct"] is not None else -9999))
    payload = {"board_type": board_type, "boards": rows, "count": len(rows)}
    archive_board_snapshot(payload, board_type)
    return payload, "eastmoney"


def _fetch_sector_quote_push(key: DataKey, channels: Sequence[str]) -> Optional[tuple]:
    """Sina sector spot: name and change_pct only.

    This is the lighter push-style feed. It intentionally carries no BK code,
    amount or breadth counts, which is why it lives in a separate DataType.
    """
    import akshare as ak

    try:
        frame = ak.stock_sector_spot(indicator="行业")
    except Exception as exc:  # noqa: BLE001 - adapter degrades to empty
        logger.warning("sector quote (sina) failed: %s", exc)
        return None
    if frame is None or getattr(frame, "empty", True):
        return None

    change_col = "涨跌幅"
    name_col = "板块"
    if change_col not in frame.columns or name_col not in frame.columns:
        logger.warning("sina sector spot missing expected columns: %s", list(frame.columns))
        return None

    rows: list[dict] = []
    for _, row in frame.iterrows():
        name = str(row.get(name_col) or "").strip()
        if not name:
            continue
        rows.append({"name": name, "change_pct": _to_float(row.get(change_col))})
    if not rows:
        return None
    rows.sort(key=lambda item: -(item["change_pct"] or -9999))
    return {"boards": rows, "count": len(rows)}, "sina"


def _fetch_industry_constituents(key: DataKey, channels: Sequence[str]) -> Optional[tuple]:
    """Level-3 industry constituents from the local Shenwan snapshot."""
    from src.services.industry.sw_taxonomy import get_taxonomy

    taxonomy = get_taxonomy()
    if not taxonomy.is_loaded:
        return None
    industry = taxonomy.resolve_industry(key.subject)
    if industry is None:
        logger.info("unknown shenwan industry: %s", key.subject)
        return None
    stocks = taxonomy.constituents_of(industry.l3_code)
    if not stocks:
        return None
    return (
        {
            "sw_l1": industry.l1,
            "sw_l2": industry.l2,
            "sw_l3": industry.l3,
            "sw_l3_code": industry.l3_code,
            "bk_code": industry.bk_code,
            "stocks": stocks,
            "count": len(stocks),
        },
        "shenwan_local",
    )


def _to_float(value: Any) -> Optional[float]:
    try:
        if value is None or value == "-":
            return None
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed


def _to_int(value: Any) -> Optional[int]:
    parsed = _to_float(value)
    return int(parsed) if parsed is not None else None


_ADAPTERS = {
    DataType.DAILY_K: _fetch_daily_k,
    DataType.CHIP: _fetch_chip,
    DataType.FUNDAMENTAL: _fetch_fundamental,
    DataType.STOCK_NAME: _fetch_stock_name,
    DataType.SECTOR_RANK: _fetch_sector_rank,
    DataType.CONCEPT_RANK: _fetch_concept_rank,
    DataType.MARKET_STATS: _fetch_market_stats,
    DataType.MAIN_INDICES: _fetch_main_indices,
    DataType.LIMIT_UP_POOL: _fetch_limit_up_pool,
    DataType.BELONG_BOARDS: _fetch_belong_boards,
    DataType.SECTOR_QUOTE_EM: _fetch_sector_quote_em,
    DataType.SECTOR_QUOTE_PUSH: _fetch_sector_quote_push,
    DataType.INDUSTRY_CONSTITUENTS: _fetch_industry_constituents,
}


def register_default_fetchers(service) -> None:
    """Attach the adapters and the batch quote factory to ``service``."""
    for data_type, adapter in _ADAPTERS.items():
        service.register_fetcher(data_type, adapter)

    def _batch_factory():
        from src.data_service.batch_quote import get_batch_quote_fetcher

        return get_batch_quote_fetcher()

    service.register_batch_fetcher_factory(_batch_factory)


__all__ = ["archive_board_snapshot", "register_default_fetchers"]
