# -*- coding: utf-8 -*-
"""Bridge the existing fetchers into :class:`DataService`.

Only the scheduling layer is new: every fetch delegates to the current
``DataFetcherManager`` methods, so scraping logic, fallback order inside a
single provider, and circuit breakers stay untouched.
"""

from __future__ import annotations

import logging
from typing import Any, Optional, Sequence

from src.data_service.contracts import MARKET_SUBJECT, DataKey, DataType
from src.data_service.router import SINA, TENCENT

logger = logging.getLogger(__name__)


def _manager():
    """Return the shared manager.

    ``DataFetcherManager.get_instance`` is added in this change; fall back to
    constructing one so this module also works with older call sites.
    """
    from data_provider.base import DataFetcherManager

    get_instance = getattr(DataFetcherManager, "get_instance", None)
    if callable(get_instance):
        return get_instance()
    return DataFetcherManager()


# --------------------------------------------------------------------------
# per-dataset adapters
# --------------------------------------------------------------------------


def _fetch_daily_k(key: DataKey, channels: Sequence[str]):
    days = 30
    for name, value in key.params:
        if name == "days":
            try:
                days = int(value)
            except (TypeError, ValueError):
                pass
    df, source = _manager().get_daily_data(key.subject, days=days)
    if df is None or getattr(df, "empty", True):
        return None
    records = df.to_dict(orient="records")
    return records, source or "unknown"


def _fetch_chip(key: DataKey, channels: Sequence[str]):
    chip = _manager().get_chip_distribution(key.subject)
    if chip is None:
        return None
    payload = chip.to_dict() if hasattr(chip, "to_dict") else chip
    return payload, "eastmoney"


def _fetch_fundamental(key: DataKey, channels: Sequence[str]):
    context = _manager().get_fundamental_context(key.subject)
    if not context:
        return None
    status = str(context.get("coverage") or context.get("status") or "")
    return context, status or "eastmoney"


def _fetch_stock_name(key: DataKey, channels: Sequence[str]):
    name = _manager().get_stock_name(key.subject)
    if not name:
        return None
    return name, "name_lookup"


def _fetch_sector_rank(key: DataKey, channels: Sequence[str]):
    top, bottom = _manager().get_sector_rankings(5)
    if not top and not bottom:
        return None
    return {"top": top, "bottom": bottom}, "eastmoney"


def _fetch_concept_rank(key: DataKey, channels: Sequence[str]):
    top, bottom = _manager().get_concept_rankings(5)
    if not top and not bottom:
        return None
    return {"top": top, "bottom": bottom}, "eastmoney"


def _fetch_market_stats(key: DataKey, channels: Sequence[str]):
    stats = _manager().get_market_stats(purpose="data_service", include_provider=True)
    if not stats:
        return None
    return stats, str(stats.get("source") or "eastmoney")


def _fetch_main_indices(key: DataKey, channels: Sequence[str]):
    region = "cn"
    for name, value in key.params:
        if name == "region":
            region = str(value or "cn")
    data = _manager().get_main_indices(region=region)
    if not data:
        return None
    return data, "index_chain"


def _fetch_limit_up_pool(key: DataKey, channels: Sequence[str]):
    pool = _manager().get_limit_up_pool()
    if not pool:
        return None
    return pool, "eastmoney"


def _fetch_belong_boards(key: DataKey, channels: Sequence[str]):
    boards = _manager().get_belong_boards(key.subject)
    if not boards:
        return None
    return boards, "eastmoney"


_ADAPTERS = {
    DataType.DAILY_K: _fetch_daily_k,
    DataType.CHIP: _fetch_chip,
    DataType.FUNDAMENTAL: _fetch_fundamental,
    DataType.STOCK_NAME: _fetch_stock_name,
    DataType.SECTOR_RANK: _fetch_sector_rank,
    DataType.CONCEPT_RANK: _fetch_concept_rank,
    DataType.MARKET_STATS: _fetch_market_stats,
    DataType.MAIN_INDICES: _fetch_main_indices,
    DataType.LIMIT_UP_POOL: _fetch_limit_up_pool,
    DataType.BELONG_BOARDS: _fetch_belong_boards,
}


def register_default_fetchers(service) -> None:
    """Attach the adapters and the batch quote factory to ``service``."""
    for data_type, adapter in _ADAPTERS.items():
        service.register_fetcher(data_type, adapter)

    def _batch_factory():
        from src.data_service.batch_quote import get_batch_quote_fetcher

        return get_batch_quote_fetcher()

    service.register_batch_fetcher_factory(_batch_factory)


__all__ = ["register_default_fetchers"]
