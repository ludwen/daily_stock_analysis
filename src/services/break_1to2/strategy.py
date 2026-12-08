# -*- coding: utf-8 -*-
"""断板一进二策略入口（D0 / D1）。

两条策略即两个 cohort：

- ``break_1to2_d0`` — 断板日当天冒出来的首板，次日看能否一进二；
- ``break_1to2_d1`` — 断板次日冒出来的首板，多一个交易日观察窗口。

每次运行只产出一个 cohort 的结果，语境由 :mod:`context` 解析：
``resolve_break_contexts`` 会给出「今日断板」或「昨日断板（D0+D1）」的语境集合，
本模块按策略的 cohort 取其中匹配的那一条。

流通市值上限固定为 60 亿（规则包即按该上限拟合，见 :mod:`pool`），不再随两市
成交额动态调整，历史回放因此与当日是否有指数日线无关。
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional

from src.data_service.board_history import last_settled_trade_date
from src.services.break_1to2.calendar import normalize_day
from src.services.break_1to2.concepts import (
    build_day_concept_stats,
    concept_rank,
    pick_matched_concept,
    stock_concepts,
)
from src.services.break_1to2.context import COHORT_D0, COHORT_D1, default_pool_loader, resolve_break_contexts
from src.services.break_1to2.features import (
    amount_ratio_bucket,
    cap_bucket,
    concept_chg_bucket,
    concept_heat_label,
    detect_surge_pattern,
    dragon_theme_link,
    fbt_bucket,
    limit_up_type_of as classify_limit_up_type,
    shape_label,
    zbc_bucket,
)
from src.services.break_1to2.pool import (
    UNKNOWN_INDUSTRY,
    code_of,
    collect_first_boards,
    fbt_of,
    fixed_cap_meta,
    float_cap_yi,
    hs_of,
    in_10cm_universe,
    industry_of,
    lbc_of,
    name_of,
    seal_amount_of,
    zbc_of,
)
from src.services.break_1to2.popularity import popularity_features
from src.services.break_1to2.rules import DEFAULT_COHORT, cohort_block, load_rules
from src.services.break_1to2.scorer import score_candidate
from src.services.break_1to2.strength import compute_first_board_strength, max_candidates_for_cohort

logger = logging.getLogger(__name__)

STRATEGY_IDS: tuple = ("break_1to2_d0", "break_1to2_d1")

DEGRADED_NO_BREAK_SIGNAL = "no_break_signal"
DEGRADED_PROMOTION_UNKNOWN = "promotion_unknown"
DEGRADED_PROMOTION_UNAVAILABLE = "promotion_data_unavailable"
DEGRADED_CONCEPT_UNAVAILABLE = "concept_unavailable"
DEGRADED_QUOTE_UNAVAILABLE = "quote_unavailable"

NO_SIGNAL_ERROR = "最近无空间龙断板事件，断板1进2策略今日无候选"

_SPECS: Dict[str, Dict[str, Any]] = {
    "break_1to2_d0": {
        "id": "break_1to2_d0",
        "name": "断板日首板",
        "short_label": "D0",
        "cohort": COHORT_D0,
        "description": "空间龙断板当天出现的首板，次日看能否一进二；只保留流通市值 60 亿以下的标的。",
        "plain_summary": (
            "「断板」是前面连板的票没能继续封住，原来的连板队列被打断；「首板」是重新起势的第一根涨停；"
            "「1进2」就是这根首板次日能不能再封一个变成二连板。这条策略盯的是断板当天冒出来的首板（D0），"
            "属于反应最快、也最考验次日竞价的一条。"
        ),
        "board_gate": "候选池须为首板（consecutive_boards=1），并剔除 ST、北交所、20cm 与一字板；流通市值超过 60 亿直接剔除",
        "stock_gate": "次日未能晋级二板为硬门槛；评分达 55 分才入选",
        "risk_note": (
            "当天刚断板，情绪尚未验证，次日竞价容易高开砸盘。盘前无法确认是否晋级时按「待竞价确认」处理，"
            "不直接剔除。一进二失败率高，单票仓位要小；竞价高开过多或竞价额不足应放弃。"
        ),
        "icon": "trending-up",
    },
    "break_1to2_d1": {
        "id": "break_1to2_d1",
        "name": "断板次日首板",
        "short_label": "D1",
        "cohort": COHORT_D1,
        "description": "断板次日出现的首板，多一个交易日观察窗口后再看一进二；同样只保留流通市值 60 亿以下的标的。",
        "plain_summary": (
            "断板之后第二天才冒出来的首板（D1），比 D0 多一个交易日的观察窗口：扛过一天资金还愿意再拉首板，"
            "说明这条线没有彻底死掉。同样是看这根首板次日能否一进二。"
        ),
        "board_gate": "候选池须为首板（consecutive_boards=1），并剔除 ST、北交所、20cm 与一字板；流通市值超过 60 亿直接剔除",
        "stock_gate": "次日未能晋级二板为硬门槛；评分达 55 分才入选",
        "risk_note": (
            "多出来的观察窗口是双刃剑：题材若已退潮，这个首板可能是最后一棒。盘前无法确认晋级时按「待竞价确认」"
            "处理，不直接剔除。一进二失败率高，单票仓位要小。"
        ),
        "icon": "trending-up",
    },
}


def list_strategies() -> List[Dict[str, Any]]:
    """策略中心元数据（稳定顺序，无 IO）。"""
    return [_strategy_meta(_SPECS[strategy_id]) for strategy_id in STRATEGY_IDS]


def _strategy_meta(spec: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": spec["id"],
        "name": spec["name"],
        "short_label": spec["short_label"],
        "cohort": spec["cohort"],
        "description": spec["description"],
        "plain_summary": spec["plain_summary"],
        "board_gate": spec["board_gate"],
        "stock_gate": spec["stock_gate"],
        "risk_note": spec["risk_note"],
        "icon": spec["icon"],
    }


def _rules_with_cap(rules: Dict[str, Any], cohort: str, cap_max_yuan: float) -> Dict[str, Any]:
    """把固定市值上限注入 cohort 规则块，供评分器的市值硬门槛使用。"""
    block = dict(cohort_block(rules, cohort))
    block["cap_max_yuan"] = float(cap_max_yuan)
    return {**rules, cohort: block}


def _settled_day() -> Optional[str]:
    """最近一个已收盘交易日的 ``YYYYMMDD``；日历不可用返回 ``None``。"""
    try:
        return last_settled_trade_date("cn").strftime("%Y%m%d")
    except Exception as exc:  # noqa: BLE001 - an unknown settled day only affects the label
        logger.warning("settled trade date unavailable: %s", exc)
        return None


def _auction_heights(
    auction_day: str,
    *,
    pool_loader: Callable[[str], List[Dict[str, Any]]],
) -> Optional[Dict[str, int]]:
    """竞价日池的 ``code -> 连板数`` 索引。

    返回 ``None`` 表示拿不到该日涨停池：竞价日尚未到来时上游本就没有数据，
    历史竞价日取不到则是上游缺数据。两种情况都保持 ``None``（不剔除候选），
    由调用方按竞价日是否已收盘区分 degraded 码。
    """
    if not auction_day:
        return None
    next_pool = pool_loader(auction_day)
    if not next_pool:
        return None
    return {code_of(row): lbc_of(row) for row in next_pool if isinstance(row, dict)}


def _candidate_features(
    row: Dict[str, Any],
    *,
    theme: str,
    themes: Dict[str, List[Dict[str, Any]]],
    dragon_theme: str,
    stats: Dict[str, Dict[str, Any]],
    zt_pool: List[Dict[str, Any]],
    cap_yi: Optional[float],
    promoted_1to2: Optional[bool],
    concept_loader: Optional[Callable[[str], List[Dict[str, Any]]]],
    sample_day: str = "",
) -> Dict[str, Any]:
    code = code_of(row)
    theme_rows = themes.get(theme) or []
    theme_rank = next((index for index, item in enumerate(theme_rows, start=1) if code_of(item) == code), 0)

    concepts = stock_concepts(code, loader=concept_loader, day=sample_day)
    matched = pick_matched_concept(theme, concepts, stats) or {}
    concept_zt = int(matched.get("zt_count") or 0)
    concept_bk = str(matched.get("bk") or "")
    rank = concept_rank(stats, concept_bk, code, zt_pool)

    fbt = fbt_of(row)
    zbc = zbc_of(row)
    hs = hs_of(row)
    concept_heat = concept_heat_label(concept_zt)
    amount_ratio = round(float(row.get("amount") or 0) / (cap_yi * 1e8) * 100, 3) if cap_yi else None

    features: Dict[str, Any] = {
        "code": code,
        "name": name_of(row),
        "theme": theme,
        "fbt": fbt,
        "fbt_bucket": fbt_bucket(fbt),
        "zbc": zbc,
        "zbc_bucket": zbc_bucket(zbc),
        "hs": hs,
        "float_cap_yi": cap_yi,
        "cap_bucket": cap_bucket(cap_yi),
        "amount_ratio_pct": amount_ratio,
        "amount_ratio_bucket": amount_ratio_bucket(amount_ratio),
        "limit_up_type": classify_limit_up_type(row),
        "shape": shape_label(len(theme_rows)),
        "theme_count": len(theme_rows),
        "theme_rank": theme_rank,
        "theme_rank_is_first": theme_rank == 1,
        "concept_bk": concept_bk,
        "concept_name": str(matched.get("name") or ""),
        "concept_zt_count": concept_zt,
        "concept_heat": concept_heat,
        "concept_rank": rank,
        "concept_rank_is_first": rank == 1,
        "concept_chg_pct": None,
        "concept_chg_bucket": concept_chg_bucket(None),
        "dragon_theme": dragon_theme,
        "dragon_theme_link": dragon_theme_link(dragon_theme, theme),
        "promoted_1to2": promoted_1to2,
    }
    features["surge_pattern"] = detect_surge_pattern(
        fbt=fbt,
        zbc=zbc,
        hs=hs,
        concept_heat=concept_heat,
    )
    return features


def _pick_payload(
    row: Dict[str, Any],
    features: Dict[str, Any],
    scored: Dict[str, Any],
    strength: Dict[str, Any],
) -> Dict[str, Any]:
    return {
        "rank": 0,
        "code": code_of(row),
        "name": name_of(row),
        "cohort": scored["cohort"],
        "score": scored["score"],
        "sort_score": scored["sort_score"],
        "consecutive_boards": lbc_of(row),
        "price": _num(row.get("price")),
        "change_pct": _num(row.get("change_pct")),
        "turnover_rate": _num(row.get("turnover_rate")),
        "seal_amount_yi": round(seal_amount_of(row) / 1e8, 2),
        "first_limit_time": str(row.get("first_limit_time") or row.get("fbt") or ""),
        "break_count": zbc_of(row),
        "limit_up_type": features.get("limit_up_type") or "",
        "industry": industry_of(row),
        "float_cap_yi": features.get("float_cap_yi"),
        "first_board_strength": strength.get("first_board_strength"),
        "first_board_strength_label": strength.get("first_board_strength_label"),
        "strength_breakdown": strength.get("strength_breakdown"),
        "board_speed_pattern": strength.get("board_speed_pattern"),
        "shape": features.get("shape"),
        "concept_heat": features.get("concept_heat"),
        "theme_rank": features.get("theme_rank"),
        "concept_rank": features.get("concept_rank"),
        "theme": features.get("theme"),
        "matched_concept": features.get("concept_name") or "",
        "matched": scored["matched"],
        "tier_hits": scored["tier_hits"],
        "explain": _explain(features, scored, strength),
    }


def _explain(features: Dict[str, Any], scored: Dict[str, Any], strength: Dict[str, Any]) -> str:
    bits: List[str] = [f"评分 {scored['score']}"]
    strength_value = strength.get("first_board_strength")
    if strength_value is not None:
        bits.append(f"首板强度 {strength_value}({strength.get('first_board_strength_label')})")
    pattern = strength.get("board_speed_pattern")
    if pattern:
        bits.append(str(pattern))
    shape = features.get("shape")
    if shape:
        bits.append(str(shape))
    if features.get("concept_heat"):
        bits.append(str(features["concept_heat"]))
    theme = features.get("theme")
    if theme and theme != UNKNOWN_INDUSTRY:
        bits.append(f"题材 {theme}")
    promotion = features.get("promoted_1to2")
    if promotion is True:
        bits.append("次日已晋级二板")
    elif promotion is None:
        bits.append("晋级情况待竞价确认")
    elif promotion is False:
        bits.append("次日未晋级")
    return "；".join(bits) + "。"


def _num(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _empty_result(strategy_id: str, spec: Dict[str, Any], trade_date: str) -> Dict[str, Any]:
    # The cap ceiling is a constant, so it is reported even when no cohort ran:
    # callers can show "60亿以下" without waiting for a signal.
    cap = fixed_cap_meta()
    return {
        "ok": False,
        "strategy": _strategy_meta(spec) if spec else {"id": strategy_id},
        "cohort": str(spec.get("cohort") or "") if spec else "",
        "cap_yi": cap["cap_max_yi"],
        "cap_max_yuan": cap["cap_max_yuan"],
        "cap_meta": cap,
        "as_of": normalize_day(trade_date),
        "auction_day": "",
        "space_dragon_label": "",
        "stats": {
            "total": 0,
            "passed": 0,
            "hard_gate_blocked": 0,
            "below_min_score": 0,
            "cap_excluded": 0,
            "filtered_non_first": 0,
            "filtered_universe": 0,
            "filtered_yizi": 0,
            "filtered_over_cap_pool": 0,
            "filtered_cap_unknown": 0,
            "first_board_count": 0,
        },
        "picks": [],
        "rejected": {"below_min_score": [], "hard_gate": [], "cap_excluded": []},
        "degraded": [],
        "error": "",
    }


def run_strategy(
    strategy_id: str,
    *,
    trade_date: str,
    pool_loader: Optional[Callable[[str], List[Dict[str, Any]]]] = None,
    quote_loader: Optional[Callable[[List[str]], Dict[str, Dict[str, Any]]]] = None,
    concept_loader: Optional[Callable[[str], List[Dict[str, Any]]]] = None,
    popularity_loader: Optional[Callable[[str], Dict[str, int]]] = None,
    use_popularity: bool = False,
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    """运行一条断板一进二策略。

    ``pool_loader`` / ``quote_loader`` / ``concept_loader`` / ``popularity_loader``
    全部可注入，默认实现才访问上游；测试注入假数据即可完全离线。流通市值上限
    固定 60 亿，不依赖任何上游量能数据。
    """
    spec = _SPECS.get(str(strategy_id))
    if spec is None:
        result = _empty_result(str(strategy_id), {}, trade_date)
        result["error"] = f"unknown strategy: {strategy_id}"
        return result

    loader = pool_loader or default_pool_loader
    day = normalize_day(trade_date)

    contexts = resolve_break_contexts(day, pool_loader=loader) if day else []
    cohort = str(spec["cohort"])
    matched_contexts = [item for item in contexts if item["cohort"] == cohort]
    if not matched_contexts:
        result = _empty_result(str(strategy_id), spec, day)
        result["degraded"] = [DEGRADED_NO_BREAK_SIGNAL]
        result["error"] = NO_SIGNAL_ERROR
        return result

    # 连续两个断板日会让同一 cohort 出现两个语境；取样本日最新的那一个。
    ctx = max(matched_contexts, key=lambda item: str(item["sample_day"]))
    sample_day = str(ctx["sample_day"])
    auction_day = str(ctx["auction_day"] or "")
    rules = load_rules()

    cap = fixed_cap_meta()
    cap_max_yuan = float(cap["cap_max_yuan"])
    cohort_rules = _rules_with_cap(rules, cohort, cap_max_yuan)

    pool = loader(sample_day)
    first_rows = [row for row in pool if isinstance(row, dict) and lbc_of(row) == 1 and in_10cm_universe(row)]
    quotes: Dict[str, Dict[str, Any]] = {}
    if quote_loader is not None and first_rows:
        try:
            quotes = quote_loader([code_of(row) for row in first_rows]) or {}
        except Exception as exc:  # noqa: BLE001 - quotes only refine the cap
            logger.warning("break candidate quotes unavailable: %s", exc)
            quotes = {}

    boards = collect_first_boards(
        sample_day,
        cap_max_yuan=cap_max_yuan,
        pool=pool,
        limit_up_type_of=classify_limit_up_type,
        quotes=quotes,
    )
    stats = build_day_concept_stats(pool, loader=concept_loader, day=sample_day) if boards["cap_filtered"] else {}

    degraded: List[str] = []
    if quote_loader is not None and first_rows and not quotes:
        degraded.append(DEGRADED_QUOTE_UNAVAILABLE)
    if boards["cap_filtered"] and not stats:
        degraded.append(DEGRADED_CONCEPT_UNAVAILABLE)

    picks: List[Dict[str, Any]] = []
    below_min: List[Dict[str, Any]] = []
    hard_gate: List[Dict[str, Any]] = []
    cap_excluded: List[Dict[str, Any]] = []
    promotion_degraded: Optional[str] = None
    auction_heights = _auction_heights(auction_day, pool_loader=loader)
    if auction_heights is None and auction_day:
        # A missing auction pool means different things depending on the day:
        # a settled session should have one, a future session cannot have one.
        settled = _settled_day()
        if settled and auction_day <= settled:
            promotion_degraded = DEGRADED_PROMOTION_UNAVAILABLE
        else:
            promotion_degraded = DEGRADED_PROMOTION_UNKNOWN

    for row in boards["cap_filtered"]:
        code = code_of(row)
        theme = industry_of(row) or UNKNOWN_INDUSTRY
        if auction_heights is None:
            promoted: Optional[bool] = None
        else:
            promoted = auction_heights.get(code, 0) >= 2

        features = _candidate_features(
            row,
            theme=theme,
            themes=boards["themes"],
            dragon_theme=str(ctx.get("dragon_theme") or ""),
            stats=stats,
            zt_pool=pool,
            cap_yi=float_cap_yi(row, quotes=quotes),
            promoted_1to2=promoted,
            concept_loader=concept_loader,
            sample_day=sample_day,
        )

        if use_popularity:
            history = None
            if popularity_loader is not None:
                try:
                    history = popularity_loader(code) or {}
                except Exception as exc:  # noqa: BLE001 - popularity is optional
                    logger.warning("popularity unavailable for %s: %s", code, exc)
                    history = {}
            features.update(popularity_features(code, sample_day, history=history))

        strength = compute_first_board_strength(features)
        features.update({"first_board_strength": strength["first_board_strength"]})
        scored = score_candidate(
            features,
            rules=cohort_rules,
            cohort=cohort,
            use_popularity=use_popularity,
        )
        entry = _pick_payload(row, features, scored, strength)
        if use_popularity:
            entry["em_popularity_rank"] = features.get("em_popularity_rank")
            entry["em_popularity_bucket"] = features.get("em_popularity_bucket")

        if scored["cap_excluded"]:
            cap_excluded.append(_brief(entry, scored["rejected_reason"], "流通市值超过 60 亿上限"))
        elif scored["hard_gate_failed"]:
            hard_gate.append(_brief(entry, scored["rejected_reason"], "未满足硬门槛"))
        elif not scored["passed"]:
            below_min.append(_brief(entry, scored["rejected_reason"], "未达评分门槛"))
        else:
            picks.append(entry)

    picks.sort(key=lambda item: (-float(item["sort_score"]), str(item["code"])))
    effective_limit = int(limit) if limit else max_candidates_for_cohort(cohort)
    picks = picks[: max(1, effective_limit)]
    for index, pick in enumerate(picks, start=1):
        pick["rank"] = index

    if promotion_degraded:
        degraded.append(promotion_degraded)

    return {
        "ok": True,
        "strategy": _strategy_meta(spec),
        "cohort": cohort,
        "cap_yi": cap["cap_max_yi"],
        "cap_max_yuan": cap_max_yuan,
        "cap_meta": cap,
        "as_of": sample_day,
        "auction_day": auction_day,
        "space_dragon_label": str(ctx.get("space_dragon_label") or ""),
        "dragon_theme": str(ctx.get("dragon_theme") or ""),
        "market_max_height": int(ctx.get("market_max_height") or 0),
        "promotion_1to2": ctx.get("promotion_1to2"),
        "stats": {
            "total": len(boards["cap_filtered"]),
            "passed": len(picks),
            "hard_gate_blocked": len(hard_gate),
            "below_min_score": len(below_min),
            "cap_excluded": len(cap_excluded),
            "filtered_non_first": boards["excluded_non_first"],
            "filtered_universe": boards["excluded_universe"],
            "filtered_yizi": boards["excluded_yizi"],
            "filtered_over_cap_pool": boards["excluded_over_cap"],
            "filtered_cap_unknown": boards["excluded_cap_unknown"],
            "first_board_count": len(boards["all_first"]),
        },
        "picks": picks,
        "rejected": {
            "below_min_score": below_min,
            "hard_gate": hard_gate,
            "cap_excluded": cap_excluded,
        },
        "degraded": degraded,
    }


def _brief(entry: Dict[str, Any], reason: str, fallback: str) -> Dict[str, Any]:
    return {
        "code": entry["code"],
        "name": entry["name"],
        "score": entry["score"],
        "reason": reason or fallback,
    }


__all__ = [
    "DEGRADED_CONCEPT_UNAVAILABLE",
    "DEGRADED_NO_BREAK_SIGNAL",
    "DEGRADED_PROMOTION_UNAVAILABLE",
    "DEGRADED_PROMOTION_UNKNOWN",
    "DEGRADED_QUOTE_UNAVAILABLE",
    "DEFAULT_COHORT",
    "NO_SIGNAL_ERROR",
    "STRATEGY_IDS",
    "list_strategies",
    "run_strategy",
]
