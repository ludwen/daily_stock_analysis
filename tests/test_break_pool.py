# -*- coding: utf-8 -*-
"""Tests for the first-board pool: three-layer filtering and the fixed cap.

This is the filter the previous implementation was missing entirely — it scored
today's whole limit-up pool, so 2/3/4-board names could end up in a "1进2" list.
"""

from __future__ import annotations

from typing import Any, Dict

import pytest

from src.services.break_1to2 import pool as pool_mod


def _row(
    code: str,
    *,
    height: int = 1,
    name: str = "",
    fbt: str = "093500",
    zbc: int = 0,
    industry: str = "半导体",
    amount: float = 5e8,
    hs: float = 5.0,
) -> Dict[str, Any]:
    return {
        "code": code,
        "name": name or f"股{code}",
        "consecutive_boards": height,
        "first_limit_time": fbt,
        "break_count": zbc,
        "turnover_rate": hs,
        "industry": industry,
        "price": 10.0,
        "change_pct": 10.0,
        "amount": amount,
        "seal_amount": 1e8,
    }


CAP_MAX_YUAN = 60e8


class TestUniverseFilters:
    def test_st_is_excluded(self):
        assert pool_mod.in_10cm_universe(_row("600001", name="*ST海核")) is False

    def test_beijing_exchange_is_excluded(self):
        assert pool_mod.in_10cm_universe(_row("830001")) is False
        assert pool_mod.in_10cm_universe(_row("430001")) is False

    @pytest.mark.parametrize("code", ["300001", "301001", "688001", "689001"])
    def test_20cm_is_excluded(self, code):
        assert pool_mod.in_10cm_universe(_row(code)) is False

    def test_main_board_is_included(self):
        assert pool_mod.in_10cm_universe(_row("600001")) is True
        assert pool_mod.in_10cm_universe(_row("000001")) is True


class TestYizi:
    def test_auction_lock_at_0925_is_yizi(self):
        assert pool_mod.is_yizi_first_board(_row("600001", fbt="092500", zbc=0)) is True

    def test_0930_is_not_yizi(self):
        assert pool_mod.is_yizi_first_board(_row("600001", fbt="093000", zbc=0)) is False

    def test_explicit_type_wins_both_ways(self):
        assert pool_mod.is_yizi_first_board(_row("600001", fbt="140000"), limit_up_type="一字板") is True
        assert pool_mod.is_yizi_first_board(_row("600001", fbt="092500"), limit_up_type="T字板") is False

    def test_unknown_type_falls_back_to_inference(self):
        assert pool_mod.is_yizi_first_board(_row("600001", fbt="092500"), limit_up_type="未知") is True


class TestFixedCap:
    def test_cap_is_sixty_yi(self):
        meta = pool_mod.fixed_cap_meta()
        assert meta["cap_max_yuan"] == 6e9
        assert meta["cap_max_yi"] == 60.0
        assert pool_mod.CAP_MAX_YI == 60.0

    def test_cap_is_constant_metadata(self):
        meta = pool_mod.fixed_cap_meta()
        assert meta["tier_label"] == "fixed"
        assert meta["source"] == "fixed"
        assert meta["turnover_yi"] is None
        assert meta["turnover_trillion"] is None
        assert meta["warning"] is None

    def test_dynamic_turnover_helpers_are_gone(self):
        for name in (
            "CAP_TIER_SEGMENTS",
            "CAP_FALLBACK_YI",
            "cap_max_yi_from_turnover",
            "resolve_cap_max",
            "turnover_trillion",
            "clear_turnover_cache",
        ):
            assert not hasattr(pool_mod, name), name


class TestCollectFirstBoards:
    def test_only_first_boards_survive(self):
        pool = [
            _row("600001", height=1),
            _row("600002", height=2),
            _row("600003", height=3),
            _row("600004", height=4),
        ]
        result = pool_mod.collect_first_boards("20261207", cap_max_yuan=CAP_MAX_YUAN, pool=pool)
        assert [row["code"] for row in result["all_first"]] == ["600001"]
        assert result["excluded_non_first"] == 3

    def test_universe_exclusions_are_counted_separately(self):
        pool = [
            _row("600001", height=1),
            _row("600002", height=1, name="ST退市"),
            _row("830001", height=1),
            _row("300001", height=1),
            _row("600003", height=2),
        ]
        result = pool_mod.collect_first_boards("20261207", cap_max_yuan=CAP_MAX_YUAN, pool=pool)
        assert [row["code"] for row in result["all_first"]] == ["600001"]
        assert result["excluded_universe"] == 3
        assert result["excluded_non_first"] == 1

    def test_yizi_first_board_is_dropped(self):
        pool = [_row("600001", height=1, fbt="092500", zbc=0), _row("600002", height=1, fbt="093000")]
        result = pool_mod.collect_first_boards("20261207", cap_max_yuan=CAP_MAX_YUAN, pool=pool)
        assert [row["code"] for row in result["all_first"]] == ["600002"]
        assert result["excluded_yizi"] == 1

    def test_over_cap_is_dropped_and_counted(self):
        big = _row("600001", height=1, amount=100e8, hs=5.0)  # 2000 亿 float cap
        small = _row("600002", height=1, amount=2e8, hs=5.0)  # 40 亿
        result = pool_mod.collect_first_boards("20261207", cap_max_yuan=CAP_MAX_YUAN, pool=[big, small])
        assert [row["code"] for row in result["cap_filtered"]] == ["600002"]
        assert result["excluded_over_cap"] == 1
        assert result["excluded_cap_unknown"] == 0

    def test_missing_cap_is_counted_as_unknown_not_over_cap(self):
        """A candidate without any float cap is a data gap, not an oversized name."""
        blank = _row("600001", height=1, amount=0, hs=0)
        known = _row("600002", height=1, amount=2e8, hs=5.0)
        result = pool_mod.collect_first_boards("20261207", cap_max_yuan=CAP_MAX_YUAN, pool=[blank, known])
        assert [row["code"] for row in result["cap_filtered"]] == ["600002"]
        assert result["excluded_cap_unknown"] == 1
        assert result["excluded_over_cap"] == 0

    def test_themes_group_and_sort_by_seal_time(self):
        pool = [
            _row("600001", industry="半导体", fbt="103000", amount=1e8),
            _row("600002", industry="半导体", fbt="093500", amount=1e8),
            _row("600003", industry="白酒", amount=1e8),
            _row("600004", industry="", amount=1e8),
        ]
        result = pool_mod.collect_first_boards("20261207", cap_max_yuan=CAP_MAX_YUAN, pool=pool)
        assert [row["code"] for row in result["themes"]["半导体"]] == ["600002", "600001"]
        assert result["themes"]["白酒"][0]["code"] == "600003"
        assert result["themes"][pool_mod.UNKNOWN_INDUSTRY][0]["code"] == "600004"

    def test_quote_cap_overrides_amount_derived_cap(self):
        row = _row("600001", amount=5e8, hs=5.0)
        quotes = {"600001": {"circ_mv": 60e8}}
        result = pool_mod.collect_first_boards(
            "20261207", cap_max_yuan=CAP_MAX_YUAN, pool=[row], quotes=quotes
        )
        assert result["cap_filtered"] == []
        assert result["excluded_over_cap"] == 1

    def test_limit_up_type_hook_is_used(self):
        pool = [_row("600001", fbt="140000")]
        result = pool_mod.collect_first_boards(
            "20261207",
            cap_max_yuan=CAP_MAX_YUAN,
            pool=pool,
            limit_up_type_of=lambda row: "一字板",
        )
        assert result["all_first"] == []
        assert result["excluded_yizi"] == 1


class TestFloatCap:
    def test_quote_wins(self):
        row = _row("600001", amount=5e8, hs=5.0)
        assert pool_mod.float_cap_yi(row, quotes={"600001": {"circ_mv": 12.075e9}}) == 120.75

    def test_amount_over_turnover_fallback(self):
        """amount*100/hs = 5e8*100/5 = 100亿."""
        assert pool_mod.float_cap_yi(_row("600001", amount=5e8, hs=5.0)) == 100.0

    def test_unknown(self):
        assert pool_mod.float_cap_yi(_row("600001", amount=0, hs=0)) is None


class TestRowAccessors:
    def test_short_names_are_supported(self):
        row = {"c": "000536", "n": "华映科技", "lbc": 4, "fbt": "092500", "zbc": 3, "hs": 11.7, "hybk": "光学光电"}
        assert pool_mod.code_of(row) == "000536"
        assert pool_mod.name_of(row) == "华映科技"
        assert pool_mod.lbc_of(row) == 4
        assert pool_mod.fbt_of(row) == 92500
        assert pool_mod.zbc_of(row) == 3
        assert pool_mod.hs_of(row) == 11.7
        assert pool_mod.industry_of(row) == "光学光电"

    def test_dsa_names_win(self):
        row = {"code": "000536", "lbc": 9, "consecutive_boards": 4}
        assert pool_mod.lbc_of(row) == 4

    def test_missing_board_count_means_first_board(self):
        """The reference implementation treats a missing lbc as a first board."""
        assert pool_mod.lbc_of({}) == 1
        assert pool_mod.lbc_of({"lbc": ""}) == 1

    def test_explicit_zero_is_not_missing(self):
        assert pool_mod.lbc_of({"consecutive_boards": 0}) == 0
        assert pool_mod.lbc_of({"lbc": 0}) == 0

    def test_colon_formatted_time(self):
        assert pool_mod.fbt_of({"first_limit_time": "09:25:00"}) == 92500

    def test_missing_time_sorts_last(self):
        assert pool_mod.fbt_of({}) == 999999
