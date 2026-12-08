# -*- coding: utf-8 -*-
"""东财个股人气榜（可选特征）。

人气是「热度」支柱的唯一外部输入：绝对排名决定档位，排名跃升决定加成。接口是
东财公开的日榜历史，一次返回最近若干交易日的排名，因此只需要一次请求就能同时
拿到 sample_day 与其前一交易日。

失败一律降级为空字典——人气只影响排序权重，不该拖垮整条策略。
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Dict, List, Optional, Tuple

import requests

from src.services.break_1to2.calendar import normalize_day, prev_trade_date

logger = logging.getLogger(__name__)

POPULARITY_URL = "https://emappdata.eastmoney.com/stockrank/getHisList"
POPULARITY_TIMEOUT_SEC = 15.0
POPULARITY_PAYLOAD = {
    "appId": "appId01",
    "globalId": "786e4c21-70dc-435a-93bb-38",
    "marketType": "",
    "yearType": "5",
}

BUCKET_POINTS = {"人气Top10": 12.0, "人气Top30": 9.0, "人气Top100": 6.0, "人气Top300": 3.0}
SURGE_POINTS = {"人气飙升(跃升≥150)": 5.0, "人气上升(跃升≥50)": 2.0}

_CACHE: Dict[str, Dict[str, int]] = {}
_CACHE_LOCK = threading.Lock()


def clear_popularity_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def security_code(code: str) -> str:
    """东财 secid 前缀：5/6/9 开头为沪市，其余为深市。"""
    text = str(code or "").strip().zfill(6)
    return f"SH{text}" if text.startswith(("5", "6", "9")) else f"SZ{text}"


def _parse_rows(rows: Any) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        day = normalize_day(row.get("calcTime") or row.get("CALCTIME"))
        rank = row.get("rank") or row.get("RANK")
        if not day or rank is None:
            continue
        try:
            out[day] = int(rank)
        except (TypeError, ValueError):
            continue
    return out


def fetch_popularity_history(code: str) -> Dict[str, int]:
    """``{YYYYMMDD: rank}``；请求失败返回空字典。"""
    stock = str(code or "").strip().zfill(6)
    if not stock:
        return {}
    payload = {**POPULARITY_PAYLOAD, "srcSecurityCode": security_code(stock)}
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0",
        "Referer": "https://guba.eastmoney.com/rank/",
    }
    try:
        response = requests.post(POPULARITY_URL, json=payload, headers=headers, timeout=POPULARITY_TIMEOUT_SEC)
        response.raise_for_status()
        body = response.json()
    except Exception as exc:  # noqa: BLE001 - popularity is an optional feature
        logger.warning("eastmoney popularity unavailable for %s: %s", stock, exc)
        return {}
    if not isinstance(body, dict):
        return {}
    return _parse_rows(body.get("data"))


def popularity_history(code: str) -> Dict[str, int]:
    """进程内缓存的人气历史。"""
    stock = str(code or "").strip().zfill(6)
    with _CACHE_LOCK:
        cached = _CACHE.get(stock)
    if cached is not None:
        return cached
    history = fetch_popularity_history(stock)
    with _CACHE_LOCK:
        _CACHE[stock] = history
    return history


def popularity_bucket(rank: Optional[int]) -> str:
    if rank is None or rank <= 0:
        return "人气未知"
    if rank <= 10:
        return "人气Top10"
    if rank <= 30:
        return "人气Top30"
    if rank <= 100:
        return "人气Top100"
    if rank <= 300:
        return "人气Top300"
    return "人气未知"


def popularity_surge(delta: Optional[int]) -> str:
    if delta is None:
        return "人气平稳"
    if delta >= 150:
        return "人气飙升(跃升≥150)"
    if delta >= 50:
        return "人气上升(跃升≥50)"
    return "人气平稳"


def popularity_features(
    code: str,
    sample_day: str,
    *,
    history: Optional[Dict[str, int]] = None,
) -> Dict[str, Any]:
    """样本日人气特征；排名缺失时档位为「人气未知」、跃升为空。"""
    day = normalize_day(sample_day)
    ranks = history if history is not None else popularity_history(code)
    rank = ranks.get(day)
    prev_day = prev_trade_date(day) if day else None
    prev_rank = ranks.get(prev_day) if prev_day else None
    delta = prev_rank - rank if (rank is not None and prev_rank is not None) else None
    return {
        "em_popularity_rank": rank,
        "em_popularity_prev_rank": prev_rank,
        "em_popularity_rank_delta": delta,
        "em_popularity_bucket": popularity_bucket(rank),
        "em_popularity_surge": popularity_surge(delta) if delta is not None else None,
    }


def heat_score_bonus(features: Dict[str, Any]) -> Tuple[float, List[Dict[str, Any]]]:
    """人气加分：档位 +12/+9/+6/+3，跃升 +5/+2，以及命中的明细行。"""
    matched: List[Dict[str, Any]] = []
    bonus = 0.0

    bucket = str(features.get("em_popularity_bucket") or "")
    bucket_pts = BUCKET_POINTS.get(bucket, 0.0)
    if bucket_pts:
        bonus += bucket_pts
        matched.append({"field": "em_popularity_bucket", "value": bucket, "lift": 1.0, "points": bucket_pts, "tier": "card"})

    surge = str(features.get("em_popularity_surge") or "")
    surge_pts = SURGE_POINTS.get(surge, 0.0)
    if surge_pts:
        bonus += surge_pts
        matched.append({"field": "em_popularity_surge", "value": surge, "lift": 1.0, "points": surge_pts, "tier": "node"})

    return bonus, matched


__all__ = [
    "BUCKET_POINTS",
    "POPULARITY_URL",
    "SURGE_POINTS",
    "clear_popularity_cache",
    "fetch_popularity_history",
    "heat_score_bonus",
    "popularity_bucket",
    "popularity_features",
    "popularity_history",
    "popularity_surge",
    "security_code",
]
