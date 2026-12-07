# -*- coding: utf-8 -*-
"""Industry classification services.

- :mod:`sw_taxonomy` -- Shenwan L1/L2/L3 tree, constituents, stock mapping
- :mod:`dynamic_themes` -- Eastmoney BK1717 "题材股" board, stored separately
- :mod:`board_leaders` -- leader / strong / capital roles inside one board
- :mod:`board_metrics` -- board phase, stock activity, chase-risk heuristics
- :mod:`board_strategy` -- the four board strategies of the strategy centre
- :mod:`sync` -- copy/refresh the local industry snapshot
"""

from __future__ import annotations

from src.services.industry.board_metrics import (
    classify_board_phase,
    compute_board_metrics,
    compute_stock_activity,
    compute_stock_trend,
    judge_chase_risk,
)
from src.services.industry.board_strategy import (
    STRATEGY_IDS,
    list_strategies,
    run_all_strategies,
    run_strategy,
)
from src.services.industry.sw_taxonomy import (
    DEFAULT_INDUSTRY_DIR,
    SwIndustry,
    SwTaxonomy,
    build_taxonomy,
    get_taxonomy,
    is_enabled,
    reset_taxonomy_cache,
    resolve_industry_dir,
)

__all__ = [
    "DEFAULT_INDUSTRY_DIR",
    "STRATEGY_IDS",
    "SwIndustry",
    "SwTaxonomy",
    "build_taxonomy",
    "classify_board_phase",
    "compute_board_metrics",
    "compute_stock_activity",
    "compute_stock_trend",
    "get_taxonomy",
    "is_enabled",
    "judge_chase_risk",
    "list_strategies",
    "reset_taxonomy_cache",
    "resolve_industry_dir",
    "run_all_strategies",
    "run_strategy",
]
