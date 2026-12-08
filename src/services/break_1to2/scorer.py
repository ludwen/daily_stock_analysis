# -*- coding: utf-8 -*-
"""断板一进二候选打分：画像权重 + 形态加分 + 可选人气加分。

流程与加分表照搬参考实现 ``break_profile_scorer.py``：

1. 基础分 30；
2. 按 ``SCORE_FIELDS`` 逐项匹配画像权重，命中则加 ``points * min(lift, 3.0)``；
3. ``surge_pattern`` 分段加分（午后直线拉升 14 / 盘中快速封板 10 / 盘中直线拉升 8 /
   快速拉升·蓄势·早盘 8 / 直线抢板 3）；
4. ``use_popularity`` 时叠加东财人气加分；
5. 题材身位第一 +5；独苗 +8；
6. ``sort_score`` 保留未截断值用于排序，``score`` 截断到 0-100 供展示。

硬门槛与市值上限单独判定：``promoted_1to2`` 为 ``False`` 直接剔除，为 ``None``
表示盘前未知（不剔除，由调用方标注 ``promotion_unknown``）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from src.services.break_1to2.popularity import heat_score_bonus
from src.services.break_1to2.rules import DEFAULT_COHORT, cohort_block

BASE_SCORE = 30.0
LIFT_CAP = 3.0
DEFAULT_POINTS = 5
DEFAULT_MIN_SCORE = 55

# 只对这些字段匹配画像权重，顺序与参考实现的 check_fields 一致。
SCORE_FIELDS: Tuple[str, ...] = (
    "shape",
    "concept_heat",
    "theme_rank_is_first",
    "concept_rank_is_first",
    "cap_bucket",
    "fbt_bucket",
    "zbc_bucket",
    "dragon_theme_link",
    "concept_chg_bucket",
)

SURGE_BONUS: Dict[str, float] = {
    "午后直线拉升": 14.0,
    "盘中快速封板": 10.0,
    "盘中直线拉升": 8.0,
    "快速拉升(+5→10)": 8.0,
    "盘中蓄势封板": 8.0,
    "早盘强势封板": 8.0,
    "直线抢板(0→10)": 3.0,
}

THEME_RANK_BONUS = 5.0
SOLO_BONUS = 8.0


def _num(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return None if parsed != parsed else parsed


def _match_weight(weights: List[Dict[str, Any]], field: str, value: Any) -> Optional[Dict[str, Any]]:
    """字段+取值精确匹配；布尔值额外匹配 JSON 里的原生布尔。"""
    text = str(value)
    for weight in weights:
        if weight.get("field") != field:
            continue
        if str(weight.get("value")) == text:
            return weight
    if isinstance(value, bool):
        for weight in weights:
            if weight.get("field") == field and weight.get("value") is value:
                return weight
    return None


def score_candidate(
    features: Dict[str, Any],
    *,
    rules: Dict[str, Any],
    cohort: str = DEFAULT_COHORT,
    use_popularity: bool = False,
) -> Dict[str, Any]:
    """给单个首板候选打分；缺字段一律降级，不抛异常。"""
    block = cohort_block(rules, cohort)
    weights = [item for item in (block.get("feature_weights") or []) if isinstance(item, dict)]
    min_score = int(block.get("min_score") or DEFAULT_MIN_SCORE)
    cap_max_yuan = _num(block.get("cap_max_yuan")) or 0.0

    score = BASE_SCORE
    matched: List[Dict[str, Any]] = []
    tier_hits: Dict[str, int] = {"card": 0, "cap": 0, "quality": 0, "node": 0}

    for field in SCORE_FIELDS:
        value = features.get(field)
        if value in (None, ""):
            continue
        weight = _match_weight(weights, field, value)
        if weight is None:
            continue
        points = float(weight.get("points") or DEFAULT_POINTS)
        lift = float(weight.get("lift") or 1.0)
        added = round(points * min(lift, LIFT_CAP), 1)
        score += added
        tier = str(weight.get("tier") or "quality")
        tier_hits[tier] = tier_hits.get(tier, 0) + 1
        matched.append({"field": field, "value": value, "lift": lift, "points": added, "tier": tier})

    surge = str(features.get("surge_pattern") or "")
    surge_bonus = SURGE_BONUS.get(surge)
    if surge_bonus:
        score += surge_bonus
        tier_hits["node"] = tier_hits.get("node", 0) + 1
        matched.append({"field": "surge_pattern", "value": surge, "lift": 1.0, "points": surge_bonus, "tier": "node"})

    if use_popularity:
        popularity_bonus, popularity_matched = heat_score_bonus(features)
        if popularity_bonus:
            score += popularity_bonus
            matched.extend(popularity_matched)

    if features.get("theme_rank_is_first"):
        score += THEME_RANK_BONUS
    if features.get("shape") == "独苗":
        score += SOLO_BONUS

    sort_score = round(score, 1)
    display_score = min(100, int(round(sort_score)))

    reasons: List[str] = []
    promotion = features.get("promoted_1to2")
    hard_gate_failed = promotion is False
    if hard_gate_failed:
        reasons.append("未满足硬门槛：次日未晋级二板")

    cap_excluded = False
    cap_yi = _num(features.get("float_cap_yi"))
    if cap_max_yuan > 0 and cap_yi is not None and cap_yi * 1e8 > cap_max_yuan:
        cap_excluded = True
        reasons.insert(0, f"流通市值 {cap_yi:g}亿 超过策略上限 {cap_max_yuan / 1e8:g}亿")

    below_min = sort_score < min_score
    if below_min:
        reasons.append(f"评分 {sort_score:g} 未达 {min_score} 分门槛")

    return {
        "score": display_score,
        "sort_score": sort_score,
        "min_score": min_score,
        "passed": not below_min and not cap_excluded and not hard_gate_failed,
        "cohort": str(block.get("cohort") or cohort),
        "matched": matched,
        "rejected_reason": "；".join(reasons),
        "hard_gate_failed": hard_gate_failed,
        "cap_excluded": cap_excluded,
        "promotion_unknown": promotion is None,
        "tier_hits": tier_hits,
    }


__all__ = [
    "BASE_SCORE",
    "DEFAULT_MIN_SCORE",
    "DEFAULT_POINTS",
    "LIFT_CAP",
    "SCORE_FIELDS",
    "SURGE_BONUS",
    "score_candidate",
]
