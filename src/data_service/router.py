# -*- coding: utf-8 -*-
"""Dataset to channel chain mapping.

Replaces the single global ``REALTIME_SOURCE_PRIORITY`` knob with a
per-dataset chain. Board and market-wide datasets deliberately pin Eastmoney
first, matching the requirement that sector data stay on Eastmoney even when
individual quotes move to the lighter Sina/Tencent batch endpoints.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Sequence, Tuple

from src.data_service.contracts import DataType

# Channel tokens are the lower-case names used by rate limiting and queues.
# "eastmoney" covers efinance + akshare_em, which both hit push2.
EASTMONEY = "eastmoney"
SINA = "sina"
TENCENT = "tencent"
TUSHARE = "tushare"
YFINANCE = "yfinance"
MULTI = "multi"


@dataclass(frozen=True)
class Route:
    """Channel chain for one dataset plus how to execute it.

    ``batchable`` means the channels support "many symbols, one request" and
    the batch path may be used. Whole-market sources must never be sharded:
    they pull the entire table regardless of the requested codes.
    """

    data_type: DataType
    channels: Tuple[str, ...]
    batchable: bool = False
    whole_market: bool = False
    note: str = ""

    @property
    def primary(self) -> str:
        return self.channels[0] if self.channels else ""


# Order matters: the first channel is the preferred source and wins conflicts.
_DEFAULT_ROUTES: Dict[DataType, Route] = {
    # Individual quotes: batched Sina/Tencent are far cheaper than a
    # whole-market Eastmoney pull. Tencent first because it carries turnover
    # rate, PE, PB, volume ratio and market cap.
    DataType.REALTIME_QUOTE: Route(
        data_type=DataType.REALTIME_QUOTE,
        channels=(TENCENT, SINA, EASTMONEY),
        batchable=True,
        note="batched; tencent preferred for richer fields",
    ),
    # Daily K needs an explicit code, so it is not a whole-market pull.
    DataType.DAILY_K: Route(
        data_type=DataType.DAILY_K,
        channels=(EASTMONEY, SINA, TENCENT, TUSHARE, YFINANCE),
        note="per-symbol with local-first short circuit",
    ),
    DataType.CHIP: Route(
        data_type=DataType.CHIP,
        channels=(EASTMONEY, TUSHARE),
        note="eastmoney chip distribution, tushare needs high points",
    ),
    DataType.FUNDAMENTAL: Route(
        data_type=DataType.FUNDAMENTAL,
        channels=(EASTMONEY,),
        note="akshare fundamental adapter",
    ),
    # --- Boards stay on Eastmoney by design -------------------------------
    DataType.SECTOR_RANK: Route(
        data_type=DataType.SECTOR_RANK,
        channels=(EASTMONEY, SINA),
        whole_market=True,
        note="eastmoney first per requirement; sina is a degraded fallback",
    ),
    DataType.CONCEPT_RANK: Route(
        data_type=DataType.CONCEPT_RANK,
        channels=(EASTMONEY,),
        whole_market=True,
        note="eastmoney only in practice",
    ),
    DataType.MARKET_STATS: Route(
        data_type=DataType.MARKET_STATS,
        channels=(EASTMONEY, SINA),
        whole_market=True,
        note="breadth needs the full table",
    ),
    DataType.MAIN_INDICES: Route(
        data_type=DataType.MAIN_INDICES,
        channels=(TENCENT, SINA, EASTMONEY),
        whole_market=False,
        note="fixed index chain",
    ),
    DataType.LIMIT_UP_POOL: Route(
        data_type=DataType.LIMIT_UP_POOL,
        channels=(EASTMONEY,),
        whole_market=True,
        note="eastmoney limit pool endpoint",
    ),
    DataType.STOCK_NAME: Route(
        data_type=DataType.STOCK_NAME,
        channels=(TENCENT, SINA, EASTMONEY),
        batchable=True,
        note="name lookup",
    ),
    DataType.BELONG_BOARDS: Route(
        data_type=DataType.BELONG_BOARDS,
        channels=(EASTMONEY,),
        note="per-symbol board membership",
    ),
    # --- Dual board quote feeds -------------------------------------------
    # Each route pins exactly one channel: the payload shapes differ and the
    # router's ``channels`` argument is advisory for sector data (the existing
    # ``_fetch_sector_rank`` ignores it entirely).
    DataType.SECTOR_QUOTE_EM: Route(
        data_type=DataType.SECTOR_QUOTE_EM,
        channels=(EASTMONEY,),
        whole_market=True,
        note="eastmoney bk code, amount, rise/fall counts",
    ),
    DataType.SECTOR_QUOTE_PUSH: Route(
        data_type=DataType.SECTOR_QUOTE_PUSH,
        channels=(SINA,),
        whole_market=True,
        note="sina sector spot: name and change_pct only",
    ),
    DataType.INDUSTRY_CONSTITUENTS: Route(
        data_type=DataType.INDUSTRY_CONSTITUENTS,
        channels=(MULTI,),
        note="local shenwan snapshot, no network",
    ),
    DataType.BOARD_DAILY_K: Route(
        data_type=DataType.BOARD_DAILY_K,
        channels=(EASTMONEY,),
        note="board kline by trade date; past dates are immutable",
    ),
    DataType.STOCK_DAILY_K: Route(
        data_type=DataType.STOCK_DAILY_K,
        channels=(TENCENT, SINA, EASTMONEY),
        note="per-symbol with trade-date cache",
    ),
}


class DataRouter:
    """Resolve the channel chain for a dataset."""

    def __init__(self, routes: Dict[DataType, Route] | None = None) -> None:
        self._routes: Dict[DataType, Route] = dict(routes or _DEFAULT_ROUTES)

    def route_for(self, data_type: DataType | str) -> Route:
        normalized = DataType.coerce(data_type)
        route = self._routes.get(normalized)
        if route is None:
            # Unknown dataset: fall back to Eastmoney only, never a batch.
            return Route(data_type=normalized, channels=(EASTMONEY,))
        return route

    def channels_for(self, data_type: DataType | str) -> Sequence[str]:
        return self.route_for(data_type).channels

    def is_batchable(self, data_type: DataType | str) -> bool:
        return self.route_for(data_type).batchable

    def is_whole_market(self, data_type: DataType | str) -> bool:
        """Whole-market sources must never be sharded across channels."""
        return self.route_for(data_type).whole_market

    def describe(self) -> Dict[str, Dict[str, object]]:
        return {
            route.data_type.value: {
                "channels": list(route.channels),
                "batchable": route.batchable,
                "whole_market": route.whole_market,
                "note": route.note,
            }
            for route in self._routes.values()
        }


_default_router: DataRouter | None = None


def get_router() -> DataRouter:
    global _default_router
    if _default_router is None:
        _default_router = DataRouter()
    return _default_router


__all__ = [
    "DataRouter",
    "Route",
    "EASTMONEY",
    "SINA",
    "TENCENT",
    "TUSHARE",
    "YFINANCE",
    "get_router",
]
