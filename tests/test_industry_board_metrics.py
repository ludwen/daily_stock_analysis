# -*- coding: utf-8 -*-
"""Unit tests for board/stock metric heuristics.

Pure functions only: no network, no data layer. Every case pins one documented
threshold so an accidental knob change shows up as a test failure.
"""

from __future__ import annotations

import pytest

from src.services.industry import board_metrics as bm


def _bar(close: float, change_pct: float = 0.0, amount: float = 1e8, turnover: float = 1.0) -> dict:
    return {
        "date": "2026-12-04",
        "close": close,
        "open": close,
        "high": close,
        "low": close,
        "amount": amount,
        "change_pct": change_pct,
        "turnover_pct": turnover,
    }


class TestClassifyBoardPhase:
    def test_rising(self):
        phase = bm.classify_board_phase(
            {"chg_5d": 4.0, "change_pct": 1.2, "breadth": 0.62, "amount": 2e9, "amount_ma5": 1e9}
        )
        assert phase == "rising"

    def test_igniting(self):
        phase = bm.classify_board_phase(
            {"chg_5d": 0.8, "change_pct": 2.4, "breadth": 0.6, "amount": 3e9, "amount_ma5": 2e9}
        )
        assert phase == "igniting"

    def test_igniting_requires_amount_above_ma5(self):
        """A board up on the day but on shrinking turnover has not started."""
        phase = bm.classify_board_phase(
            {"chg_5d": 0.8, "change_pct": 2.4, "breadth": 0.6, "amount": 1e9, "amount_ma5": 2e9}
        )
        assert phase == "neutral"

    def test_ebbing(self):
        phase = bm.classify_board_phase({"chg_5d": 5.0, "change_pct": -1.4, "breadth": 0.4})
        assert phase == "ebbing"

    def test_freezing(self):
        phase = bm.classify_board_phase({"chg_5d": -4.2, "change_pct": -1.0, "breadth": 0.2})
        assert phase == "freezing"

    def test_missing_history_is_neutral(self):
        """No 5-day change means no phase: guessing here would fake a signal."""
        assert bm.classify_board_phase({}) == "neutral"
        assert bm.classify_board_phase({"change_pct": 3.0, "breadth": 0.9}) == "neutral"

    def test_missing_change_pct_is_neutral(self):
        assert bm.classify_board_phase({"chg_5d": 5.0, "breadth": 0.9}) == "neutral"


class TestComputeBoardMetrics:
    def test_derives_breadth_and_flow_from_counts(self):
        metrics = bm.compute_board_metrics(
            {
                "bk_code": "BK1575",
                "name": "白酒Ⅲ",
                "change_pct": 2.0,
                "amount": 5e9,
                "rise_count": 16,
                "fall_count": 4,
                "main_net_inflow": 3e8,
            },
            [],
            history_summary={"chg_5d": 4.2, "chg_10d": 7.1, "rise_days_5d": 4, "amount_ma5": 4e9, "bars_count": 20},
        )
        assert metrics["breadth"] == pytest.approx(0.8)
        assert metrics["amount_yi"] == pytest.approx(50.0)
        assert metrics["main_net_inflow_yi"] == pytest.approx(3.0)
        assert metrics["main_inflow_pct"] == pytest.approx(6.0)
        assert metrics["phase"] == "rising"
        assert metrics["phase_label"] == "主升"
        assert metrics["activity_label"] == bm.BOARD_ACTIVITY_ACTIVE
        assert metrics["metrics_available"] is True

    def test_without_history_metrics_unavailable(self):
        metrics = bm.compute_board_metrics({"change_pct": 1.0, "amount": 1e9}, [])
        assert metrics["metrics_available"] is False
        assert metrics["phase"] == "neutral"
        assert metrics["chg_5d"] is None


class TestJudgeChaseRisk:
    def test_dip_candidate(self):
        result = bm.judge_chase_risk(
            {
                "price": 10.05,
                "open_price": 10.0,
                "high": 10.2,
                "low": 9.9,
                "change_pct": 0.5,
                "turnover_rate": 4.0,
                "board_turnover_median": 2.0,
            }
        )
        assert result["best_entry"] == "dip"
        assert result["chase_risk"] == "low"
        assert result["suitable"] is True

    def test_breakout_candidate(self):
        result = bm.judge_chase_risk(
            {
                "price": 10.28,
                "open_price": 10.0,
                "high": 10.3,
                "low": 9.99,
                "change_pct": 2.8,
                "volume_ratio": 1.5,
            }
        )
        assert result["best_entry"] == "breakout"
        assert result["chase_risk"] == "low"
        assert result["suitable"] is True

    def test_chasing_a_run_up_stock(self):
        result = bm.judge_chase_risk(
            {
                "price": 10.6,
                "open_price": 10.0,
                "high": 10.65,
                "low": 10.0,
                "change_pct": 6.0,
                "volume_ratio": 1.4,
            }
        )
        assert result["best_entry"] == "chase"
        assert result["chase_risk"] == "high"
        assert result["suitable"] is False
        assert result["estimated_premium_pct"] == pytest.approx(6.0 * 0.5 + round(0.65 / 10.6 * 100, 2) * 0.3, abs=0.05)

    def test_wild_amplitude_is_avoid(self):
        result = bm.judge_chase_risk(
            {"price": 10.0, "open_price": 10.0, "high": 10.6, "low": 9.7, "change_pct": 0.0}
        )
        assert result["best_entry"] == "avoid"
        assert result["chase_risk"] == "high"
        assert result["suitable"] is False

    def test_fade_from_high_is_avoid(self):
        result = bm.judge_chase_risk(
            {"price": 10.0, "open_price": 9.9, "high": 10.8, "low": 9.9, "change_pct": 0.5}
        )
        assert result["best_entry"] == "avoid"
        assert result["suitable"] is False

    def test_limit_up_close_is_avoid(self):
        result = bm.judge_chase_risk(
            {"price": 10.9, "open_price": 10.0, "high": 10.95, "low": 10.0, "change_pct": 9.9}
        )
        assert result["chase_risk"] == "high"
        assert result["best_entry"] == "avoid"

    def test_missing_quote_is_not_suitable(self):
        result = bm.judge_chase_risk({})
        assert result["suitable"] is False
        assert result["best_entry"] == "avoid"


class TestComputeStockActivity:
    def test_ratios_against_board_median(self):
        activity = bm.compute_stock_activity(
            {
                "turnover_rate": 9.0,
                "amount": 3e8,
                "volume_ratio": 2.0,
                "main_net_inflow": 3e7,
            },
            board_turnover_median=3.0,
            board_amount_median=1e8,
        )
        assert activity["turnover_ratio_to_board"] == pytest.approx(3.0)
        assert activity["amount_ratio_to_board"] == pytest.approx(3.0)
        assert activity["main_inflow_pct"] == pytest.approx(10.0)
        assert activity["activity_score"] == 100.0
        assert activity["activity_label"] == "极活跃"

    def test_quiet_stock(self):
        activity = bm.compute_stock_activity(
            {"turnover_rate": 0.4, "amount": 1e7, "volume_ratio": 0.5},
            board_turnover_median=4.0,
            board_amount_median=4e8,
        )
        assert activity["turnover_ratio_to_board"] == pytest.approx(0.1)
        assert activity["activity_label"] in ("清淡", "一般")
        assert 0.0 <= activity["activity_score"] < 30.0

    def test_no_comparable_data(self):
        activity = bm.compute_stock_activity({}, board_turnover_median=None, board_amount_median=None)
        assert activity["activity_label"] == bm.ACTIVITY_UNKNOWN
        assert activity["activity_score"] == 0.0


class TestComputeStockTrend:
    def test_full_window(self):
        bars = [_bar(100 + index) for index in range(25)]
        trend = bm.compute_stock_trend(bars)
        assert trend["bars_count"] == 25
        assert trend["chg_5d"] is not None and trend["chg_5d"] > 0
        assert trend["ma5"] is not None and trend["ma20"] is not None
        assert trend["price_vs_ma20_pct"] is not None and trend["price_vs_ma20_pct"] > 0
        assert trend["pct_in_20d_range"] == pytest.approx(100.0)

    def test_empty_bars(self):
        trend = bm.compute_stock_trend([])
        assert trend["bars_count"] == 0
        assert trend["chg_5d"] is None
        assert trend["ma20"] is None

    def test_too_short_window_stays_none(self):
        trend = bm.compute_stock_trend([_bar(10.0), _bar(10.5)])
        assert trend["chg_5d"] is None
        assert trend["chg_10d"] is None
        assert trend["ma5"] is None


class TestBuildBoardMultiPeriod:
    def test_missing_data_layer_returns_empty(self, monkeypatch):
        import src.data_service.board_history as board_history

        def boom(*args, **kwargs):
            raise RuntimeError("upstream down")

        monkeypatch.setattr(board_history, "fetch_board_daily_batch", boom)
        assert bm.build_board_multi_period(["BK1575"]) == {}

    def test_uses_data_layer_summary_when_present(self, monkeypatch):
        import src.data_service.board_history as board_history

        captured = {}

        def fake_batch(codes, *, limit=120, **kwargs):
            captured["codes"] = codes
            captured["limit"] = limit
            return {
                "ok": True,
                "as_of": "2026-12-04",
                "series": {"BK1575": [_bar(10.0)]},
                "summaries": {"BK1575": {"chg_5d": 4.2, "bars_count": 1}},
            }

        monkeypatch.setattr(board_history, "fetch_board_daily_batch", fake_batch)
        payload = bm.build_board_multi_period(["bk1575"], limit=60)
        assert captured["codes"] == ["BK1575"]
        assert captured["limit"] == 60
        assert payload["summaries"]["BK1575"]["chg_5d"] == pytest.approx(4.2)
        assert payload["as_of"] == "2026-12-04"

    def test_empty_codes_short_circuits(self):
        assert bm.build_board_multi_period([]) == {}
