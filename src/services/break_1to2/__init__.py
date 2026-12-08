# -*- coding: utf-8 -*-
"""断板一进二 (break-out 1-to-2) strategy package.

Public surface:

- :mod:`calendar` -- 交易日历封装，日期统一为 ``YYYYMMDD``
- :mod:`context` -- 空间龙断板判定与 D0 / D1 语境解析
- :mod:`pool` -- 首板池：10cm 域 / 一字板 / 固定 60 亿流通市值三层过滤
- :mod:`concepts` -- 概念归属与当日概念涨停统计
- :mod:`strength` -- 首板强度四支柱（速度 / 热度 / 卡位 / 品相）
- :mod:`popularity` -- 东财人气（可选特征）
- :mod:`scorer` -- 画像权重打分
- :mod:`strategy` -- 两条用户可见策略（``break_1to2_d0`` / ``break_1to2_d1``）

只有 ``strategy.run_strategy`` 会访问上游，且每个上游都可以通过参数注入替换。
"""

from __future__ import annotations

from src.services.break_1to2.context import (
    COHORT_D0,
    COHORT_D1,
    break_day_metrics,
    resolve_break_contexts,
    space_leader_state,
)
from src.services.break_1to2.pool import (
    CAP_MAX_YI,
    collect_first_boards,
    fixed_cap_meta,
)
from src.services.break_1to2.rules import (
    CAP_OPTIONS,
    COHORTS,
    COHORT_LABELS,
    DEFAULT_COHORT,
    list_cap_variants,
    load_rules,
    rules_path,
)
from src.services.break_1to2.scorer import score_candidate
from src.services.break_1to2.strategy import (
    STRATEGY_IDS,
    list_strategies,
    run_strategy,
)
from src.services.break_1to2.strength import (
    compute_first_board_strength,
    max_candidates_for_cohort,
)

__all__ = [
    "CAP_MAX_YI",
    "CAP_OPTIONS",
    "COHORTS",
    "COHORT_D0",
    "COHORT_D1",
    "COHORT_LABELS",
    "DEFAULT_COHORT",
    "STRATEGY_IDS",
    "break_day_metrics",
    "collect_first_boards",
    "compute_first_board_strength",
    "fixed_cap_meta",
    "list_cap_variants",
    "list_strategies",
    "load_rules",
    "max_candidates_for_cohort",
    "resolve_break_contexts",
    "rules_path",
    "run_strategy",
    "score_candidate",
    "space_leader_state",
]
