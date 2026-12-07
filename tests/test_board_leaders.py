# -*- coding: utf-8 -*-
"""Unit tests for board leaders and sector aggregation.

Covers the three role classifications, the aggregation fallback, and the
board-role filter. No network access: quotes are injected directly.
"""

from __future__ import annotations

from typing import Any, Dict, List

import pandas as pd
import pytest

from src.data_service.sector_aggregate import AGGREGATED_SOURCE, aggregate_board_quotes
from src.services.industry.board_leaders import (
    ROLE_CAPITAL,
    ROLE_LEADER,
    ROLE_STRONG,
    classify_board,
)
from src.services.screening.filter import apply_hard_filters
from src.services.screening.models import HardFilterConfig


def _quote(
    name: str,
    change: float,
    amount: float,
    turnover: float | None,
    volume_ratio: float | None,
    price: float = 10.0,
) -> Dict[str, Any]:
    return {
        "name": name,
        "change_pct": change,
        "amount": amount,
        "turnover_rate": turnover,
        "volume_ratio": volume_ratio,
        "price": price,
    }


@pytest.fixture()
def board_fixture():
    """Ten constituents spanning leader / strong / capital profiles."""
    quotes = {
        "600001": _quote("大盘龙头", 5.0, 5e9, 3.0, 1.5),
        "600002": _quote("强势股A", 9.0, 1e8, 8.0, 2.5),
        "600003": _quote("强势股B", 7.5, 9e7, 7.0, 1.9),
        "600004": _quote("资金股A", 1.5, 2e8, 18.0, 2.0),
        "600005": _quote("资金股B", 0.8, 1.5e8, 15.0, 1.6),
        "600006": _quote("普通1", -1.0, 1e8, 2.0, 1.0),
        "600007": _quote("普通2", 0.2, 8e7, 1.5, 0.9),
        "600008": _quote("普通3", -2.0, 6e7, 1.0, 0.8),
        "600009": _quote("普通4", 0.5, 5e7, 1.2, 1.1),
        "600010": _quote("普通5", -0.5, 4e7, 0.8, 0.7),
    }
    stocks = [{"code": code, "name": quote["name"]} for code, quote in quotes.items()]
    return stocks, quotes


class TestClassifyBoard:
    def test_returns_three_roles(self, board_fixture):
        stocks, quotes = board_fixture
        result = classify_board(stocks, quotes, limit=3)
        assert set(result) >= {ROLE_LEADER, ROLE_STRONG, ROLE_CAPITAL}

    def test_leader_is_highest_score_with_size(self, board_fixture):
        stocks, quotes = board_fixture
        result = classify_board(stocks, quotes, limit=3)
        codes = [row["code"] for row in result[ROLE_LEADER]]
        # The 5e9-turnover name must be present; tiny names must not crowd out
        # the board representative.
        assert "600001" in codes

    def test_strong_requires_real_move_and_volume(self, board_fixture):
        stocks, quotes = board_fixture
        result = classify_board(stocks, quotes, limit=3)
        for row in result[ROLE_STRONG]:
            assert row["change_pct"] >= 3.0
            assert (row["volume_ratio"] or 0) >= 1.2

    def test_capital_requires_high_turnover_and_positive_change(self, board_fixture):
        stocks, quotes = board_fixture
        result = classify_board(stocks, quotes, limit=3)
        for row in result[ROLE_CAPITAL]:
            assert row["change_pct"] > 0

    def test_roles_respect_limit(self, board_fixture):
        stocks, quotes = board_fixture
        result = classify_board(stocks, quotes, limit=2)
        assert len(result[ROLE_LEADER]) <= 2
        assert len(result[ROLE_STRONG]) <= 2
        assert len(result[ROLE_CAPITAL]) <= 2

    def test_empty_quotes_yield_empty_roles(self, board_fixture):
        stocks, _ = board_fixture
        result = classify_board(stocks, {})
        assert result[ROLE_LEADER] == []
        assert result[ROLE_STRONG] == []
        assert result[ROLE_CAPITAL] == []

    def test_missing_turnover_marks_capital_degraded(self):
        """Without turnover data the capital role must say it degraded."""
        stocks = [{"code": f"60000{i}", "name": f"S{i}"} for i in range(1, 6)]
        quotes = {
            f"60000{i}": _quote(f"S{i}", 2.0, 1e8, None, 1.5)
            for i in range(1, 6)
        }
        result = classify_board(stocks, quotes, limit=2)
        assert result["degraded"] is True
        for row in result[ROLE_CAPITAL]:
            assert row.get("degraded") is True

    def test_all_declining_board_has_no_strong(self):
        stocks = [{"code": f"60000{i}", "name": f"S{i}"} for i in range(1, 5)]
        quotes = {f"60000{i}": _quote(f"S{i}", -2.0, 1e8, 2.0, 1.0) for i in range(1, 5)}
        result = classify_board(stocks, quotes, limit=3)
        assert result[ROLE_STRONG] == []

    def test_scores_are_populated(self, board_fixture):
        stocks, quotes = board_fixture
        result = classify_board(stocks, quotes, limit=3)
        for role in (ROLE_LEADER, ROLE_STRONG, ROLE_CAPITAL):
            for row in result[role]:
                assert 0 <= row["hot_score"] <= 100


class TestSectorAggregate:
    def test_aggregates_change_and_amount(self, monkeypatch):
        from src.data_service import sector_aggregate

        quotes = {
            "600519": _quote("贵州茅台", 2.0, 1e8, 1.0, 1.0),
            "000858": _quote("五粮液", -1.0, 3e8, 1.0, 1.0),
        }

        class FakeFetcher:
            def fetch_all(self, codes):
                return quotes

        monkeypatch.setattr(
            sector_aggregate,
            "get_batch_quote_fetcher",
            lambda: FakeFetcher(),
        )
        boards = [
            {"name": "白酒Ⅲ", "bk_code": "BK1575", "stocks": [{"code": "600519"}, {"code": "000858"}]}
        ]
        rows = aggregate_board_quotes(boards)
        assert len(rows) == 1
        row = rows[0]
        # Equal-weighted mean of +2% and -1%.
        assert row["change_pct"] == 0.5
        assert row["amount"] == 4e8
        assert row["rise_count"] == 1
        assert row["fall_count"] == 1
        assert row["source"] == AGGREGATED_SOURCE
        assert row["leader_stock"] == "贵州茅台"

    def test_accepts_legacy_amount_yuan_field(self, monkeypatch):
        """Older batch payloads used ``amount_yuan``; must not report zero."""
        from src.data_service import sector_aggregate

        quotes = {"600519": {"name": "贵州茅台", "change_pct": 1.0, "amount_yuan": 5e8}}

        class FakeFetcher:
            def fetch_all(self, codes):
                return quotes

        monkeypatch.setattr(
            sector_aggregate, "get_batch_quote_fetcher", lambda: FakeFetcher()
        )
        rows = aggregate_board_quotes([{"name": "x", "stocks": [{"code": "600519"}]}])
        assert rows[0]["amount"] == 5e8

    def test_empty_boards(self):
        assert aggregate_board_quotes([]) == []

    def test_fetch_failure_returns_empty(self, monkeypatch):
        from src.data_service import sector_aggregate

        class Boom:
            def fetch_all(self, codes):
                raise RuntimeError("upstream down")

        monkeypatch.setattr(sector_aggregate, "get_batch_quote_fetcher", lambda: Boom())
        rows = aggregate_board_quotes([{"name": "x", "stocks": [{"code": "600519"}]}])
        assert rows == []


class TestBoardRoleFilter:
    def test_filters_by_role(self):
        df = pd.DataFrame(
            {
                "code": ["600001", "600002", "600003"],
                "name": ["A", "B", "C"],
                "board_role": ["leader", "strong", "capital"],
            }
        )
        out = apply_hard_filters(df, HardFilterConfig(board_role_whitelist=["leader"]))
        assert out["code"].tolist() == ["600001"]

    def test_multiple_roles(self):
        df = pd.DataFrame(
            {
                "code": ["600001", "600002", "600003"],
                "name": ["A", "B", "C"],
                "board_role": ["leader", "strong", "capital"],
            }
        )
        out = apply_hard_filters(
            df, HardFilterConfig(board_role_whitelist=["leader", "strong"])
        )
        assert set(out["code"].tolist()) == {"600001", "600002"}

    def test_no_whitelist_passes_all(self):
        df = pd.DataFrame({"code": ["600001"], "name": ["A"], "board_role": ["leader"]})
        out = apply_hard_filters(df, HardFilterConfig())
        assert len(out) == 1

    def test_missing_column_returns_empty(self):
        """Role column is enrichment output; absence must not raise."""
        df = pd.DataFrame({"code": ["600001"], "name": ["A"]})
        out = apply_hard_filters(df, HardFilterConfig(board_role_whitelist=["leader"]))
        assert out.empty

    def test_case_insensitive(self):
        df = pd.DataFrame(
            {"code": ["600001"], "name": ["A"], "board_role": ["LEADER"]}
        )
        out = apply_hard_filters(df, HardFilterConfig(board_role_whitelist=["leader"]))
        assert len(out) == 1


class TestBoardScopeResolution:
    def test_explicit_scope_wins(self):
        from src.services.screening.pipeline import _resolve_board_scope

        filters = HardFilterConfig(board_scope="白酒Ⅲ", industry_whitelist=["化学制剂"])
        assert _resolve_board_scope(filters) == "白酒Ⅲ"

    def test_single_industry_whitelist_is_used(self):
        from src.services.screening.pipeline import _resolve_board_scope

        filters = HardFilterConfig(industry_whitelist=["白酒Ⅲ"])
        assert _resolve_board_scope(filters) == "白酒Ⅲ"

    def test_multiple_industries_do_not_infer_scope(self):
        from src.services.screening.pipeline import _resolve_board_scope

        filters = HardFilterConfig(industry_whitelist=["白酒Ⅲ", "化学制剂"])
        assert _resolve_board_scope(filters) == ""

    def test_empty(self):
        from src.services.screening.pipeline import _resolve_board_scope

        assert _resolve_board_scope(HardFilterConfig()) == ""
