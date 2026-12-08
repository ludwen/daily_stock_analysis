# -*- coding: utf-8 -*-
"""Feature bucketing for 断板一进二 candidates.

Every threshold here is copied verbatim from the reference implementation
(``agents/watch/engine/dragon_features.py`` in the research repo) because the
rule packs in ``src/data/break_1to2`` were fitted on those exact bins: moving a
cut-off silently invalidates every ``lift`` in the JSON.

Pure functions, no IO: the caller injects the already fetched candidate row.
"""

from __future__ import annotations

from typing import Any

# 阈值来源：原仓库 dragon_features.py，保持一致。
FBT_AUCTION = 93000  # 09:30:00
FBT_YIZI_AUCTION = 92500  # 09:25:00，竞价一字板
FBT_MORNING = 103000  # 10:30:00
FBT_LATE_MORNING = 110000  # 11:00:00
FBT_AFTERNOON = 130000  # 13:00:00

SURGE_STRONG_HS = 15.0

SURGE_BONUS: dict[str, int] = {
    "午后直线拉升": 14,
    "盘中快速封板": 10,
    "盘中直线拉升": 8,
    "快速拉升(+5→10)": 8,
    "盘中蓄势封板": 8,
    "早盘强势封板": 8,
    "直线抢板(0→10)": 3,
}

UNKNOWN_LIMIT_UP_TYPE = "未知"


def fbt_bucket(fbt: int) -> str:
    """首次封板时间分桶。阈值来源：原仓库 dragon_features.py，保持一致。"""
    if fbt <= FBT_AUCTION:
        return "竞价封板(≤9:30)"
    if fbt <= FBT_MORNING:
        return "早盘封板(≤10:30)"
    return "午后封板"


def zbc_bucket(zbc: int) -> str:
    """炸板次数（开板次数）分桶。阈值来源：原仓库 dragon_features.py，保持一致。"""
    if zbc <= 0:
        return "零开板"
    if zbc == 1:
        return "开板1次"
    return "开板≥2次"


def hs_bucket(hs: float) -> str:
    """换手率分桶。阈值来源：原仓库 dragon_features.py，保持一致。"""
    if hs < 3:
        return "换手<3%"
    if hs <= 7:
        return "换手3-7%"
    if hs <= 15:
        return "换手7-15%"
    return "换手>15%"


def cap_bucket(cap_yi: float | None) -> str:
    """流通市值分桶（单位：亿元）。阈值来源：原仓库 dragon_features.py，保持一致。"""
    if cap_yi is None:
        return "市值未知"
    if cap_yi < 25:
        return "市值<25亿"
    if cap_yi <= 50:
        return "市值25-50亿"
    if cap_yi <= 80:
        return "市值50-80亿"
    return "市值>80亿"


def shape_label(theme_count: int) -> str:
    """同题材首板家数分桶：仅 1 家为「独苗」。阈值来源：原仓库 dragon_features.py，保持一致。"""
    return "独苗" if theme_count == 1 else "题材共振"


def concept_heat_label(zt_count: int) -> str:
    """概念涨停家数热度分桶。阈值来源：原仓库 dragon_features.py，保持一致。"""
    return "概念热(≥2涨停)" if zt_count >= 2 else "概念冷(<2涨停)"


def amount_ratio_bucket(ratio: float | None) -> str:
    """成交额/流通市值百分比分桶。阈值来源：原仓库 dragon_features.py，保持一致。"""
    if ratio is None:
        return "成交额比未知"
    if ratio < 5:
        return "成交额比<5%"
    if ratio <= 15:
        return "成交额比5-15%"
    return "成交额比>15%"


def concept_chg_bucket(chg: float | None) -> str:
    """概念板块当日涨跌幅分桶。阈值来源：原仓库 dragon_features.py，保持一致。"""
    if chg is None:
        return "板块涨跌未知"
    if chg < 0:
        return "概念板块下跌"
    if chg < 2:
        return "概念板块微涨(0-2%)"
    return "概念板块强势(≥2%)"


def dragon_theme_link(dragon_theme: str, candidate_theme: str) -> str:
    """候选题材与昨日空间龙头题材的关联度。阈值来源：原仓库 dragon_features.py，保持一致。"""
    if not dragon_theme or not candidate_theme:
        return "无关联"
    if dragon_theme == candidate_theme:
        return "同hybk题材"
    if dragon_theme in candidate_theme or candidate_theme in dragon_theme:
        return "题材相近"
    return "题材无关"


def detect_surge_pattern(*, fbt: int, zbc: int, hs: float, concept_heat: str) -> str:
    """识别盘中直线拉升形态，返回形态名；无形态返回空串。

    阈值来源：原仓库 dragon_features.py，保持一致。分支顺序同样照搬：在
    ``fbt`` 已通过 10:30 前过滤且未进入 13:00 后分支时，原实现的「盘中直线
    拉升」与「早盘」判定不会触达，此处保留该顺序以免改动任何一条阈值。
    """
    if fbt <= FBT_MORNING:
        return ""
    if concept_heat != "概念热(≥2涨停)":
        return ""
    if zbc > 1:
        return ""
    if fbt >= FBT_AFTERNOON:
        return "午后直线拉升"
    if FBT_MORNING < fbt <= FBT_AFTERNOON:
        return "盘中快速封板"
    if fbt >= FBT_LATE_MORNING and hs >= SURGE_STRONG_HS:
        return "盘中直线拉升"
    if hs >= SURGE_STRONG_HS and zbc == 0:
        return "盘中直线拉升"
    return ""


def limit_up_type_of(row: dict[str, Any], day_limit_type: str = "") -> str:
    """涨停类型：候选自带 > 当日快照 > 由竞价封板+零开板反推一字板 > 未知。

    「竞价一字板」的反推阈值来源：原仓库 dragon_features.py
    （``is_yizi_first_board``：fbt<=09:25:00 且 zbc=0），保持一致。
    """
    own = str(row.get("limit_up_type") or "").strip()
    if own:
        return own
    snapshot = str(day_limit_type or "").strip()
    if snapshot:
        return snapshot
    fbt = _fbt_of(row.get("first_limit_time"))
    zbc = _int_or_none(row.get("break_count"))
    if fbt is not None and fbt <= FBT_YIZI_AUCTION and (zbc or 0) == 0:
        return "一字板"
    return UNKNOWN_LIMIT_UP_TYPE


def parse_fbt(value: Any) -> int | None:
    """把 ``09:31:05`` / ``093105`` / ``93105`` 归一为原实现的 HHMMSS 整数。"""
    return _fbt_of(value)


def build_features(row: dict[str, Any], *, dragon_theme: str = "", day_limit_type: str = "") -> dict[str, Any]:
    """Turn one candidate row into the feature dict consumed by :func:`score_candidate`.

    Missing inputs collapse to empty bucket names (``""``) instead of a bucket
    that would earn weight: a candidate with no first-limit time must not be
    scored as if it sealed at the open. ``theme_count`` defaults to 0 per the
    documented caller contract, and the caller reports ``partial_features``.
    """
    fbt = _fbt_of(row.get("first_limit_time"))
    zbc = _int_or_none(row.get("break_count"))
    hs = _num(row.get("turnover_rate"))
    cap_yi = _num(row.get("float_cap_yi"))
    theme_count = _int_or_none(row.get("theme_count")) or 0
    theme_rank = _int_or_none(row.get("theme_rank"))
    concept_zt = _int_or_none(row.get("concept_zt_count"))
    concept_rank = _int_or_none(row.get("concept_rank"))
    concept_chg = _num(row.get("concept_chg_pct"))
    industry = str(row.get("industry") or "").strip()

    concept_heat = concept_heat_label(concept_zt or 0)
    # theme_count=0 means "unknown"; only an explicit 1 earns the 独苗 weight.
    shape = shape_label(theme_count) if theme_count > 0 else ""
    # Tri-state: an unknown rank must not be scored as if it were "not first",
    # because several packs carry a positive weight for the ``False`` bucket.
    theme_rank_first = None if theme_rank is None else theme_rank == 1
    concept_rank_first = None if concept_rank is None else concept_rank == 1

    return {
        "fbt": fbt,
        "fbt_bucket": fbt_bucket(fbt) if fbt is not None else "",
        "zbc": zbc,
        "zbc_bucket": zbc_bucket(zbc) if zbc is not None else "",
        "hs": hs,
        "hs_bucket": hs_bucket(hs) if hs is not None else "",
        "float_cap_yi": cap_yi,
        "cap_bucket": cap_bucket(cap_yi),
        "amount_ratio_bucket": amount_ratio_bucket(_amount_ratio_pct(row, cap_yi)),
        "limit_up_type": limit_up_type_of(row, day_limit_type),
        "shape": shape,
        "theme_count": theme_count,
        "theme_rank": theme_rank,
        "theme_rank_is_first": theme_rank_first,
        "concept_zt_count": concept_zt or 0,
        "concept_heat": concept_heat,
        "concept_rank": concept_rank,
        "concept_rank_is_first": concept_rank_first,
        "concept_chg_pct": concept_chg,
        "concept_chg_bucket": concept_chg_bucket(concept_chg),
        "dragon_theme": dragon_theme,
        "dragon_theme_link": dragon_theme_link(dragon_theme, industry),
        "surge_pattern": detect_surge_pattern(fbt=fbt or 0, zbc=zbc or 0, hs=hs or 0.0, concept_heat=concept_heat),
        "promoted_1to2": _promotion_flag(row.get("promoted_1to2")),
    }


def _amount_ratio_pct(row: dict[str, Any], cap_yi: float | None) -> float | None:
    """成交额占流通市值百分比；与原实现 ``amount/ltsz*100`` 同义。"""
    if cap_yi is None or cap_yi <= 0:
        return None
    amount = _num(row.get("amount"))
    if amount is None or amount <= 0:
        return None
    return round(amount / (cap_yi * 1e8) * 100, 3)


def _promotion_flag(value: Any) -> bool | None:
    """三态：True 已晋级 / False 未晋级 / None 盘前未知。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("", "-", "--", "none", "null", "unknown"):
        return None
    if text in ("true", "1", "yes", "y", "是"):
        return True
    if text in ("false", "0", "no", "n", "否"):
        return False
    return None


def _fbt_of(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        fbt = int(value)
        return fbt if fbt > 0 else None
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    if not digits:
        return None
    fbt = int(digits)
    return fbt if fbt > 0 else None


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, str):
            text = value.strip()
            if text in ("", "-", "--"):
                return None
            value = text
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return None if parsed != parsed else parsed


def _int_or_none(value: Any) -> int | None:
    parsed = _num(value)
    return None if parsed is None else int(parsed)


__all__ = [
    "FBT_AFTERNOON",
    "FBT_AUCTION",
    "FBT_LATE_MORNING",
    "FBT_MORNING",
    "FBT_YIZI_AUCTION",
    "SURGE_BONUS",
    "SURGE_STRONG_HS",
    "amount_ratio_bucket",
    "build_features",
    "cap_bucket",
    "concept_chg_bucket",
    "concept_heat_label",
    "detect_surge_pattern",
    "dragon_theme_link",
    "fbt_bucket",
    "hs_bucket",
    "limit_up_type_of",
    "parse_fbt",
    "shape_label",
    "zbc_bucket",
]
