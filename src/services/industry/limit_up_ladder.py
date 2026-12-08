# -*- coding: utf-8 -*-
"""Limit-up ladder: group one day's limit-up pool by consecutive-board height.

Everything here is a pure function over the rows returned by the limit-up pool
fetcher (``code, name, change_pct, price, amount, turnover_rate, seal_amount,
first_limit_time, last_limit_time, break_count, limit_stat,
consecutive_boards, industry``). No I/O happens in this module, so the layering
and the scoring can be tested without a network or a data source.

Two judgements are heuristics and are documented as such:

- :func:`classify_boards` -- the board shape (一字 / T字 / 普通 / 炸板). The pool
  payload carries no open/high/low, so the shape is inferred from the two seal
  times and the break count. Anything the fields cannot decide stays
  ``normal`` instead of being guessed.
- :func:`_seal_strength` -- a 0-100 "how solid is this seal" score built from
  the seal-amount/amount ratio, the break count and the seal time. It is a
  hand-tuned heuristic, not a fitted model.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from src.core.trading_calendar import get_market_now

# At most this many levels are returned. The cap trims the deepest tail only;
# ``max_level`` and ``distribution`` stay derived from the full pool so a
# truncated ladder is visibly truncated instead of silently rewritten.
LADDER_MAX_LEVELS = 12

BOARD_TYPE_YIZI = "yizi"
BOARD_TYPE_T_WORD = "t_word"
BOARD_TYPE_NORMAL = "normal"
BOARD_TYPE_BROKEN = "broken"

DEGRADED_PREVIOUS_POOL_UNAVAILABLE = "previous_pool_unavailable"

# Seal-strength components. Sum of the two weights (55 + 40) is the practical
# ceiling; the break penalty is subtracted afterwards and the result is clamped.
STRENGTH_RATIO_WEIGHT = 55.0
STRENGTH_TIME_WEIGHT = 40.0
# Seal amount / turnover at or above this is treated as a full-score seal.
STRENGTH_RATIO_FULL = 0.5
STRENGTH_BREAK_PENALTY = 8.0
STRENGTH_BREAK_PENALTY_CAP = 30.0
# Neutral score for the time component when the seal time is missing: unknown
# timing must not read as "sealed at the open" or as "sealed at the close".
STRENGTH_TIME_NEUTRAL = STRENGTH_TIME_WEIGHT / 2

# A-share continuous session boundaries, in the HHMM form a seal time maps to.
# A seal at or before the open was already locked when the session started;
# that is the only shape hint available and it is never treated as a verdict.
_MORNING_OPEN = 930
_MORNING_CLOSE = 1130
_AFTERNOON_OPEN = 1300
# The continuous session is 120 morning + 120 afternoon minutes.
_SESSION_MINUTES = 240

INDUSTRY_TOP_N = 5


def _num(value: Any) -> Optional[float]:
    """Parse a numeric field, mapping blanks and booleans to ``None``."""
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, str):
            text = value.strip()
            if text in ("", "-", "--", "None", "nan"):
                return None
            value = text
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return None if parsed != parsed else parsed


def _int(value: Any) -> Optional[int]:
    parsed = _num(value)
    return int(parsed) if parsed is not None else None


def _yi(value: Optional[float]) -> Optional[float]:
    return None if value is None else round(value / 1e8, 2)


def _hhmmss(value: Any) -> str:
    """Normalize a seal time to a zero-padded ``HHMMSS`` string, else ``""``."""
    if value is None:
        return ""
    text = str(value).strip()
    if text in ("", "-", "--", "nan", "None"):
        return ""
    if ":" in text:
        parts = text.split(":")
        try:
            hour = int(parts[0])
            minute = int(parts[1]) if len(parts) > 1 else 0
            second = int(parts[2]) if len(parts) > 2 else 0
        except (TypeError, ValueError):
            return ""
        return f"{hour:02d}{minute:02d}{second:02d}"
    digits = "".join(ch for ch in text if ch.isdigit())
    if not digits:
        return ""
    return digits.zfill(6)


def _minutes_between(start_clock: int, end_clock: int) -> int:
    """Wall-clock minutes from ``start_clock`` to ``end_clock`` (both HHMM)."""
    start_hour, start_minute = divmod(start_clock, 100)
    end_hour, end_minute = divmod(end_clock, 100)
    return (end_hour * 60 + end_minute) - (start_hour * 60 + start_minute)


def _clock_of(hhmmss: str) -> int:
    """``HHMMSS`` -> ``HHMM``, the form the session boundaries are written in."""
    return int(hhmmss[0:2]) * 100 + int(hhmmss[2:4])


def _session_minutes(hhmmss: str) -> Optional[int]:
    """Minutes into the 240-minute continuous session for ``HHMMSS``.

    ``None`` means the time is missing or malformed, which the caller must
    treat as "unknown timing", not as an early seal.
    """
    if len(hhmmss) != 6 or not hhmmss.isdigit():
        return None
    clock = _clock_of(hhmmss)
    if clock <= _MORNING_OPEN:
        return 0
    if clock <= _MORNING_CLOSE:
        return _minutes_between(_MORNING_OPEN, clock)
    if clock < _AFTERNOON_OPEN:
        return _SESSION_MINUTES // 2
    elapsed = _SESSION_MINUTES // 2 + _minutes_between(_AFTERNOON_OPEN, clock)
    return max(0, min(_SESSION_MINUTES, elapsed))


def _boards(stock: Dict[str, Any]) -> tuple[int, Any]:
    """Return ``(boards_for_ladder, raw_value)``.

    The pool can omit ``consecutive_boards``. A missing value means "first
    board" for the ladder, but the raw value is kept on the row so the caller
    can tell a real 1 from an unknown.
    """
    raw = stock.get("consecutive_boards")
    parsed = _int(raw)
    if parsed is None or parsed < 1:
        return 1, raw
    return parsed, raw


def classify_boards(stock: Dict[str, Any]) -> str:
    """Classify the board shape from the pool fields only.

    Rules, in evaluation order:

    - ``broken`` -- ``break_count > 0`` and no ``last_limit_time``: it was hit
      at least once and never re-sealed, so it is not holding the limit. This
      is the conservative reading; a row in the limit-up pool without a re-seal
      time is reported as broken instead of as a board.
    - ``yizi`` -- the first seal is at/inside the opening auction
      (``<= 09:30:00``), ``break_count == 0`` and ``last_limit_time`` equals
      ``first_limit_time`` (never re-opened). The payload has no open/high/low,
      so a seal this early that was never broken is the closest available
      evidence; a small number of "open then seal within a minute" boards are
      counted here too.
    - ``t_word`` -- the first seal is at/inside the opening auction, it was
      broken at least once and re-sealed: the shape of a T.
    - ``normal`` -- everything else, including rows whose seal times are
      missing. Unknown shapes are not guessed.
    """
    first = _hhmmss(stock.get("first_limit_time"))
    last = _hhmmss(stock.get("last_limit_time"))
    break_count = _int(stock.get("break_count")) or 0

    if break_count > 0 and not last:
        return BOARD_TYPE_BROKEN

    early_seal = bool(first) and _clock_of(first) <= _MORNING_OPEN
    if early_seal and break_count == 0 and first == last:
        return BOARD_TYPE_YIZI
    if early_seal and break_count > 0 and last:
        return BOARD_TYPE_T_WORD
    return BOARD_TYPE_NORMAL


def _seal_strength(
    seal_amount: Optional[float],
    amount: Optional[float],
    break_count: int,
    first_limit_time: str,
) -> float:
    """Heuristic 0-100 seal strength. This is NOT a fitted model.

    Components:

    - **seal-amount ratio** (0-55): ``seal_amount / amount``, a full score at
      ``STRENGTH_RATIO_FULL`` (0.5) and linear below it. A large seal against a
      small turnover means buyers absorbed the float at the limit. Missing or
      zero input contributes nothing rather than an assumed value.
    - **seal timing** (0-40): ``first_limit_time`` placed on the 240-minute
      continuous session, 40 for a seal at the open and 0 for a seal at the
      close. A missing seal time scores the neutral middle (20).
    - **break penalty**: ``-8`` per break, capped at ``-30``.

    The sum is clamped to 0..100 and rounded to one decimal.
    """
    points = 0.0

    if seal_amount is not None and amount is not None and seal_amount > 0 and amount > 0:
        ratio = seal_amount / amount
        points += min(ratio, STRENGTH_RATIO_FULL) / STRENGTH_RATIO_FULL * STRENGTH_RATIO_WEIGHT

    elapsed = _session_minutes(first_limit_time)
    if elapsed is None:
        points += STRENGTH_TIME_NEUTRAL
    else:
        points += max(0.0, min(1.0, 1.0 - elapsed / _SESSION_MINUTES)) * STRENGTH_TIME_WEIGHT

    points -= min(STRENGTH_BREAK_PENALTY_CAP, STRENGTH_BREAK_PENALTY * max(0, int(break_count)))
    return round(max(0.0, min(100.0, points)), 1)


def level_row(stock: Dict[str, Any]) -> Dict[str, Any]:
    """One ladder row: the pool fields plus the derived board shape and strength."""
    boards, raw_boards = _boards(stock)
    first = _hhmmss(stock.get("first_limit_time"))
    last = _hhmmss(stock.get("last_limit_time"))
    break_count = _int(stock.get("break_count")) or 0
    seal_amount = _num(stock.get("seal_amount"))
    amount = _num(stock.get("amount"))
    board_type = classify_boards(stock)

    return {
        "code": str(stock.get("code") or "").strip(),
        "name": str(stock.get("name") or "").strip(),
        "price": _num(stock.get("price")),
        "change_pct": _num(stock.get("change_pct")),
        "consecutive_boards": boards,
        "consecutive_boards_raw": raw_boards,
        "industry": str(stock.get("industry") or "").strip(),
        "seal_amount_yi": _yi(seal_amount),
        "break_count": break_count,
        "first_limit_time": first,
        "last_limit_time": last,
        "turnover_rate": _num(stock.get("turnover_rate")),
        "amount_yi": _yi(amount),
        "limit_stat": str(stock.get("limit_stat") or "").strip(),
        "board_type": board_type,
        "is_yizi": board_type == BOARD_TYPE_YIZI,
        "seal_strength": _seal_strength(seal_amount, amount, break_count, first),
    }


def _rows(pool: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    return [level_row(stock) for stock in (pool or []) if isinstance(stock, dict)]


def _top_industries(stocks: List[Dict[str, Any]], limit: int = INDUSTRY_TOP_N) -> List[Dict[str, Any]]:
    """Industry distribution of one level, largest first, then by name."""
    counts: Dict[str, int] = {}
    for stock in stocks:
        name = str(stock.get("industry") or "").strip()
        if name:
            counts[name] = counts.get(name, 0) + 1
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return [{"name": name, "count": count} for name, count in ordered[:limit]]


def _average(values: List[float]) -> float:
    if not values:
        return 0.0
    return round(sum(values) / len(values), 1)


def promotion_stats(
    current: List[Dict[str, Any]],
    previous: Optional[List[Dict[str, Any]]],
) -> Dict[str, Any]:
    """Yesterday -> today promotion, the part of the ladder that carries signal.

    A stock counts as promoted when its code appears in yesterday's pool and
    today's ``consecutive_boards`` is exactly yesterday's + 1. Because the
    ladder needs yesterday's pool, ``available`` is ``False`` whenever that pool
    is missing or empty: the caller reports that instead of inventing a rate.
    """
    current_rows = _rows(current)
    previous_rows = _rows(previous)

    highest: Optional[Dict[str, Any]] = None
    if current_rows:
        top = max(current_rows, key=lambda row: (row["consecutive_boards"], row["seal_strength"]))
        highest = {
            "code": top["code"],
            "name": top["name"],
            "level": top["consecutive_boards"],
        }

    if not previous_rows:
        return {
            "available": False,
            "promotion_rate": 0.0,
            "promoted": 0,
            "failed": 0,
            "by_level": [],
            "highest_successor": highest,
        }

    today_boards = {row["code"]: row["consecutive_boards"] for row in current_rows if row["code"]}
    totals: Dict[int, int] = {}
    promoted_by_level: Dict[int, int] = {}
    promoted = 0
    for row in previous_rows:
        level = row["consecutive_boards"]
        totals[level] = totals.get(level, 0) + 1
        if today_boards.get(row["code"]) == level + 1:
            promoted += 1
            promoted_by_level[level] = promoted_by_level.get(level, 0) + 1

    total = len(previous_rows)
    return {
        "available": True,
        "promotion_rate": round(promoted / total, 4),
        "promoted": promoted,
        "failed": total - promoted,
        "by_level": [
            {
                "from": level,
                "to": level + 1,
                "total": totals[level],
                "promoted": promoted_by_level.get(level, 0),
                "rate": round(promoted_by_level.get(level, 0) / totals[level], 4),
            }
            for level in sorted(totals)
        ],
        "highest_successor": highest,
    }


def _as_of_date() -> str:
    return get_market_now("cn").date().isoformat()


def build_ladder(
    pool: List[Dict[str, Any]],
    *,
    previous_pool: Optional[List[Dict[str, Any]]] = None,
    as_of: str = "",
) -> Dict[str, Any]:
    """Build the whole ladder from one day's limit-up pool.

    At most :data:`LADDER_MAX_LEVELS` levels are returned, highest first. The
    cap only ever trims the deepest tail: ``max_level`` and ``distribution``
    stay derived from the full pool, so a truncated ladder is still visibly
    truncated instead of silently rewritten. Each row keeps its true
    ``consecutive_boards``. ``as_of`` defaults to the current A-share trade
    date. An empty pool is a valid answer (``ok=True`` with no levels), never
    an error.
    """
    rows = _rows(pool)

    buckets: Dict[int, List[Dict[str, Any]]] = {}
    for row in rows:
        buckets.setdefault(row["consecutive_boards"], []).append(row)

    levels: List[Dict[str, Any]] = []
    for level in sorted(buckets, reverse=True)[:LADDER_MAX_LEVELS]:
        stocks = sorted(buckets[level], key=lambda row: -row["seal_strength"])
        levels.append(
            {
                "level": level,
                "count": len(stocks),
                "stocks": stocks,
                "avg_seal_strength": _average([row["seal_strength"] for row in stocks]),
                "industries": _top_industries(stocks),
            }
        )

    promotion = promotion_stats(pool or [], previous_pool)
    degraded: List[str] = []
    if not promotion.get("available"):
        degraded.append(DEGRADED_PREVIOUS_POOL_UNAVAILABLE)

    return {
        "ok": True,
        "as_of": as_of or _as_of_date(),
        "total": len(rows),
        "levels": levels,
        "max_level": max(buckets) if buckets else 0,
        "distribution": {str(level): len(buckets[level]) for level in sorted(buckets)},
        "promotion": promotion,
        "broken_count": sum(1 for row in rows if row["board_type"] == BOARD_TYPE_BROKEN),
        "yizi_count": sum(1 for row in rows if row["is_yizi"]),
        "degraded": degraded,
    }


__all__ = [
    "BOARD_TYPE_BROKEN",
    "BOARD_TYPE_NORMAL",
    "BOARD_TYPE_T_WORD",
    "BOARD_TYPE_YIZI",
    "DEGRADED_PREVIOUS_POOL_UNAVAILABLE",
    "LADDER_MAX_LEVELS",
    "build_ladder",
    "classify_boards",
    "level_row",
    "promotion_stats",
]
