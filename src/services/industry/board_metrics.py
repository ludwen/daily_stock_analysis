# -*- coding: utf-8 -*-
"""Quantify board state and stock state for the board strategy centre.

Everything here is a pure function over payloads that were already fetched
(one board snapshot row, one board daily-bar series, one stock quote). No IO
happens here except :func:`build_board_multi_period`, which is the single
adapter to the data layer and degrades to ``{}`` instead of raising.

The vocabulary is deliberately small and shared with ``board_strategy``:

- board phase: ``rising`` / ``igniting`` / ``ebbing`` / ``freezing`` / ``neutral``
- stock activity: one 0-100 score plus a four-level label
- entry verdict: ``chase`` / ``dip`` / ``breakout`` / ``avoid``

All thresholds below are explainable heuristics chosen for a retail user
("can I buy this today, and how"), not fitted parameters.
"""

from __future__ import annotations

import logging
import statistics
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

BOARD_PHASES = ("rising", "igniting", "ebbing", "freezing", "neutral")

PHASE_LABELS = {
    "rising": "主升",
    "igniting": "启动",
    "ebbing": "退潮",
    "freezing": "冰点",
    "neutral": "震荡",
}

ACTIVITY_LABELS = ("极活跃", "活跃", "一般", "清淡")
ACTIVITY_UNKNOWN = "无数据"

CHASE_RISK_LABELS = {"low": "低", "medium": "中", "high": "高"}

BEST_ENTRY_LABELS = {"chase": "追高", "dip": "低吸", "breakout": "突破", "avoid": "回避"}

BOARD_ACTIVITY_ACTIVE = "资金活跃"
BOARD_ACTIVITY_STEADY = "资金平稳"
BOARD_ACTIVITY_QUIET = "资金缩量"
BOARD_ACTIVITY_UNKNOWN = "无数据"

# --- phase thresholds -------------------------------------------------------
PHASE_RISING_CHG_5D = 3.0
PHASE_RISING_BREADTH = 0.55
PHASE_IGNITING_CHANGE = 1.5
PHASE_FREEZING_CHG_5D = -3.0
PHASE_FREEZING_BREADTH = 0.35

# --- chase-risk thresholds --------------------------------------------------
CHASE_OPEN_DEV_HIGH = 5.0
CHASE_OPEN_DEV_MEDIUM = 3.0
CHASE_LIMIT_UP_CHANGE = 7.0
CHASE_LIMIT_UP_CLOSE_POS = 0.9
CHASE_AMPLITUDE_AVOID = 9.0
CHASE_FADE_CLOSE_POS = 0.4
DIP_CHANGE_MIN = -3.0
DIP_CHANGE_MAX = 2.0
BREAKOUT_CLOSE_POS = 0.75
BREAKOUT_VOLUME_RATIO = 1.2

# --- activity score weights -------------------------------------------------
ACTIVITY_TURNOVER_WEIGHT = 35.0
ACTIVITY_AMOUNT_WEIGHT = 25.0
ACTIVITY_VOLUME_WEIGHT = 20.0
ACTIVITY_INFLOW_WEIGHT = 20.0


def _num(value: Any) -> Optional[float]:
    """Parse a numeric field, tolerating ``None``/``""``/``"-"`` and NaN."""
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
    if parsed != parsed:  # NaN
        return None
    return parsed


def _int_or_none(value: Any) -> Optional[int]:
    """Parse a count field as an int, tolerating ``None``/``""``/``"-"``/NaN."""
    parsed = _num(value)
    return int(round(parsed)) if parsed is not None else None


def _ratio(value: Any) -> Optional[float]:
    """Normalize a breadth-like field to 0..1 (feeds report either form)."""
    parsed = _num(value)
    if parsed is None:
        return None
    if parsed > 1.0:
        parsed = parsed / 100.0
    return max(0.0, min(1.0, parsed))


def _clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))


def _mean(values: List[float]) -> Optional[float]:
    usable = [item for item in values if item is not None]
    if not usable:
        return None
    return statistics.mean(usable)


def _summary_from_bars(bars: Optional[List[Dict[str, Any]]]) -> Dict[str, Any]:
    """Fallback summary when the data layer did not provide ``summarize_bars``.

    Mirrors ``src.data_service.board_history.summarize_bars`` semantics so the
    caller never has to branch on which one produced the numbers.
    """
    rows = [bar for bar in (bars or []) if isinstance(bar, dict)]
    closes = [_num(bar.get("close")) for bar in rows]
    closes = [item for item in closes if item is not None and item > 0]
    empty = {
        "chg_5d": None,
        "chg_10d": None,
        "rise_days_5d": None,
        "amount_ma5": None,
        "turnover_ma5": None,
        "volatility_5d": None,
        "bars_count": len(rows),
        "last_date": str(rows[-1].get("date") or "") if rows else "",
    }
    if not closes:
        return empty

    last = closes[-1]
    chg_5d = round((last / closes[-6] - 1) * 100, 2) if len(closes) >= 6 else None
    chg_10d = round((last / closes[-11] - 1) * 100, 2) if len(closes) >= 11 else None

    recent = rows[-5:]
    changes = [_num(bar.get("change_pct")) for bar in recent]
    rise_days = sum(1 for item in changes if item is not None and item > 0) if changes else None
    amounts = [_num(bar.get("amount")) for bar in recent]
    turnovers = [_num(bar.get("turnover_pct")) for bar in recent]
    volatility = (
        round(statistics.pstdev([item for item in changes if item is not None]), 2)
        if any(item is not None for item in changes)
        else None
    )
    return {
        **empty,
        "chg_5d": chg_5d,
        "chg_10d": chg_10d,
        "rise_days_5d": rise_days,
        "amount_ma5": _mean(amounts),
        "turnover_ma5": _mean(turnovers),
        "volatility_5d": volatility,
    }


def _board_activity_label(amount: Optional[float], amount_ma5: Optional[float]) -> str:
    """Label board-level money activity from today's turnover vs its 5-day mean."""
    if amount is None or amount_ma5 is None or amount_ma5 <= 0:
        return BOARD_ACTIVITY_UNKNOWN
    ratio = amount / amount_ma5
    if ratio >= 1.2:
        return BOARD_ACTIVITY_ACTIVE
    if ratio >= 0.8:
        return BOARD_ACTIVITY_STEADY
    return BOARD_ACTIVITY_QUIET


def classify_board_phase(metrics: Dict[str, Any]) -> str:
    """Classify a board into one of five phases.

    | phase      | 判据                                                                 |
    | ---------- | -------------------------------------------------------------------- |
    | ``rising``   | 5 日涨幅 >= 3%，今日涨幅 >= 0，上涨家数占比 >= 55%                  |
    | ``igniting`` | 今日涨幅 >= 1.5%，5 日涨幅 < 3%，上涨家数占比 >= 55%，今日成交额 >= 5 日均额 |
    | ``ebbing``   | 5 日涨幅 >= 3%，但今日转跌（涨幅 < 0）                              |
    | ``freezing`` | 5 日涨幅 <= -3%，上涨家数占比 <= 35%                                |
    | ``neutral``  | 其余情况；缺 5 日涨幅（无历史）时一律 ``neutral``，不做猜测          |

    ``rising`` is checked before ``ebbing`` because a board that is up on the
    day has not ebbed yet even if its 5-day gain is already large.
    """
    chg_5d = _num(metrics.get("chg_5d"))
    if chg_5d is None:
        return "neutral"

    change_pct = _num(metrics.get("change_pct"))
    breadth = _ratio(metrics.get("breadth"))
    amount = _num(metrics.get("amount"))
    amount_ma5 = _num(metrics.get("amount_ma5"))
    if change_pct is None:
        return "neutral"

    if chg_5d >= PHASE_RISING_CHG_5D and change_pct >= 0 and (breadth or 0) >= PHASE_RISING_BREADTH:
        return "rising"
    if (
        change_pct >= PHASE_IGNITING_CHANGE
        and chg_5d < PHASE_RISING_CHG_5D
        and (breadth or 0) >= PHASE_RISING_BREADTH
        and amount is not None
        and amount_ma5 is not None
        and amount >= amount_ma5
    ):
        return "igniting"
    if chg_5d >= PHASE_RISING_CHG_5D and change_pct < 0:
        return "ebbing"
    if chg_5d <= PHASE_FREEZING_CHG_5D and breadth is not None and breadth <= PHASE_FREEZING_BREADTH:
        return "freezing"
    return "neutral"


def compute_board_metrics(
    board: Dict[str, Any],
    bars: Optional[List[Dict[str, Any]]],
    *,
    history_summary: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Merge one board snapshot row with its daily-bar history into one dict.

    ``board`` carries the day's facts (change, amount, rise/fall counts, money
    flow when the feed exposes it); ``bars``/``history_summary`` carry the
    multi-period view. Missing inputs stay ``None`` rather than being replaced
    by zero, so the caller can tell "flat" from "unknown".
    """
    row = dict(board or {})
    rows = [bar for bar in (bars or []) if isinstance(bar, dict)]
    summary = dict(history_summary) if history_summary else _summary_from_bars(rows)

    change_pct = _num(row.get("change_pct"))
    amount = _num(row.get("amount"))
    if amount is None:
        amount_yi = _num(row.get("amount_yi"))
        amount = amount_yi * 1e8 if amount_yi is not None else None

    rise = _num(row.get("rise_count"))
    fall = _num(row.get("fall_count"))
    flat = _num(row.get("flat_count"))
    breadth = _ratio(row.get("breadth"))
    if breadth is None and rise is not None and fall is not None and (rise + fall) > 0:
        breadth = rise / (rise + fall)

    main_net_inflow = _num(row.get("main_net_inflow"))
    if main_net_inflow is None:
        main_net_inflow_yi = _num(row.get("main_net_inflow_yi"))
        main_net_inflow = main_net_inflow_yi * 1e8 if main_net_inflow_yi is not None else None
    main_inflow_pct = _num(row.get("main_inflow_pct"))
    if main_net_inflow is None and main_inflow_pct is not None and amount:
        main_net_inflow = main_inflow_pct / 100.0 * amount
    if main_inflow_pct is None and main_net_inflow is not None and amount:
        main_inflow_pct = round(main_net_inflow / amount * 100, 2)

    amount_ma5 = _num(summary.get("amount_ma5"))
    amount_ratio_5d = round(amount / amount_ma5, 3) if amount and amount_ma5 and amount_ma5 > 0 else None

    metrics: Dict[str, Any] = {
        "bk_code": str(row.get("bk_code") or ""),
        "name": str(row.get("name") or ""),
        "change_pct": change_pct,
        "amount": amount,
        "amount_yi": round(amount / 1e8, 2) if amount is not None else None,
        "turnover_rate": _num(row.get("turnover_rate")),
        "rise_count": int(rise) if rise is not None else None,
        "fall_count": int(fall) if fall is not None else None,
        "flat_count": int(flat) if flat is not None else None,
        "breadth": round(breadth, 4) if breadth is not None else None,
        "main_net_inflow": main_net_inflow,
        "main_inflow_pct": main_inflow_pct,
        "main_net_inflow_yi": round(main_net_inflow / 1e8, 2) if main_net_inflow is not None else None,
        "leader_code": str(row.get("leader_code") or ""),
        "leader_stock": str(row.get("leader_stock") or ""),
        "leader_change_pct": _num(row.get("leader_change_pct")),
        "chg_5d": _num(summary.get("chg_5d")),
        "chg_10d": _num(summary.get("chg_10d")),
        # A day count, not a measurement: keep it an int so the UI never renders
        # "up 4.0 days".
        "rise_days_5d": _int_or_none(summary.get("rise_days_5d")),
        "amount_ma5": amount_ma5,
        "turnover_ma5": _num(summary.get("turnover_ma5")),
        "volatility_5d": _num(summary.get("volatility_5d")),
        "amount_ratio_5d": amount_ratio_5d,
        "bars_count": int(_num(summary.get("bars_count")) or len(rows)),
        "last_date": str(summary.get("last_date") or ""),
    }
    phase = classify_board_phase(metrics)
    metrics["phase"] = phase
    metrics["phase_label"] = PHASE_LABELS[phase]
    metrics["activity_label"] = _board_activity_label(amount, amount_ma5)
    # History is what makes a phase decision possible at all.
    metrics["metrics_available"] = metrics["chg_5d"] is not None
    return metrics


def summarize_bars_fallback(bars: Optional[List[Dict[str, Any]]]) -> Dict[str, Any]:
    """Public alias of the local summary formula (used when the data layer lacks one)."""
    return _summary_from_bars(bars)


def median_of(values: List[Optional[float]]) -> Optional[float]:
    """Median of the usable (non-``None``) values, or ``None`` when empty."""
    usable = sorted(item for item in values if item is not None)
    if not usable:
        return None
    middle = len(usable) // 2
    if len(usable) % 2:
        return usable[middle]
    return (usable[middle - 1] + usable[middle]) / 2.0


def compute_stock_activity(
    quote: Dict[str, Any],
    *,
    board_turnover_median: Optional[float],
    board_amount_median: Optional[float],
) -> Dict[str, Any]:
    """Score how actively money is trading one stock inside its board.

    The comparison is always *relative to its own board*: 8% turnover means
    nothing without knowing the board's median, and comparing a 300B-cap board
    with a 3B-cap board would just rank by size.

    ``activity_score`` (0-100) mixes four relative signals, each clamped so a
    single extreme value cannot carry the score:

    - turnover vs board median (35)
    - amount vs board median (25)
    - volume ratio vs 1.0 (20)
    - main net inflow as a share of turnover (20)
    """
    row = dict(quote or {})
    turnover = _num(row.get("turnover_rate"))
    amount = _num(row.get("amount"))
    if amount is None:
        amount_yi = _num(row.get("amount_yi"))
        amount = amount_yi * 1e8 if amount_yi is not None else None
    volume_ratio = _num(row.get("volume_ratio"))

    turnover_ratio = None
    if turnover is not None and board_turnover_median and board_turnover_median > 0:
        turnover_ratio = round(turnover / board_turnover_median, 3)

    amount_ratio = None
    if amount is not None and board_amount_median and board_amount_median > 0:
        amount_ratio = round(amount / board_amount_median, 3)

    main_net_inflow = _num(row.get("main_net_inflow"))
    main_inflow_pct = _num(row.get("main_inflow_pct"))
    if main_inflow_pct is None and main_net_inflow is not None and amount:
        main_inflow_pct = round(main_net_inflow / amount * 100, 2)
    if main_net_inflow is None and main_inflow_pct is not None and amount:
        main_net_inflow = main_inflow_pct / 100.0 * amount

    score = 0.0
    if turnover_ratio is not None:
        score += _clamp(turnover_ratio / 1.5, 0.0, 1.0) * ACTIVITY_TURNOVER_WEIGHT
    if amount_ratio is not None:
        score += _clamp(amount_ratio / 1.5, 0.0, 1.0) * ACTIVITY_AMOUNT_WEIGHT
    if volume_ratio is not None:
        score += _clamp(volume_ratio / 2.0, 0.0, 1.0) * ACTIVITY_VOLUME_WEIGHT
    if main_inflow_pct is not None:
        score += _clamp((main_inflow_pct + 2.0) / 12.0, 0.0, 1.0) * ACTIVITY_INFLOW_WEIGHT
    score = round(_clamp(score, 0.0, 100.0), 2)

    if turnover_ratio is None and amount_ratio is None and volume_ratio is None and main_inflow_pct is None:
        label = ACTIVITY_UNKNOWN
    elif score >= 70:
        label = ACTIVITY_LABELS[0]
    elif score >= 50:
        label = ACTIVITY_LABELS[1]
    elif score >= 30:
        label = ACTIVITY_LABELS[2]
    else:
        label = ACTIVITY_LABELS[3]

    return {
        "turnover_ratio_to_board": turnover_ratio,
        "amount_ratio_to_board": amount_ratio,
        "main_net_inflow": main_net_inflow,
        "main_inflow_pct": main_inflow_pct,
        "volume_ratio": volume_ratio,
        "turnover_rate": turnover,
        "amount": amount,
        "activity_score": score,
        "activity_label": label,
    }


def judge_chase_risk(quote: Dict[str, Any]) -> Dict[str, Any]:
    """Judge whether buying this stock *now* is chasing an already-run price.

    Heuristic, explainable, not fitted. Inputs are all intraday facts:

    - ``open_dev`` = (price - open) / open * 100 -- how much of today's move a
      buyer has already missed by buying at the current price.
    - ``amplitude`` = (high - low) / price * 100 -- how violent the session was.
    - ``close_position`` = (price - low) / (high - low) -- where price sits in
      the day's range (1 = at the high).

    Decision order (risk control beats thesis):

    1. amplitude >= 9% -> ``high`` and ``avoid``: the day is uncontrollable.
    2. change >= 7% and close_position >= 0.9 -> ``high`` and ``avoid``: the
       stock is at/near limit-up, an entry cannot be filled at a sane price.
    3. close_position <= 0.4 with a positive day -> ``avoid`` (fade): buyers
       were overwhelmed into the close.
    4. open_dev >= 5% -> ``high``; >= 3% -> ``medium``.
    5. -3% <= change <= 2% and turnover at/above the board median -> ``dip``.
    6. change > 0, close_position >= 0.75, volume_ratio >= 1.2 -> ``breakout``.
    7. otherwise ``chase`` when the day is already up, else ``avoid``.

    ``estimated_premium_pct`` = ``open_dev * 0.5 + amplitude * 0.3``: half of
    the missed move plus a third of the day's range, i.e. a rough "how much
    worse is my entry than an intraday reference" number, not a forecast.
    """
    row = dict(quote or {})
    price = _num(row.get("price"))
    open_price = _num(row.get("open_price"))
    high = _num(row.get("high"))
    low = _num(row.get("low"))
    change = _num(row.get("change_pct"))
    turnover = _num(row.get("turnover_rate"))
    volume_ratio = _num(row.get("volume_ratio"))
    turnover_median = _num(row.get("board_turnover_median"))

    if change is None and price is None:
        return {
            "chase_risk": "medium",
            "chase_score": 50.0,
            "chase_reasons": ["缺少当日行情，无法判断追高风险"],
            "estimated_premium_pct": None,
            "suitable": False,
            "best_entry": "avoid",
        }

    open_dev = None
    if price is not None and open_price and open_price > 0:
        open_dev = (price - open_price) / open_price * 100.0

    amplitude = _num(row.get("amplitude"))
    if amplitude is None and high is not None and low is not None and price:
        amplitude = (high - low) / price * 100.0

    close_pos = None
    if high is not None and low is not None and price is not None and high > low:
        close_pos = _clamp((price - low) / (high - low), 0.0, 1.0)

    change = change if change is not None else 0.0
    reasons: List[str] = []

    chase_score = 0.0
    chase_score += _clamp((open_dev or 0.0) / 10.0, 0.0, 1.0) * 50.0
    chase_score += _clamp((amplitude or 0.0) / 12.0, 0.0, 1.0) * 30.0
    chase_score += _clamp(max(change, 0.0) / 10.0, 0.0, 1.0) * 20.0
    chase_score = round(_clamp(chase_score, 0.0, 100.0), 2)

    premium = None
    if open_dev is not None or amplitude is not None:
        premium = round((open_dev or 0.0) * 0.5 + (amplitude or 0.0) * 0.3, 2)

    risk = "low"
    entry = "breakout"
    suitable = True

    if amplitude is not None and amplitude >= CHASE_AMPLITUDE_AVOID:
        risk, entry, suitable = "high", "avoid", False
        reasons.append(f"日内振幅 {amplitude:.1f}%，方向不可控")
    elif change >= CHASE_LIMIT_UP_CHANGE and close_pos is not None and close_pos >= CHASE_LIMIT_UP_CLOSE_POS:
        risk, entry, suitable = "high", "avoid", False
        reasons.append(f"已涨 {change:.1f}% 且收在日内高位，接近涨停难以有效买入")
    elif close_pos is not None and close_pos <= CHASE_FADE_CLOSE_POS and change > 0:
        risk = "high" if (open_dev or 0.0) >= CHASE_OPEN_DEV_MEDIUM else "medium"
        entry, suitable = "avoid", False
        reasons.append(f"冲高回落，收盘位于日内 {close_pos:.0%} 位置")
    elif open_dev is not None and open_dev >= CHASE_OPEN_DEV_HIGH:
        risk, entry, suitable = "high", "chase", False
        reasons.append(f"较开盘已拉升 {open_dev:.1f}%，当前买入属于追高")
    elif open_dev is not None and open_dev >= CHASE_OPEN_DEV_MEDIUM:
        risk, entry, suitable = "medium", "chase", False
        reasons.append(f"较开盘已拉升 {open_dev:.1f}%，追高溢价偏高")
    elif (
        DIP_CHANGE_MIN <= change <= DIP_CHANGE_MAX
        and turnover is not None
        and turnover_median is not None
        and turnover >= turnover_median
    ):
        entry = "dip"
        reasons.append(f"涨幅 {change:.1f}% 处于低位区间且换手高于板块中位数，可回踩低吸")
    elif change > 0 and close_pos is not None and close_pos >= BREAKOUT_CLOSE_POS and (
        volume_ratio or 0.0
    ) >= BREAKOUT_VOLUME_RATIO:
        entry = "breakout"
        reasons.append(
            f"收于日内 {close_pos:.0%} 位置且量比 {volume_ratio:.1f}，属放量突破"
        )
    elif change > 2.0:
        risk, entry, suitable = "medium", "chase", False
        reasons.append(f"已涨 {change:.1f}% 但收盘位置不足，形态偏追高")
    elif change <= -3.0:
        risk, entry, suitable = "medium", "avoid", False
        reasons.append(f"跌幅 {change:.1f}%，弱势中不做左侧买入")
    else:
        risk, entry, suitable = "low", "dip", True
        reasons.append(f"涨幅 {change:.1f}% 波动有限，可作为低吸观察对象")

    if risk == "high":
        suitable = False
    if premium is not None and premium >= 4.0 and entry in ("chase", "breakout"):
        reasons.append(f"预估追高溢价 {premium:.1f}%，回本难度大")

    return {
        "chase_risk": risk,
        "chase_score": chase_score,
        "chase_reasons": reasons,
        "estimated_premium_pct": premium,
        "suitable": bool(suitable and entry != "avoid"),
        "best_entry": entry,
    }


def compute_stock_trend(stock_bars: Optional[List[Dict[str, Any]]]) -> Dict[str, Any]:
    """Trend facts from a stock's daily bars (5d/10d change, MA5/MA20, range)."""
    empty = {
        "chg_5d": None,
        "chg_10d": None,
        "ma5": None,
        "ma20": None,
        "price_vs_ma20_pct": None,
        "pct_in_20d_range": None,
        "rise_days_5d": None,
        "bars_count": 0,
    }
    rows = [bar for bar in (stock_bars or []) if isinstance(bar, dict)]
    closes = [_num(bar.get("close")) for bar in rows]
    closes = [item for item in closes if item is not None and item > 0]
    if not closes:
        return empty

    last = closes[-1]
    ma5 = _mean(closes[-5:]) if len(closes) >= 5 else None
    ma20 = _mean(closes[-20:]) if len(closes) >= 20 else None
    window = closes[-20:]
    high_20 = max(window)
    low_20 = min(window)
    pct_in_range = (
        round((last - low_20) / (high_20 - low_20) * 100, 2) if high_20 > low_20 else None
    )
    recent_changes = [_num(bar.get("change_pct")) for bar in rows[-5:]]
    rise_days = (
        sum(1 for item in recent_changes if item is not None and item > 0)
        if any(item is not None for item in recent_changes)
        else None
    )
    return {
        "chg_5d": round((last / closes[-6] - 1) * 100, 2) if len(closes) >= 6 else None,
        "chg_10d": round((last / closes[-11] - 1) * 100, 2) if len(closes) >= 11 else None,
        "ma5": round(ma5, 2) if ma5 is not None else None,
        "ma20": round(ma20, 2) if ma20 is not None else None,
        "price_vs_ma20_pct": round((last / ma20 - 1) * 100, 2) if ma20 else None,
        "pct_in_20d_range": pct_in_range,
        "rise_days_5d": rise_days,
        "bars_count": len(closes),
    }


def build_board_multi_period(
    bk_codes: List[str],
    *,
    limit: int = 120,
    budget_seconds: Optional[float] = None,
    as_of: Optional[str] = None,
) -> Dict[str, Any]:
    """Fetch daily bars for many boards in one data-layer call.

    ``budget_seconds`` is forwarded as the data layer's own time budget so it
    returns *partial* results before the HTTP caller gives up. Without it the
    batch would run to its internal cap and be abandoned, losing boards that
    had already succeeded.

    Returns ``{}`` (never raises) when the data layer is unavailable, so every
    caller can degrade to "only today's snapshot" instead of failing a page.
    """
    codes = [str(code).strip().upper() for code in (bk_codes or []) if str(code).strip()]
    if not codes:
        return {}
    try:
        from src.data_service import board_history
    except Exception as exc:  # noqa: BLE001 - data layer is optional at import time
        logger.warning("board history module unavailable: %s", exc)
        return {}

    batch = getattr(board_history, "fetch_board_daily_batch", None)
    summarize = getattr(board_history, "summarize_bars", None)
    if not callable(batch):
        logger.warning("board_daily_batch is not implemented by the data layer yet")
        return {}

    kwargs: Dict[str, Any] = {"limit": limit, "market": "cn"}
    if as_of:
        kwargs["as_of"] = str(as_of).strip()
    if budget_seconds is not None and budget_seconds > 0:
        kwargs["total_budget_seconds"] = float(budget_seconds)
    # Board names and member lists feed the fallback chain. Without them the
    # data layer can only try Eastmoney, which is unreachable in some networks,
    # so every board would come back empty.
    names, constituents = _board_fallback_inputs(codes)
    if names:
        kwargs["board_names"] = names
    if constituents:
        kwargs["board_constituents"] = constituents
    try:
        result = batch(codes, **kwargs)
    except TypeError:
        # The data layer may not accept the optional keywords yet.
        try:
            result = batch(codes, limit=limit)
        except Exception as exc:  # noqa: BLE001 - degrade to snapshot-only
            logger.warning("board daily batch failed: %s", exc)
            return {}
    except Exception as exc:  # noqa: BLE001 - degrade to snapshot-only
        logger.warning("board daily batch failed: %s", exc)
        return {}
    if not isinstance(result, dict):
        return {}

    series = dict(result.get("series") or {})
    summaries = dict(result.get("summaries") or {})
    for bk_code, bars in series.items():
        current = summaries.get(bk_code)
        if current:
            continue
        summary = None
        if callable(summarize):
            try:
                summary = summarize(bars)
            except Exception as exc:  # noqa: BLE001 - fall back to the local formula
                logger.warning("summarize_bars failed for %s: %s", bk_code, exc)
        summaries[bk_code] = summary or _summary_from_bars(bars)

    return {
        "ok": bool(series),
        "as_of": result.get("as_of"),
        "settled": result.get("settled"),
        "series": series,
        "summaries": summaries,
        "errors": result.get("errors") or {},
        "source_counts": result.get("source_counts") or {},
        "mixed_sources": bool(result.get("mixed_sources")),
        "degraded": bool(result.get("degraded")),
        "source_note": str(result.get("source_note") or ""),
    }


def _board_fallback_inputs(
    codes: List[str],
) -> tuple[Dict[str, str], Dict[str, List[str]]]:
    """Board names and member lists for the THS / aggregate fallbacks.

    Both fallbacks need something the BK code alone cannot provide: the THS
    index is addressed by board name, and the aggregate needs the member list.
    Lookups come from the local Shenwan snapshot, so this costs no network.
    """
    try:
        from src.services.industry.sw_taxonomy import get_taxonomy

        taxonomy = get_taxonomy()
    except Exception as exc:  # noqa: BLE001 - fallbacks are optional
        logger.warning("industry taxonomy unavailable for board fallbacks: %s", exc)
        return {}, {}
    if not taxonomy.is_loaded:
        return {}, {}

    by_bk = {str(item.bk_code or "").strip().upper(): item for item in taxonomy.industries.values()}
    names: Dict[str, str] = {}
    constituents: Dict[str, List[str]] = {}
    for code in codes:
        industry = by_bk.get(code)
        if industry is None:
            continue
        if industry.l3:
            names[code] = industry.l3
        stocks = [
            str(stock.get("code") or "").strip()
            for stock in (taxonomy.constituents_of(industry.l3_code) or [])
        ]
        stocks = [code_item for code_item in stocks if code_item]
        if stocks:
            constituents[code] = stocks
    return names, constituents


__all__ = [
    "ACTIVITY_LABELS",
    "ACTIVITY_UNKNOWN",
    "BEST_ENTRY_LABELS",
    "BOARD_ACTIVITY_ACTIVE",
    "BOARD_ACTIVITY_QUIET",
    "BOARD_ACTIVITY_STEADY",
    "BOARD_ACTIVITY_UNKNOWN",
    "BOARD_PHASES",
    "CHASE_RISK_LABELS",
    "PHASE_LABELS",
    "build_board_multi_period",
    "classify_board_phase",
    "compute_board_metrics",
    "compute_stock_activity",
    "compute_stock_trend",
    "judge_chase_risk",
]
