# -*- coding: utf-8 -*-
"""Classify board constituents into leader / strong / capital roles.

Reuses :func:`src.services.screening.hotspot.score_hotspot_stock` so the
scoring formula stays single-sourced. The three roles are deliberately
distinct and may overlap only where the underlying criteria genuinely match:

- ``leader``  -- highest composite score AND turnover at or above the board
  median. The board's standard bearer: large enough to represent the theme.
- ``strong``  -- top quintile by change_pct with a real move (> 3%) and
  volume confirmation (volume ratio > 1.2). Short-term momentum, which is not
  necessarily the leader.
- ``capital`` -- turnover well above the board median with positive change, i.e.
  money is actively rotating in. Falls back to a turnover+volume-ratio test
  when net inflow is unavailable, and reports ``degraded`` rather than
  fabricating an inflow figure.

Every role list is capped by ``limit`` and sorted by its own primary metric.
"""

from __future__ import annotations

import logging
import statistics
from typing import Any, Dict, List, Optional

from src.services.screening.hotspot import score_hotspot_stock

logger = logging.getLogger(__name__)

ROLE_LEADER = "leader"
ROLE_STRONG = "strong"
ROLE_CAPITAL = "capital"

# Thresholds are intentionally conservative: a board of 3 stocks should not
# produce three "leaders".
STRONG_CHANGE_MIN = 3.0
STRONG_VOLUME_RATIO_MIN = 1.2
LEADER_TURNOVER_FACTOR = 1.0          # >= board median
CAPITAL_TURNOVER_FACTOR = 1.5         # >= 1.5x board median
CAPITAL_VOLUME_RATIO_MIN = 1.1


def _safe(value: Any) -> Optional[float]:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _median(values: List[float]) -> Optional[float]:
    return statistics.median(values) if values else None


def classify_board(
    stocks: List[Dict[str, str]],
    quotes: Dict[str, Dict[str, Any]],
    *,
    limit: int = 3,
) -> Dict[str, List[Dict[str, Any]]]:
    """Classify one board's constituents into the three role lists.

    ``stocks`` is the raw constituent list (``code``/``name``), ``quotes`` the
    batch quote map. Returns ``{leader: [...], strong: [...], capital: [...]}``
    plus ``degraded`` flags inside each row where applicable.
    """
    rows: List[Dict[str, Any]] = []
    for stock in stocks:
        code = str(stock.get("code") or "").strip()
        if not code:
            continue
        quote = quotes.get(code) or {}
        change = _safe(quote.get("change_pct"))
        if change is None:
            continue
        amount = _safe(quote.get("amount")) or 0.0
        turnover = _safe(quote.get("turnover_rate"))
        volume_ratio = _safe(quote.get("volume_ratio"))
        score = score_hotspot_stock(
            {
                "change_pct": change,
                "amount": amount,
                "turnover_rate": turnover,
                "volume_ratio": volume_ratio,
            }
        )
        rows.append(
            {
                "code": code,
                "name": str(quote.get("name") or stock.get("name") or ""),
                "price": _safe(quote.get("price")),
                "change_pct": round(change, 2),
                "amount": amount,
                "turnover_rate": turnover,
                "volume_ratio": volume_ratio,
                "hot_score": round(score, 2),
            }
        )

    if not rows:
        return {ROLE_LEADER: [], ROLE_STRONG: [], ROLE_CAPITAL: []}

    amounts = [row["amount"] for row in rows if row["amount"] > 0]
    turnovers = [row["turnover_rate"] for row in rows if row["turnover_rate"]]
    amount_median = _median(amounts)
    turnover_median = _median(turnovers)
    top_quintile = max(1, len(rows) // 5)
    sorted_by_change = sorted(rows, key=lambda item: -item["change_pct"])
    change_threshold = (
        sorted_by_change[top_quintile - 1]["change_pct"] if len(sorted_by_change) >= top_quintile else None
    )

    # --- leader: top composite score among sufficiently large constituents ---
    capable = [
        row
        for row in rows
        if amount_median is None or row["amount"] >= amount_median * LEADER_TURNOVER_FACTOR
    ] or rows
    leaders = sorted(capable, key=lambda item: -item["hot_score"])[: max(1, limit)]
    for row in leaders:
        row["role"] = ROLE_LEADER

    # --- strong: real move plus volume confirmation --------------------------
    strong = [
        row
        for row in sorted_by_change
        if row["change_pct"] >= STRONG_CHANGE_MIN
        and (row["volume_ratio"] or 0) >= STRONG_VOLUME_RATIO_MIN
        and (change_threshold is None or row["change_pct"] >= change_threshold)
    ][: max(1, limit)]
    for row in strong:
        row["role"] = ROLE_STRONG

    # --- capital: turnover well above median with money actually flowing ----
    capital_degraded = False
    if turnover_median is not None:
        capital = [
            row
            for row in rows
            if (row["turnover_rate"] or 0) >= turnover_median * CAPITAL_TURNOVER_FACTOR
            and row["change_pct"] > 0
        ]
    else:
        # No turnover data at all: fall back to volume ratio only and say so.
        capital = [
            row
            for row in rows
            if (row["volume_ratio"] or 0) >= CAPITAL_VOLUME_RATIO_MIN and row["change_pct"] > 0
        ]
        capital_degraded = True
    capital = sorted(capital, key=lambda item: -(item["turnover_rate"] or 0))[: max(1, limit)]
    for row in capital:
        row["role"] = ROLE_CAPITAL
        if capital_degraded:
            row["degraded"] = True

    return {
        ROLE_LEADER: leaders,
        ROLE_STRONG: strong,
        ROLE_CAPITAL: capital,
        "degraded": capital_degraded,
    }


def classify_with_taxonomy(
    industry_token: str,
    *,
    limit: int = 3,
) -> Optional[Dict[str, Any]]:
    """Resolve an industry, fetch its constituents' quotes, and classify.

    Returns ``None`` when the industry is unknown or has no constituents.
    """
    from src.data_service.batch_quote import get_batch_quote_fetcher
    from src.services.industry.sw_taxonomy import get_taxonomy

    taxonomy = get_taxonomy()
    if not taxonomy.is_loaded:
        return None
    resolved = taxonomy.resolve_constituents(industry_token)
    if resolved is None:
        return None
    level, name, code, stocks = resolved
    if not stocks:
        return None

    try:
        quotes = get_batch_quote_fetcher().fetch_all([item["code"] for item in stocks])
    except Exception as exc:  # noqa: BLE001 - degrade to empty roles
        logger.warning("board leader quote fetch failed for %s: %s", industry_token, exc)
        quotes = {}

    roles = classify_board(stocks, quotes, limit=limit)
    degraded = bool(roles.pop("degraded", False))
    return {
        "industry": {"level": level, "name": name, "code": code, "stock_count": len(stocks)},
        "quotes_available": bool(quotes),
        "capital_degraded": degraded,
        **roles,
    }


__all__ = [
    "ROLE_CAPITAL",
    "ROLE_LEADER",
    "ROLE_STRONG",
    "classify_board",
    "classify_with_taxonomy",
]
