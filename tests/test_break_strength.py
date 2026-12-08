# -*- coding: utf-8 -*-
"""Tests for :mod:`src.services.break_1to2.strength`.

Every threshold is asserted against the values copied from the reference
implementation, because the four pillars are only meaningful on those anchors.
"""

from __future__ import annotations

import pytest

from src.services.break_1to2 import strength


class TestMinutesAfterOpen:
    def test_open_is_zero(self):
        assert strength.minutes_after_open(93000) == 0.0

    def test_afternoon_open_is_120_minutes(self):
        """13:00 is 120 trading minutes after 09:30: the lunch break does not count."""
        assert strength.minutes_after_open(130000) == 120.0

    def test_late_morning(self):
        assert strength.minutes_after_open(113000) == 120.0

    def test_lunch_break_is_clamped(self):
        assert strength.minutes_after_open(121500) == 120.0

    def test_afternoon_progresses(self):
        """14:30 is 210 trading minutes after 09:30 (300 natural minus the 90 lunch minutes)."""
        assert strength.minutes_after_open(143000) == 210.0

    def test_missing_time_is_large(self):
        assert strength.minutes_after_open(0) > 9000


class TestSpeedScore:
    def test_auction(self):
        assert strength.speed_score(93000, None) == 95.0

    def test_late_session(self):
        assert strength.speed_score(140000, None) == 48.0

    def test_pattern_bonus_is_additive(self):
        assert strength.speed_score(140000, "午后直线拉升") == 66.0

    def test_score_is_capped(self):
        assert strength.speed_score(93000, "午后直线拉升") == 100.0


class TestPositionScore:
    def test_all_hits(self):
        features = {
            "shape": "独苗",
            "theme_rank_is_first": True,
            "concept_rank_is_first": True,
            "concept_heat": "概念热(≥2涨停)",
        }
        assert strength.position_score(features) == 100.0

    def test_no_hits(self):
        assert strength.position_score({}) == 40.0


class TestQualityScore:
    def test_yizi_rush_penalties(self):
        features = {"zbc": 0, "hs": 10, "limit_up_type": "一字板"}
        assert strength.quality_score(features, "直线抢板(0→10)") == 58.0

    def test_repeated_breaks_penalised(self):
        features = {"zbc": 2, "hs": 25, "limit_up_type": "换手板"}
        assert strength.quality_score(features, "盘中蓄势封板") == 50.0


class TestHeatScore:
    def test_rank_surge_and_amount(self):
        score, detail = strength.heat_score(
            {"em_popularity_rank": 5, "em_popularity_rank_delta": 200, "amount_ratio_pct": 20}
        )
        assert score == 86.0
        assert detail["rank_pts"] == 48.0
        assert detail["surge_pts"] == 6.0
        assert detail["amount_pts"] == 12.0

    def test_unknown_rank_is_base_only(self):
        score, _ = strength.heat_score({"em_popularity_rank": None})
        assert score == 20.0

    def test_tiers(self):
        assert strength.heat_score({"em_popularity_rank": 20})[0] == 60.0
        assert strength.heat_score({"em_popularity_rank": 200})[0] == 32.0
        assert strength.heat_score({"em_popularity_rank": 900})[0] == 20.0
        assert strength.heat_score({"amount_ratio_pct": 5})[0] == 23.0


class TestClassifyPullStyle:
    @pytest.mark.parametrize(
        ("fbt", "hs", "zbc", "expected"),
        [
            (93000, 5.0, 0, "竞价封板"),
            (93500, 2.0, 0, "直线抢板(0→10)"),
            (101000, 8.0, 1, "快速拉升(+5→10)"),
            (105000, 8.0, 0, "盘中蓄势封板"),
            (150000, 8.0, 0, "午后直线拉升"),
            (102000, 30.0, 0, "盘中蓄势封板"),
        ],
    )
    def test_paths(self, fbt, hs, zbc, expected):
        style, _meta = strength.classify_pull_style(fbt, hs, zbc)
        assert style == expected

    def test_repeated_breaks_have_no_style(self):
        style, meta = strength.classify_pull_style(101000, 8.0, 2)
        assert style is None
        assert "seal_mins" in meta

    def test_early_morning_strong_seal(self):
        style, _ = strength.classify_pull_style(100000, 20.0, 0)
        assert style == "早盘强势封板"


class TestBoardSpeedPattern:
    def test_surge_override(self):
        pattern = strength.board_speed_pattern(
            fbt=140000, zbc=0, hs=10.0, concept_heat="概念热(≥2涨停)", surge_pattern="午后直线拉升"
        )
        assert pattern == "午后直线拉升"

    def test_falls_back_to_pull_style(self):
        pattern = strength.board_speed_pattern(fbt=93000, zbc=0, hs=5.0, concept_heat="概念冷(<2涨停)")
        assert pattern == "竞价封板"


class TestComposite:
    def test_weighted_total_has_one_decimal(self):
        features = {
            "fbt": 93000,
            "zbc": 0,
            "hs": 10.0,
            "concept_heat": "概念热(≥2涨停)",
            "shape": "独苗",
            "theme_rank_is_first": True,
            "concept_rank_is_first": True,
            "limit_up_type": "换手板",
            "amount_ratio_pct": 20,
        }
        payload = strength.compute_first_board_strength(features)
        breakdown = payload["strength_breakdown"]
        expected = round(
            breakdown["speed"] * 0.30
            + breakdown["heat"] * 0.30
            + breakdown["position"] * 0.25
            + breakdown["quality"] * 0.15,
            1,
        )
        assert payload["first_board_strength"] == expected
        assert payload["first_board_strength_label"] == "强(≥75)"

    def test_labels(self):
        assert strength.strength_label(75) == "强(≥75)"
        assert strength.strength_label(60) == "中(55-75)"
        assert strength.strength_label(54.9) == "弱(<55)"


class TestMaxCandidates:
    def test_per_cohort(self):
        assert strength.max_candidates_for_cohort("d1_first") == 15
        assert strength.max_candidates_for_cohort("d0_first") == 12
        assert strength.max_candidates_for_cohort("unknown") == 12
