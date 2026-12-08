# -*- coding: utf-8 -*-
"""首板池构建：三层过滤（10cm 域 / 一字板 / 流通市值上限 60 亿）。

阈值与判定顺序照搬参考实现的 ``universe.py`` / ``dragon_features.py`` /
``cap_volume_limit.py`` / ``break_cohort.py``：

1. 涨停池里 ``consecutive_boards == 1`` 且属于 10cm 统计域（剔除 ST、北交所、
   创业板/科创板 20cm）；
2. 剔除一字板首板（无法在次日竞价拿到筹码，一进二无从谈起）；
3. 按固定 60 亿流通市值上限过滤（规则包即按该上限拟合）。

池行字段兼容 DSA 的 ``api/v1/endpoints/ladder.py`` 输出（``consecutive_boards`` /
``first_limit_time`` / ``name`` / ``industry``）与参考实现的短名（``lbc`` / ``fbt``
/ ``n`` / ``hybk``），前者优先。
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

FBT_YIZI_AUCTION = 92500
UNKNOWN_INDUSTRY = "未知"

CAP_MAX_YI = 60.0


# ---------------------------------------------------------------------------
# pool row accessors
# ---------------------------------------------------------------------------


def code_of(row: Dict[str, Any]) -> str:
    return str(row.get("code") or row.get("c") or "").strip().zfill(6)


def name_of(row: Dict[str, Any]) -> str:
    return str(row.get("name") or row.get("n") or "").strip()


def lbc_of(row: Dict[str, Any]) -> int:
    """连板数（lbc / consecutive_boards）；缺失视为首板。"""
    value = row.get("consecutive_boards")
    if value in (None, ""):
        value = row.get("lbc")
    if value in (None, ""):
        return 1
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 1


def fbt_of(row: Dict[str, Any]) -> int:
    """首次封板时间，归一为 HHMMSS 整数；缺失返回 999999（排序时永远垫底）。"""
    raw = row.get("first_limit_time")
    if raw in (None, ""):
        raw = row.get("fbt")
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if not digits:
        return 999999
    try:
        return int(digits)
    except ValueError:
        return 999999


def zbc_of(row: Dict[str, Any]) -> int:
    value = row.get("break_count")
    if value in (None, ""):
        value = row.get("zbc")
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def hs_of(row: Dict[str, Any]) -> float:
    value = row.get("turnover_rate")
    if value in (None, ""):
        value = row.get("hs")
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def industry_of(row: Dict[str, Any]) -> str:
    return str(row.get("industry") or row.get("hybk") or "").strip()


def amount_of(row: Dict[str, Any]) -> float:
    try:
        return float(row.get("amount") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def seal_amount_of(row: Dict[str, Any]) -> float:
    try:
        return float(row.get("seal_amount") or 0.0)
    except (TypeError, ValueError):
        return 0.0


# ---------------------------------------------------------------------------
# 10cm 统计域
# ---------------------------------------------------------------------------


def is_st_name(name: str) -> bool:
    return "ST" in (name or "").upper()


def is_bj_code(code: str) -> bool:
    return code.startswith(("8", "4")) and len(code) == 6


def is_20cm_code(code: str) -> bool:
    return code.startswith(("300", "301", "688", "689"))


def in_10cm_universe(row: Dict[str, Any]) -> bool:
    """是否属于 10cm 统计域：剔除 ST、北交所与 20cm 品种。"""
    code = code_of(row)
    if is_st_name(name_of(row)) or is_bj_code(code):
        return False
    return not is_20cm_code(code)


def is_yizi_first_board(row: Dict[str, Any], *, limit_up_type: str = "") -> bool:
    """首板一字板：竞价封死且零开板；T 字板与换手板不算。

    有涨停类型时以类型为准（已知类型直接判定）；无类型时按
    ``fbt <= 09:25:00 且 zbc == 0`` 反推。
    """
    kind = str(limit_up_type or row.get("limit_up_type") or "").strip()
    if kind == "一字板":
        return True
    if kind and kind not in ("", UNKNOWN_INDUSTRY, "未知"):
        return False
    return fbt_of(row) <= FBT_YIZI_AUCTION and zbc_of(row) == 0


# ---------------------------------------------------------------------------
# 固定流通市值上限
# ---------------------------------------------------------------------------


def fixed_cap_meta() -> Dict[str, Any]:
    """Fixed float-cap ceiling for the break-1to2 profiles.

    The rule packs were fitted on a 60亿 ceiling, so the ceiling is a constant
    rather than a function of the session's turnover. Keeping it fixed also
    makes historical replays deterministic: no dependence on whether an index
    kline for that day happens to be fetchable.
    """
    return {
        "cap_max_yuan": CAP_MAX_YI * 1e8,
        "cap_max_yi": CAP_MAX_YI,
        "tier_label": "fixed",
        "source": "fixed",
        "turnover_yi": None,
        "turnover_trillion": None,
        "warning": None,
    }


# ---------------------------------------------------------------------------
# 流通市值与首板收集
# ---------------------------------------------------------------------------


def float_cap_yi(row: Dict[str, Any], *, quotes: Optional[Dict[str, Dict[str, Any]]] = None) -> Optional[float]:
    """流通市值（亿元）：优先批量行情 ``circ_mv``（元），否则成交额×100/换手率。"""
    code = code_of(row)
    quote = (quotes or {}).get(code) or {}
    circ_mv = quote.get("circ_mv")
    if circ_mv:
        try:
            value = float(circ_mv)
            if value > 0:
                return round(value / 1e8, 2)
        except (TypeError, ValueError):
            pass

    amount = amount_of(row)
    hs = hs_of(row)
    if amount > 0 and hs > 0:
        return round(amount * 100.0 / hs / 1e8, 2)
    return None


def collect_first_boards(
    day: str,
    *,
    cap_max_yuan: float,
    pool: List[Dict[str, Any]],
    limit_up_type_of: Optional[Callable[[Dict[str, Any]], str]] = None,
    quotes: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """收集首板并做三层过滤，返回各环节计数与题材分组。"""
    rows = [row for row in (pool or []) if isinstance(row, dict)]
    kind_of = limit_up_type_of or (lambda row: "")

    raw_first = [row for row in rows if lbc_of(row) == 1 and in_10cm_universe(row)]
    all_first = [row for row in raw_first if not is_yizi_first_board(row, limit_up_type=kind_of(row))]

    cap_ceiling_yi = cap_max_yuan / 1e8
    cap_filtered: List[Dict[str, Any]] = []
    excluded_over_cap = 0
    excluded_cap_unknown = 0
    for row in all_first:
        cap_yi = float_cap_yi(row, quotes=quotes)
        if cap_yi is None:
            # Missing float cap is a data gap, not an oversized name: counting it
            # as ``excluded_over_cap`` used to hide how much data was missing.
            excluded_cap_unknown += 1
            continue
        if 0 < cap_yi < cap_ceiling_yi:
            cap_filtered.append(row)
        else:
            excluded_over_cap += 1

    themes: Dict[str, List[Dict[str, Any]]] = {}
    for row in cap_filtered:
        theme = industry_of(row) or UNKNOWN_INDUSTRY
        themes.setdefault(theme, []).append(row)
    for stocks in themes.values():
        stocks.sort(key=fbt_of)

    return {
        "day": day,
        "all_first": all_first,
        "cap_filtered": cap_filtered,
        "themes": themes,
        "excluded_over_cap": excluded_over_cap,
        "excluded_cap_unknown": excluded_cap_unknown,
        "excluded_yizi": len(raw_first) - len(all_first),
        "excluded_non_first": sum(1 for row in rows if lbc_of(row) != 1),
        "excluded_universe": sum(1 for row in rows if lbc_of(row) == 1 and not in_10cm_universe(row)),
    }


__all__ = [
    "CAP_MAX_YI",
    "UNKNOWN_INDUSTRY",
    "amount_of",
    "code_of",
    "collect_first_boards",
    "fbt_of",
    "fixed_cap_meta",
    "float_cap_yi",
    "hs_of",
    "in_10cm_universe",
    "industry_of",
    "is_20cm_code",
    "is_bj_code",
    "is_st_name",
    "is_yizi_first_board",
    "lbc_of",
    "name_of",
    "seal_amount_of",
    "zbc_of",
]
