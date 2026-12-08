# -*- coding: utf-8 -*-
"""概念归属与当日概念涨停统计。

概念来源是东财个股所属板块（只有 ``name`` / ``code``，没有类型区分），因此需要
用 ``NOISE_KEYWORDS`` 过滤掉财报、风格、资金流一类的伪概念——否则「昨日连板」
「融资融券」这种板块会把统计口径污染掉。

阈值与打分照搬参考实现 ``concept_context.py``；差异只有两点：数据源换成 DSA 的
``DataFetcherManager.get_belong_boards``，以及为 51 只股 × ~31 个概念的遍历加了
并发与进程内缓存（单只约 0.5-4s，串行会拖垮整条策略）。
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from difflib import SequenceMatcher
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.core.trading_calendar import get_market_now
from src.services.break_1to2.pool import code_of, fbt_of, lbc_of, name_of

logger = logging.getLogger(__name__)

NOISE_KEYWORDS = (
    "中报",
    "年报",
    "季报",
    "预增",
    "预减",
    "扭亏",
    "首亏",
    "高市净",
    "低市净",
    "高成长",
    "券商金股",
    "题材股",
    "股权激励",
    "回购",
    "增持",
    "减持",
    "分红",
    "最近多板",
    "东方财富热股",
    "昨日涨停",
    "昨日高振幅",
    "昨日高换手",
    "趋势股",
    "股权分散",
    "ST股",
    "MSCI",
    "沪股通",
    "深股通",
)

CONCEPT_FETCH_WORKERS = 8
WEAK_MATCH_SCORE = 20.0

ConceptsLoader = Callable[[str], List[Dict[str, Any]]]

# Concept membership changes only between sessions, so the cache is keyed by
# (code, day): a long-running server never serves yesterday's board list and the
# entry set stays bounded by one day's symbols.
_CACHE: Dict[Tuple[str, str], List[Dict[str, str]]] = {}
_CACHE_LOCK = threading.Lock()


def _cache_day() -> str:
    """Market-local date used to scope the concept cache."""
    try:
        return get_market_now("cn").strftime("%Y%m%d")
    except Exception as exc:  # noqa: BLE001 - cache scoping must never break a run
        logger.warning("market clock unavailable for concept cache: %s", exc)
        return date.today().strftime("%Y%m%d")


def clear_concept_cache() -> None:
    """Drop the process-local concept cache (tests swap the loader)."""
    with _CACHE_LOCK:
        _CACHE.clear()


def _prune_cache(day: str) -> None:
    """Drop every entry from an earlier day."""
    with _CACHE_LOCK:
        stale = [key for key in _CACHE if key[1] != day]
        for key in stale:
            _CACHE.pop(key, None)


def is_noise_concept(name: str) -> bool:
    return any(keyword in (name or "") for keyword in NOISE_KEYWORDS)


def normalize_name(name: str) -> str:
    text = str(name or "").strip()
    for token in (" ", "　", "板块", "概念"):
        text = text.replace(token, "")
    return text


def similarity(a: str, b: str) -> float:
    """归一化后互相包含记 1.0，否则用 ``SequenceMatcher`` 比率。"""
    left, right = normalize_name(a), normalize_name(b)
    if not left or not right:
        return 0.0
    if left == right or left in right or right in left:
        return 1.0
    return SequenceMatcher(None, left, right).ratio()


def _default_loader(code: str) -> List[Dict[str, Any]]:
    from data_provider.base import DataFetcherManager

    try:
        return DataFetcherManager.get_instance().get_belong_boards(code) or []
    except Exception as exc:  # noqa: BLE001 - a missing concept is a weak feature
        logger.warning("belong boards unavailable for %s: %s", code, exc)
        return []


def _to_concepts(raw: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    seen: set = set()
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        bk = str(item.get("code") or item.get("bk") or "").strip()
        if not name or is_noise_concept(name):
            continue
        key = bk or name
        if key in seen:
            continue
        seen.add(key)
        out.append({"bk": bk or name, "name": name})
    return out


def stock_concepts(
    code: str,
    *,
    loader: Optional[ConceptsLoader] = None,
    day: str = "",
) -> List[Dict[str, str]]:
    """个股所属概念（已过滤噪声），返回 ``[{"bk", "name"}]``。"""
    stock = str(code or "").strip().zfill(6)
    if not stock:
        return []
    if loader is not None:
        return _to_concepts(loader(stock))

    scope = str(day or "").strip() or _cache_day()
    key = (stock, scope)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
    if cached is not None:
        return cached

    concepts = _to_concepts(_default_loader(stock))
    with _CACHE_LOCK:
        _CACHE[key] = concepts
    return concepts


def build_day_concept_stats(
    zt_pool: List[Dict[str, Any]],
    *,
    loader: Optional[ConceptsLoader] = None,
    day: str = "",
) -> Dict[str, Dict[str, Any]]:
    """按概念统计当日涨停家数：``{bk: {bk, name, zt_count, first_count, max_lbc, stocks}}``。

    ``day`` 是样本日：缓存在这里按日失效，历史回放不会读到今天的概念归属。
    """
    rows = [row for row in (zt_pool or []) if isinstance(row, dict)]
    if not rows:
        return {}

    scope = str(day or "").strip() or _cache_day()
    if loader is None:
        _prune_cache(scope)

    codes = [code_of(row) for row in rows]
    concepts_by_code: Dict[str, List[Dict[str, str]]] = {}
    if loader is not None:
        for code in codes:
            concepts_by_code[code] = stock_concepts(code, loader=loader)
    else:
        unique = list(dict.fromkeys(codes))
        workers = min(CONCEPT_FETCH_WORKERS, len(unique)) or 1
        with ThreadPoolExecutor(max_workers=workers) as pool:
            fetched = list(pool.map(lambda code: stock_concepts(code, day=scope), unique))
        concepts_by_code = dict(zip(unique, fetched))

    stats: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        code = code_of(row)
        height = lbc_of(row)
        for concept in concepts_by_code.get(code) or []:
            bucket = stats.setdefault(
                concept["bk"],
                {
                    "bk": concept["bk"],
                    "name": concept["name"],
                    "zt_count": 0,
                    "first_count": 0,
                    "max_lbc": 0,
                    "stocks": [],
                },
            )
            bucket["zt_count"] += 1
            if height == 1:
                bucket["first_count"] += 1
            bucket["max_lbc"] = max(int(bucket["max_lbc"]), height)
            bucket["stocks"].append({"code": code, "name": name_of(row), "lbc": height})

    for bucket in stats.values():
        bucket["stocks"].sort(key=lambda item: (-int(item["lbc"]), item["code"]))
    return stats


def pick_matched_concept(
    theme: str,
    concepts: List[Dict[str, str]],
    stats: Dict[str, Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """在个股概念里挑出与题材最贴合的一个：相似度 ×100 + 涨停家数 ×8 + 首板家数 ×3。"""
    if not concepts:
        return None

    scored: List[tuple] = []
    for concept in concepts:
        stat = stats.get(concept["bk"]) or {}
        zt_count = int(stat.get("zt_count") or 0)
        score = similarity(theme, concept["name"]) * 100 + zt_count * 8 + int(stat.get("first_count") or 0) * 3
        scored.append((score, {**concept, **stat, "match_score": round(score, 1)}))

    scored.sort(key=lambda item: (-item[0], -int(item[1].get("zt_count") or 0)))
    best = scored[0][1]
    best["weak_match"] = scored[0][0] < WEAK_MATCH_SCORE and int(best.get("zt_count") or 0) <= 1
    return best


def concept_rank(
    stats: Dict[str, Dict[str, Any]],
    bk: str,
    code: str,
    zt_pool: List[Dict[str, Any]],
) -> Optional[int]:
    """个股在其概念内的封板身位（按首次封板时间升序，1-based）。"""
    if not bk or bk not in stats:
        return None
    members = {item["code"] for item in (stats[bk].get("stocks") or [])}
    related = [row for row in (zt_pool or []) if code_of(row) in members]
    related.sort(key=fbt_of)
    for index, row in enumerate(related, start=1):
        if code_of(row) == code:
            return index
    return None


__all__ = [
    "CONCEPT_FETCH_WORKERS",
    "NOISE_KEYWORDS",
    "build_day_concept_stats",
    "clear_concept_cache",
    "concept_rank",
    "is_noise_concept",
    "normalize_name",
    "pick_matched_concept",
    "similarity",
    "stock_concepts",
]
