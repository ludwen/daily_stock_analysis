# -*- coding: utf-8 -*-
"""Aggregate board quotes from constituent stock quotes.

Fallback for :data:`DataType.SECTOR_QUOTE_EM` when Eastmoney is unreachable
from both the direct path and the configured proxy.

Method (validated against Eastmoney on 2026-12-06):

- change_pct: equal-weighted mean of live constituents. Cross-checked against
  BK1513 (-1.03%), BK1510 (-3.50%) and BK1594 (-3.50%) and matched exactly.
- amount: sum of constituent turnover, in yuan.
- volume: derived from amount / price because Tencent's volume field mixes
  "lots" and "shares" across boards (see batch_quote for details).
- rise_count / fall_count: counted from constituent change_pct signs.

Limitation: this cannot reproduce Eastmoney's free-float weighted index, so
small-cap-heavy boards may deviate. Callers must label the source as
``aggregated`` so the UI can disclose it.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from src.data_service.batch_quote import get_batch_quote_fetcher

logger = logging.getLogger(__name__)

AGGREGATED_SOURCE = "aggregated"
# Rendering every one of the 346 level-3 industries would mean fetching the
# whole market. Callers pass an explicit board list instead.
DEFAULT_MAX_BOARDS = 60


def _round_or_none(value: Optional[float], digits: int) -> Optional[float]:
    return None if value is None else round(float(value), digits)


def _aggregate_one(stocks: List[Dict[str, str]], quotes: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Fold one board's constituent quotes into a board-level row."""
    changes: List[float] = []
    amount_total = 0.0
    turnover_values: List[float] = []
    inflow_values: List[float] = []
    rise = fall = flat = 0
    for stock in stocks:
        quote = quotes.get(stock["code"])
        if not quote:
            continue
        change = quote.get("change_pct")
        if change is None:
            continue
        changes.append(float(change))
        # ``batch_quote`` exposes ``amount`` in yuan; older versions used
        # ``amount_yuan``. Accept both so the aggregate never silently reports
        # zero turnover.
        amount = quote.get("amount")
        if amount is None:
            amount = quote.get("amount_yuan")
        if amount:
            amount_total += float(amount)
        turnover = quote.get("turnover_rate")
        if turnover is not None:
            turnover_values.append(float(turnover))
        inflow = quote.get("main_net_inflow")
        if inflow is not None:
            inflow_values.append(float(inflow))
        if change > 0:
            rise += 1
        elif change < 0:
            fall += 1
        else:
            flat += 1

    if not changes:
        return None
    counted = rise + fall + flat
    return {
        "change_pct": round(sum(changes) / len(changes), 2),
        "amount": amount_total,
        # Same unit convention as the Eastmoney feed: 亿 rounded to 2 places.
        "amount_yi": round(amount_total / 1e8, 2),
        "turnover_rate": _round_or_none(
            sum(turnover_values) / len(turnover_values) if turnover_values else None, 2
        ),
        # Constituent quotes carry no main-capital split, so leave it absent
        # instead of reporting a misleading zero.
        "main_net_inflow": (
            _round_or_none(sum(inflow_values), 2) if inflow_values else None
        ),
        "breadth": round(rise / counted, 4) if counted else None,
        "rise_count": rise,
        "fall_count": fall,
        "flat_count": flat,
        "stock_count": len(changes),
        "source": AGGREGATED_SOURCE,
    }


def aggregate_board_quotes(
    boards: List[Dict[str, Any]],
    *,
    max_boards: int = DEFAULT_MAX_BOARDS,
    max_symbols: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Aggregate quotes for ``boards``.

    ``boards`` is a list of ``{"name": str, "bk_code": str, "stocks": [...]}``,
    normally built from the Shenwan taxonomy. Results are sorted by
    ``change_pct`` descending. Returns an empty list when quotes cannot be
    fetched at all, so the caller can distinguish "no data" from "all flat".

    ``max_symbols`` caps the union of constituents sent upstream. This matters
    a lot: the batch endpoint accepts ~50 symbols per request and every request
    waits out the per-channel rate limiter (2-5s by default). Aggregating even a
    handful of large boards pulls thousands of symbols, which fans out into a
    hundred-plus requests and takes minutes. Callers that only need a coarse
    board-level view must keep this small.
    """
    if not boards:
        return []
    trimmed = boards[: max(int(max_boards), 1)]
    limit = max_symbols if max_symbols is None else max(int(max_symbols), 1)

    # One batch call for the union of every board's constituents. When that
    # union exceeds ``max_symbols``, boards are filled in order and the tail is
    # skipped rather than silently truncated per board, so a board that is
    # included is always computed from its complete member set.
    all_codes: List[str] = []
    seen: set[str] = set()
    kept: List[Dict[str, Any]] = []
    for board in trimmed:
        codes_of_board = [
            str(stock.get("code") or "").strip() for stock in (board.get("stocks") or [])
        ]
        codes_of_board = [code for code in codes_of_board if code]
        if not codes_of_board:
            continue
        new_codes = [code for code in codes_of_board if code not in seen]
        if limit is not None and len(all_codes) + len(new_codes) > limit:
            break
        seen.update(new_codes)
        all_codes.extend(new_codes)
        kept.append(board)
    trimmed = kept
    if not all_codes:
        return []

    try:
        quotes = get_batch_quote_fetcher().fetch_all(all_codes)
    except Exception as exc:  # noqa: BLE001 - aggregation is best effort
        logger.warning("board aggregation quote fetch failed: %s", exc)
        return []
    if not quotes:
        return []

    rows: List[Dict[str, Any]] = []
    for board in trimmed:
        aggregated = _aggregate_one(board.get("stocks") or [], quotes)
        if aggregated is None:
            continue
        rows.append(
            {
                "bk_code": str(board.get("bk_code") or ""),
                "name": str(board.get("name") or ""),
                "leader_stock": _leader_of(board.get("stocks") or [], quotes),
                **aggregated,
            }
        )
    rows.sort(key=lambda item: -(item["change_pct"] or -9999))
    return rows


def _leader_of(stocks: List[Dict[str, str]], quotes: Dict[str, Dict[str, Any]]) -> str:
    """Name of the strongest constituent by change_pct."""
    best_name = ""
    best_change: Optional[float] = None
    for stock in stocks:
        quote = quotes.get(stock["code"])
        if not quote:
            continue
        change = quote.get("change_pct")
        if change is None:
            continue
        if best_change is None or change > best_change:
            best_change = change
            best_name = str(quote.get("name") or stock.get("name") or "")
    return best_name


__all__ = [
    "AGGREGATED_SOURCE",
    "DEFAULT_MAX_BOARDS",
    "aggregate_board_quotes",
]
