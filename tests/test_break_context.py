# -*- coding: utf-8 -*-
"""Tests for the break-day detection and D0 / D1 context resolution.

The context layer is where the strategy is easiest to get wrong, so every
assertion here is about *which days* get scanned and *which day* the auction is
expected on — not about scoring. Pools are injected; nothing touches the network.
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from src.services.break_1to2 import context as ctx


def _row(
    code: str,
    *,
    height: int = 1,
    name: str = "",
    fbt: str = "093500",
    industry: str = "半导体",
    zbc: int = 0,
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
        "amount": 5e8,
        "seal_amount": 1e8,
    }


def _loader(pools: Dict[str, List[Dict[str, Any]]]):
    def load(day: str) -> List[Dict[str, Any]]:
        return list(pools.get(day) or [])

    return load


class TestSpaceLeaderState:
    def test_seven_board_dragon_absent_today_is_broken(self):
        yday = [_row("600001", height=7, name="空间龙")]
        today = [_row("600002", height=1)]
        state = ctx.space_leader_state(today, yday)
        assert state["is_space"] is True
        assert state["broken"] is True
        assert state["leader"]["code"] == "600001"
        assert state["label"] == "空间龙(600001) 7板断"

    def test_seven_to_eight_is_not_broken(self):
        yday = [_row("600001", height=7)]
        today = [_row("600001", height=8)]
        state = ctx.space_leader_state(today, yday)
        assert state["broken"] is False
        assert state["label"] == ""

    def test_same_height_is_broken(self):
        """Still in the pool but no higher board: H -> H failed, so it broke."""
        yday = [_row("600001", height=6)]
        today = [_row("600001", height=6)]
        assert ctx.space_leader_state(today, yday)["broken"] is True

    def test_below_space_minimum_is_not_a_space_leader(self):
        yday = [_row("600001", height=5)]
        today: List[Dict[str, Any]] = []
        state = ctx.space_leader_state(today, yday)
        assert state["is_space"] is False
        assert state["broken"] is False
        assert state["leader"] is None

    def test_earliest_seal_wins_among_equal_height(self):
        yday = [_row("600001", height=8, fbt="101500"), _row("600002", height=8, fbt="093100")]
        state = ctx.space_leader_state([], yday)
        assert state["leader"]["code"] == "600002"


class TestPromotionRate:
    def test_three_of_ten_promote(self):
        yday = [_row(f"6000{index:02d}", height=1) for index in range(10)]
        today = [_row(f"6000{index:02d}", height=2) for index in range(3)]
        assert ctx.promotion_rate_1to2(yday, today) == 0.3

    def test_no_yesterday_first_board_is_unknown(self):
        assert ctx.promotion_rate_1to2([_row("600001", height=3)], []) is None


class TestBreakDayMetrics:
    def test_break_day_returns_full_payload(self):
        pools = {
            "20261204": [
                _row("600001", height=7, name="空间龙", industry="机器人"),
                _row("600010", height=1),
                _row("600011", height=1),
            ],
            "20261207": [_row("600002", height=1), _row("600003", height=1), _row("600010", height=2)],
            "20261208": [_row("600002", height=2)],
        }
        metrics = ctx.break_day_metrics("20261207", pool_loader=_loader(pools))
        assert metrics is not None
        assert metrics["break_day"] == "20261207"
        assert metrics["d1"] == "20261208"
        assert metrics["leader"]["code"] == "600001"
        assert metrics["dragon_theme"] == "机器人"
        assert metrics["y_max_height"] == 7
        assert metrics["market_max_height"] == 2
        assert metrics["first_board_count"] == 2
        # Two first boards on the previous session, one promoted on the break day.
        assert metrics["promotion_1to2"] == 0.5

    def test_non_break_day_returns_none(self):
        pools = {
            "20261204": [_row("600001", height=7)],
            "20261207": [_row("600001", height=8)],
            "20261208": [],
        }
        assert ctx.break_day_metrics("20261207", pool_loader=_loader(pools)) is None

    def test_missing_pool_returns_none(self):
        assert ctx.break_day_metrics("20261207", pool_loader=_loader({})) is None

    def test_yesterday_pool_has_no_first_board(self):
        pools = {
            "20261204": [],
            "20261207": [_row("600002", height=1)],
        }
        assert ctx.break_day_metrics("20261207", pool_loader=_loader(pools)) is None


class TestResolveBreakContexts:
    def test_today_is_break_day_yields_one_d0(self):
        pools = {
            "20261201": [_row("600001", height=7)],
            "20261202": [_row("600002", height=1)],
            "20261203": [_row("600002", height=2)],
        }
        contexts = ctx.resolve_break_contexts("20261202", pool_loader=_loader(pools))
        assert len(contexts) == 1
        only = contexts[0]
        assert only["cohort"] == "d0_first"
        assert only["break_day"] == "20261202"
        assert only["sample_day"] == "20261202"
        assert only["auction_day"] == "20261203"

    def test_break_day_yesterday_yields_d0_and_d1(self):
        """The day after a break: D0 auctions today, D1 auctions tomorrow."""
        pools = {
            "20261201": [_row("600001", height=7)],
            "20261202": [_row("600002", height=1)],
            "20261203": [_row("600003", height=1)],
            "20261204": [_row("600003", height=2)],
        }
        contexts = ctx.resolve_break_contexts("20261203", pool_loader=_loader(pools))
        assert [item["cohort"] for item in contexts] == ["d0_first", "d1_first"]

        d0 = contexts[0]
        assert d0["break_day"] == "20261202"
        assert d0["sample_day"] == "20261202"
        assert d0["auction_day"] == "20261203"

        d1 = contexts[1]
        assert d1["break_day"] == "20261202"
        assert d1["sample_day"] == "20261203"
        assert d1["auction_day"] == "20261204"
        assert d1["space_dragon_label"] == "股600001(600001) 7板断"

    def test_no_break_signal_yields_nothing(self):
        pools = {"20261201": [_row("600001", height=3)], "20261202": [_row("600001", height=4)]}
        assert ctx.resolve_break_contexts("20261202", pool_loader=_loader(pools)) == []

    def test_invalid_date_yields_nothing(self):
        assert ctx.resolve_break_contexts("not-a-date", pool_loader=_loader({})) == []


class TestCalendarHelpers:
    def test_normalize_day(self):
        from src.services.break_1to2.calendar import normalize_day

        assert normalize_day("2026-12-07") == "20261207"
        assert normalize_day("20261207") == "20261207"
        assert normalize_day("") == ""

    def test_prev_and_next_skip_weekend(self):
        from src.services.break_1to2.calendar import next_trade_date, prev_trade_date

        # 2026-12-04 is a Friday, so the next session is Monday the 7th.
        assert prev_trade_date("20261207") == "20261204"
        assert next_trade_date("20261204") == "20261207"

    def test_recent_trade_dates_is_ascending(self):
        from src.services.break_1to2.calendar import recent_trade_dates

        days = recent_trade_dates("20261207", 5)
        assert days[-1] == "20261207"
        assert days == sorted(days)
        assert len(days) == 5


@pytest.mark.parametrize("loader_state", [None, {}])
def test_default_loader_path_is_not_exercised_offline(loader_state):
    """Guard: every test above injects a loader, so no network is touched."""
    assert ctx.resolve_break_contexts("20261207", pool_loader=_loader(loader_state or {})) == []
