# -*- coding: utf-8 -*-
"""Bridge the break-1to2 strategies into the strategy centre.

The engine in :mod:`src.services.break_1to2` owns everything that decides a
candidate (break signal, first-board filtering, the fixed 60亿 cap ceiling,
scoring). This module is a thin adapter: it normalises the trade date, forwards
the run and tags the catalogue so the UI can group the family without
hardcoding ids.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

FAMILY = "break_1to2"


def list_break_strategies() -> List[Dict[str, Any]]:
    """Metadata for the two break-1to2 strategies (D0 / D1), tagged for the UI."""
    from src.services import break_1to2 as engine

    items: List[Dict[str, Any]] = []
    for meta in engine.list_strategies():
        enriched = dict(meta)
        enriched["family"] = FAMILY
        items.append(enriched)
    return items


def run_break_strategy(
    strategy_id: str,
    *,
    trade_date: str = "",
    use_popularity: bool = False,
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    """Run one break-1to2 strategy; an empty ``trade_date`` means the latest session."""
    from src.services import break_1to2 as engine
    from src.services.break_1to2.calendar import latest_trade_date, normalize_day

    day = normalize_day(trade_date) or latest_trade_date() or ""
    if not day:
        cap = engine.fixed_cap_meta()
        return {
            "ok": False,
            "strategy": {"id": strategy_id},
            "cap_yi": cap["cap_max_yi"],
            "cap_max_yuan": cap["cap_max_yuan"],
            "cap_meta": cap,
            "picks": [],
            "rejected": {},
            "degraded": ["trade_calendar_unavailable"],
            "error": "无法确定最近交易日，断板策略未运行",
        }
    return engine.run_strategy(
        strategy_id,
        trade_date=day,
        use_popularity=use_popularity,
        limit=limit,
    )


__all__ = ["FAMILY", "list_break_strategies", "run_break_strategy"]
