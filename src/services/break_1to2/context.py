# -*- coding: utf-8 -*-
"""断板判定与 D0 / D1 语境解析。

「空间龙」= 前一交易日最高板标的（多只同高时取首次封板最早者），高度 ≥ 6 板
才算；「断板」= 它没能把 H 板推进到 H+1（次日不在池中，或仍在池但高度没有超
过 H）。次高板断板不算断板。判定照搬参考实现
``market_snapshot.py`` 的空间龙段落与 ``break_cohort.py:break_day_metrics``。

语境语义（``resolve_break_contexts``）是最容易搞错的地方：

- **今日**是断板日 → 只产生 1 个 D0 语境（扫今日首板，竞价日在明日）；
- **昨日**是断板日 → 同时产生 D0 与 D1：D0 扫昨日首板、竞价日就是今日，
  D1 扫今日首板、竞价日在明日。
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional

from src.services.break_1to2.calendar import next_trade_date, normalize_day, prev_trade_date
from src.services.break_1to2.pool import (
    code_of,
    fbt_of,
    in_10cm_universe,
    industry_of,
    lbc_of,
    name_of,
)

logger = logging.getLogger(__name__)

SPACE_MIN = 6
DRAGON_MIN_PEAK = 4

COHORT_D0 = "d0_first"
COHORT_D1 = "d1_first"

PoolLoader = Callable[[str], List[Dict[str, Any]]]


def _default_pool_loader(day: str) -> List[Dict[str, Any]]:
    """默认池加载器：复用 ladder 的涨停池读取（同一份上游与缓存）。"""
    from datetime import datetime

    from api.v1.endpoints import ladder

    try:
        rows, failure = ladder._fetch_pool(datetime.strptime(day, "%Y%m%d").date())  # noqa: SLF001
    except Exception as exc:  # noqa: BLE001 - an unreadable pool is "no signal"
        logger.warning("limit-up pool unavailable for %s: %s", day, exc)
        return []
    if failure:
        logger.info("limit-up pool degraded for %s: %s", day, failure)
    return [row for row in (rows or []) if isinstance(row, dict)]


default_pool_loader: PoolLoader = _default_pool_loader


def space_leader_state(day_pool: List[Dict[str, Any]], yday_pool: List[Dict[str, Any]]) -> Dict[str, Any]:
    """判定昨日空间龙是否在今日断板。"""
    y_max_height = max((lbc_of(row) for row in yday_pool or []), default=0)
    state: Dict[str, Any] = {
        "is_space": y_max_height >= SPACE_MIN,
        "broken": False,
        "leader": None,
        "y_max_height": y_max_height,
        "label": "",
    }
    if not state["is_space"]:
        return state

    tier_top = [row for row in yday_pool if lbc_of(row) == y_max_height]
    y_top = min(tier_top, key=fbt_of)
    leader_code = code_of(y_top)
    today_map = {code_of(row): lbc_of(row) for row in day_pool or []}
    today_height = today_map.get(leader_code, 0)
    state["broken"] = leader_code not in today_map or today_height <= y_max_height
    state["leader"] = {
        "code": leader_code,
        "name": name_of(y_top),
        "height": y_max_height,
    }
    if state["broken"]:
        state["label"] = f"{name_of(y_top)}({leader_code}) {y_max_height}板断"
    return state


def promotion_rate_1to2(yday_pool: List[Dict[str, Any]], day_pool: List[Dict[str, Any]]) -> Optional[float]:
    """昨日首板今日晋级（lbc>=2）的比例；昨日无首板返回 ``None``。"""
    y_first = {code_of(row) for row in yday_pool or [] if lbc_of(row) == 1}
    if not y_first:
        return None
    today_map = {code_of(row): lbc_of(row) for row in day_pool or []}
    promoted = sum(1 for code in y_first if today_map.get(code, 0) >= 2)
    return round(promoted / len(y_first), 4)


def break_day_metrics(break_day: str, *, pool_loader: Optional[PoolLoader] = None) -> Optional[Dict[str, Any]]:
    """断板日指标；返回 ``None`` 表示该日不是断板日。"""
    day = normalize_day(break_day)
    if not day:
        return None
    loader = pool_loader or _default_pool_loader

    zt_pool = loader(day)
    if not zt_pool:
        return None
    d1 = next_trade_date(day)
    if not d1:
        return None
    yday = prev_trade_date(day)
    if not yday:
        return None
    zt_yday = loader(yday)
    if not zt_yday:
        return None

    state = space_leader_state(zt_pool, zt_yday)
    if not state["broken"]:
        return None

    leader = state["leader"] or {}
    dragon_row = next((row for row in zt_yday if code_of(row) == leader.get("code")), None)
    return {
        "break_day": day,
        "d1": d1,
        "leader": leader,
        "space_dragon_label": state["label"],
        "dragon_theme": industry_of(dragon_row) if dragon_row else "",
        "market_max_height": max((lbc_of(row) for row in zt_pool), default=0),
        "y_max_height": state["y_max_height"],
        "promotion_1to2": promotion_rate_1to2(zt_yday, zt_pool),
        "first_board_count": sum(1 for row in zt_pool if lbc_of(row) == 1 and in_10cm_universe(row)),
        "zt_pool": zt_pool,
        "zt_yday": zt_yday,
    }


def _context(
    *,
    cohort: str,
    break_day: str,
    sample_day: str,
    auction_day: str,
    metrics: Dict[str, Any],
) -> Dict[str, Any]:
    return {
        "cohort": cohort,
        "break_day": break_day,
        "sample_day": sample_day,
        "auction_day": auction_day,
        "space_dragon_label": str(metrics.get("space_dragon_label") or ""),
        "dragon_theme": str(metrics.get("dragon_theme") or ""),
        "market_max_height": int(metrics.get("market_max_height") or 0),
        "promotion_1to2": metrics.get("promotion_1to2"),
        "first_board_count": int(metrics.get("first_board_count") or 0),
    }


def resolve_break_contexts(trade_date: str, *, pool_loader: Optional[PoolLoader] = None) -> List[Dict[str, Any]]:
    """解析 *trade_date* 当日应关注的全部断板语境（可能 0 / 1 / 2 个）。"""
    day = normalize_day(trade_date)
    if not day:
        return []
    loader = pool_loader or _default_pool_loader
    contexts: List[Dict[str, Any]] = []

    today_metrics = break_day_metrics(day, pool_loader=loader)
    if today_metrics:
        contexts.append(
            _context(
                cohort=COHORT_D0,
                break_day=day,
                sample_day=day,
                auction_day=today_metrics["d1"],
                metrics=today_metrics,
            )
        )

    yday = prev_trade_date(day)
    yday_metrics = break_day_metrics(yday, pool_loader=loader) if yday else None
    if yday_metrics:
        contexts.append(
            _context(
                cohort=COHORT_D0,
                break_day=yday,
                sample_day=yday,
                auction_day=day,
                metrics=yday_metrics,
            )
        )
        next_of_day = next_trade_date(day)
        if next_of_day:
            contexts.append(
                _context(
                    cohort=COHORT_D1,
                    break_day=yday,
                    sample_day=day,
                    auction_day=next_of_day,
                    metrics=yday_metrics,
                )
            )

    return contexts


__all__ = [
    "COHORT_D0",
    "COHORT_D1",
    "DRAGON_MIN_PEAK",
    "SPACE_MIN",
    "break_day_metrics",
    "promotion_rate_1to2",
    "resolve_break_contexts",
    "space_leader_state",
]
