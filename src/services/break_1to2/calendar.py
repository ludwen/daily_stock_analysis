# -*- coding: utf-8 -*-
"""A 股交易日历封装，日期格式统一为 ``YYYYMMDD``。

底层复用 :mod:`src.core.trading_calendar` 的 ``get_trading_dates``（与
``api/v1/endpoints/ladder.py`` 同一口径），本模块只做格式归一与前后交易日查询，
让上层模块不必关心 ``datetime.date`` / 字符串之间的转换。
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any, List, Optional

from src.core.trading_calendar import get_next_trading_date, get_trading_dates

logger = logging.getLogger(__name__)

# 单次查询窗口。A 股一年约 250 个交易日，40 天足以覆盖 15 个交易日回溯。
_WINDOW_DAYS = 45


def normalize_day(value: Any) -> str:
    """``2026-12-07`` / ``20261207`` / ``date`` → ``20261207``；无法解析返回空串。"""
    if isinstance(value, datetime):
        return value.strftime("%Y%m%d")
    if isinstance(value, date):
        return value.strftime("%Y%m%d")
    text = str(value or "").strip().replace("-", "").replace("/", "")
    return text if len(text) == 8 and text.isdigit() else ""


def _to_date(day: str) -> Optional[date]:
    try:
        return datetime.strptime(day, "%Y%m%d").date()
    except ValueError:
        return None


def _sessions(start: date, end: date) -> List[date]:
    """区间内的交易日（升序）；日历不可用时用工作日近似并记一条 warning。"""
    sessions = get_trading_dates("cn", start, end)
    if sessions is None:
        logger.warning("trading calendar unavailable, falling back to weekdays %s..%s", start, end)
        out: List[date] = []
        cursor = start
        while cursor <= end:
            if cursor.weekday() < 5:
                out.append(cursor)
            cursor += timedelta(days=1)
        return out
    return [item.date() for item in sessions]


def prev_trade_date(day: str) -> Optional[str]:
    """前一交易日；无法判定返回 ``None``。"""
    target = _to_date(normalize_day(day))
    if target is None:
        return None
    sessions = [item for item in _sessions(target - timedelta(days=_WINDOW_DAYS), target) if item < target]
    return sessions[-1].strftime("%Y%m%d") if sessions else None


def next_trade_date(day: str) -> Optional[str]:
    """后一交易日；无法判定（含超出日历范围）返回 ``None``。"""
    target = _to_date(normalize_day(day))
    if target is None:
        return None
    nxt = get_next_trading_date("cn", target)
    if nxt is not None:
        return nxt.strftime("%Y%m%d")
    sessions = [item for item in _sessions(target, target + timedelta(days=_WINDOW_DAYS)) if item > target]
    return sessions[0].strftime("%Y%m%d") if sessions else None


def latest_trade_date() -> Optional[str]:
    """市场本地时区下最近一个交易日（含当天）；日历不可用返回 ``None``。"""
    from src.core.trading_calendar import get_market_now

    today = get_market_now("cn").date()
    sessions = _sessions(today - timedelta(days=_WINDOW_DAYS), today)
    return sessions[-1].strftime("%Y%m%d") if sessions else None


def recent_trade_dates(end: str, count: int = 15) -> List[str]:
    """截至 *end*（含）的最近 *count* 个交易日，升序。"""
    target = _to_date(normalize_day(end))
    if target is None or count <= 0:
        return []
    sessions = _sessions(target - timedelta(days=max(_WINDOW_DAYS, count * 3)), target)
    return [item.strftime("%Y%m%d") for item in sessions if item <= target][-count:]


__all__ = [
    "latest_trade_date",
    "next_trade_date",
    "normalize_day",
    "prev_trade_date",
    "recent_trade_dates",
]
