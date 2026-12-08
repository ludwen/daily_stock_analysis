# -*- coding: utf-8 -*-
"""首板强度四支柱：速度 / 热度 / 卡位 / 品相。

所有阈值原样照搬参考实现 ``agents/watch/engine/first_board_strength.py``，权重
取自 ``agents/watch/config/first_board_strength_weights.json``。这些阈值与
``src/data/break_1to2`` 里拟合出的 ``lift`` 是一体的，改任何一个锚点都会让画像
权重失真。

与参考实现的唯一差异：``minutes_after_open`` 剔除 11:30-13:00 午休，使 13:00
封板等于开盘后 120 分钟（参考实现按自然时钟计算，13:00 会得到 210）。
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

FBT_AUCTION = 93000
FBT_MORNING = 103000
FBT_FAST_END = 130000

PILLARS: Dict[str, float] = {"speed": 0.30, "heat": 0.30, "position": 0.25, "quality": 0.15}

PULL_STYLE_CFG: Dict[str, float] = {
    "rush_max_mins": 20.0,
    "rush_max_hs": 4.0,
    "momentum_max_mins": 45.0,
    "momentum_hs_min": 4.0,
    "momentum_hs_max": 18.0,
    "accumulate_min_mins": 45.0,
}

HEAT_CFG: Dict[str, Any] = {
    "base": 20.0,
    "rank": {"top10": 48.0, "top30": 40.0, "top100": 28.0, "top300": 12.0},
    "surge": {"delta150": 6.0, "delta50": 3.0},
    "amount_ratio": {"ge15": 12.0, "ge8": 7.0, "ge4": 3.0},
}

SPEED_BONUS: Dict[str, float] = {
    "午后直线拉升": 18.0,
    "盘中直线拉升": 12.0,
    "快速拉升(+5→10)": 14.0,
    "早盘强势封板": 10.0,
    "盘中蓄势封板": 8.0,
    "盘中快速封板": 6.0,
    "直线抢板(0→10)": 4.0,
    "竞价封板": 2.0,
}

MAX_CANDIDATES: Dict[str, int] = {"d0_first": 12, "d1_first": 15}


def minutes_after_open(fbt: int) -> float:
    """首次封板时间（HHMMSS 整数）距 09:30 的分钟数，午休时段不计。"""
    if fbt <= 0:
        return 9999.0
    hour = fbt // 10000
    minute = (fbt % 10000) // 100
    second = fbt % 100
    elapsed = hour * 60 + minute + second / 60.0 - (9 * 60 + 30)
    if elapsed > 210.0:
        elapsed -= 90.0
    elif elapsed > 120.0:
        # 11:30-13:00 休市，封板时间落在午休区间时按 11:30 计。
        elapsed = 120.0
    return max(0.0, elapsed)


def classify_pull_style(fbt: int, hs: float, zbc: int) -> Tuple[Optional[str], Dict[str, Any]]:
    """拉板路径：0→10 直线抢板 / +5→10 有量拉升 / 盘中蓄势。"""
    mins = minutes_after_open(fbt)
    meta: Dict[str, Any] = {"seal_mins": round(mins, 1), "hs": round(float(hs or 0.0), 2)}

    if fbt <= FBT_AUCTION:
        return "竞价封板", {**meta, "cost_risk": "低"}
    if zbc > 1:
        return None, meta
    if mins <= PULL_STYLE_CFG["rush_max_mins"] and hs < PULL_STYLE_CFG["rush_max_hs"]:
        return "直线抢板(0→10)", {**meta, "cost_risk": "高"}
    if mins <= PULL_STYLE_CFG["momentum_max_mins"] and (
        PULL_STYLE_CFG["momentum_hs_min"] <= hs < PULL_STYLE_CFG["momentum_hs_max"]
    ):
        return "快速拉升(+5→10)", {**meta, "cost_risk": "中"}
    if fbt > FBT_FAST_END:
        return "午后直线拉升", {**meta, "cost_risk": "中"}
    if mins >= PULL_STYLE_CFG["accumulate_min_mins"] or fbt > FBT_MORNING:
        return "盘中蓄势封板", {**meta, "cost_risk": "低"}
    if fbt <= FBT_MORNING:
        return "早盘强势封板", {**meta, "cost_risk": "低"}
    return "盘中快速封板", meta


def board_speed_pattern(
    *,
    fbt: int,
    zbc: int,
    hs: float,
    concept_heat: str,
    surge_pattern: Optional[str] = None,
) -> Optional[str]:
    """封板速度标签：优先采用盘中直线拉升形态，否则回落到拉板路径。"""
    if surge_pattern in ("午后直线拉升", "盘中直线拉升"):
        return surge_pattern
    style, _meta = classify_pull_style(fbt, hs, zbc)
    if style and style != "盘中快速封板":
        return style
    if concept_heat != "概念热(≥2涨停)" or zbc > 1:
        return style
    if FBT_MORNING < fbt <= FBT_FAST_END:
        return style or "盘中快速封板"
    return style


def speed_score(fbt: int, pattern: Optional[str]) -> float:
    if fbt <= FBT_AUCTION:
        base = 95.0
    elif fbt <= 100000:
        base = 90.0
    elif fbt <= FBT_MORNING:
        base = 78.0
    elif fbt <= 113000:
        base = 68.0
    elif fbt <= FBT_FAST_END:
        base = 58.0
    else:
        base = 48.0
    return min(100.0, base + SPEED_BONUS.get(pattern or "", 0.0))


def heat_score(features: Dict[str, Any]) -> Tuple[float, Dict[str, Any]]:
    """热度子分：人气绝对排名为主，跃升为辅，成交额占比补充。"""
    rank_cfg = HEAT_CFG["rank"]
    surge_cfg = HEAT_CFG["surge"]
    amt_cfg = HEAT_CFG["amount_ratio"]
    base = float(HEAT_CFG["base"])

    rank_pts = 0.0
    surge_pts = 0.0
    amt_pts = 0.0

    rank = features.get("em_popularity_rank")
    if isinstance(rank, int) and rank > 0:
        if rank <= 10:
            rank_pts = float(rank_cfg["top10"])
        elif rank <= 30:
            rank_pts = float(rank_cfg["top30"])
        elif rank <= 100:
            rank_pts = float(rank_cfg["top100"])
        elif rank <= 300:
            rank_pts = float(rank_cfg["top300"])

    delta = features.get("em_popularity_rank_delta")
    if isinstance(delta, int):
        if delta >= 150:
            surge_pts = float(surge_cfg["delta150"])
        elif delta >= 50:
            surge_pts = float(surge_cfg["delta50"])

    amt_ratio = features.get("amount_ratio_pct")
    if isinstance(amt_ratio, (int, float)) and not isinstance(amt_ratio, bool):
        if amt_ratio >= 15:
            amt_pts = float(amt_cfg["ge15"])
        elif amt_ratio >= 8:
            amt_pts = float(amt_cfg["ge8"])
        elif amt_ratio >= 4:
            amt_pts = float(amt_cfg["ge4"])

    total = min(100.0, base + rank_pts + surge_pts + amt_pts)
    detail = {
        "base": base,
        "rank_pts": rank_pts,
        "surge_pts": surge_pts,
        "amount_pts": amt_pts,
        "rank": rank,
        "rank_delta": delta,
    }
    return total, detail


def position_score(features: Dict[str, Any]) -> float:
    score = 40.0
    if features.get("shape") == "独苗":
        score += 22.0
    if features.get("theme_rank_is_first"):
        score += 18.0
    if features.get("concept_rank_is_first"):
        score += 12.0
    if features.get("concept_heat") == "概念热(≥2涨停)":
        score += 8.0
    return min(100.0, score)


def quality_score(features: Dict[str, Any], pull_style: Optional[str]) -> float:
    score = 50.0
    zbc = int(features.get("zbc") or 0)
    if zbc <= 0:
        score += 18.0
    elif zbc == 1:
        score += 6.0
    else:
        score -= 10.0

    hs = float(features.get("hs") or 0.0)
    if 3 <= hs <= 20:
        score += 12.0
    elif hs > 20:
        score += 4.0
    elif hs > 0:
        score += 2.0

    limit_type = str(features.get("limit_up_type") or "")
    if limit_type == "一字板":
        score -= 8.0
    elif limit_type == "T字板":
        score += 4.0

    if pull_style == "直线抢板(0→10)":
        score -= 14.0
    elif pull_style == "快速拉升(+5→10)":
        score += 4.0
    elif pull_style == "盘中蓄势封板":
        score += 6.0
    return max(0.0, min(100.0, score))


def strength_label(score: float) -> str:
    if score >= 75:
        return "强(≥75)"
    if score >= 55:
        return "中(55-75)"
    return "弱(<55)"


def compute_first_board_strength(features: Dict[str, Any]) -> Dict[str, Any]:
    """四支柱加权合成首板强度。"""
    fbt = int(features.get("fbt") or 0)
    zbc = int(features.get("zbc") or 0)
    hs = float(features.get("hs") or 0.0)
    concept_heat = str(features.get("concept_heat") or "")
    pattern = board_speed_pattern(
        fbt=fbt,
        zbc=zbc,
        hs=hs,
        concept_heat=concept_heat,
        surge_pattern=features.get("surge_pattern"),
    )

    speed = speed_score(fbt, pattern)
    heat, _heat_detail = heat_score(features)
    position = position_score(features)
    quality = quality_score(features, pattern)

    total = (
        speed * PILLARS["speed"]
        + heat * PILLARS["heat"]
        + position * PILLARS["position"]
        + quality * PILLARS["quality"]
    )
    total = round(min(100.0, max(0.0, total)), 1)

    return {
        "first_board_strength": total,
        "first_board_strength_label": strength_label(total),
        "strength_breakdown": {
            "speed": round(speed, 1),
            "heat": round(heat, 1),
            "position": round(position, 1),
            "quality": round(quality, 1),
        },
        "board_speed_pattern": pattern,
    }


def max_candidates_for_cohort(cohort: str) -> int:
    return int(MAX_CANDIDATES.get(str(cohort)) or MAX_CANDIDATES["d0_first"])


__all__ = [
    "FBT_AUCTION",
    "FBT_FAST_END",
    "FBT_MORNING",
    "HEAT_CFG",
    "MAX_CANDIDATES",
    "PILLARS",
    "PULL_STYLE_CFG",
    "board_speed_pattern",
    "classify_pull_style",
    "compute_first_board_strength",
    "heat_score",
    "max_candidates_for_cohort",
    "minutes_after_open",
    "position_score",
    "quality_score",
    "speed_score",
    "strength_label",
]
