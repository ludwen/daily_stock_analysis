# -*- coding: utf-8 -*-
"""Unified data access layer.

The package collects every piece of the data service:

- :mod:`contracts` -- keys, requirements, results, type enum
- :mod:`cache` -- independent SQLite cache (``data/data_cache.db``)
- :mod:`coalescer` -- single-flight request merging
- :mod:`queue` -- per-channel concurrency gate
- :mod:`rate_limiter` -- per-channel anti-ban pacing
- :mod:`batch_quote` -- batched Sina/Tencent quote fetching
- :mod:`router` -- dataset to channel chain mapping
- :mod:`manifest` -- task type to data requirement lists
- :mod:`service` -- the orchestrator
- :mod:`server` -- standalone FastAPI app
"""

from __future__ import annotations

from src.data_service.contracts import (
    MARKET_SUBJECT,
    DataKey,
    DataRequirement,
    DataResult,
    DataType,
)
from src.data_service.cache import DataCache, DEFAULT_CACHE_DB_PATH

__all__ = [
    "MARKET_SUBJECT",
    "DataKey",
    "DataRequirement",
    "DataResult",
    "DataType",
    "DataCache",
    "DEFAULT_CACHE_DB_PATH",
]
