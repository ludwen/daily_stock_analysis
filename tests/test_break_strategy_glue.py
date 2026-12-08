# -*- coding: utf-8 -*-
"""Tests for the glue layer: catalogue tagging and run forwarding.

The glue is deliberately thin — the engine owns filtering and scoring — so the
only things worth asserting are the family tag and that ``trade_date`` reaches
the engine unchanged (and that a blank date resolves to a real session).
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from api.v1.endpoints import break_strategy_glue as glue


class TestCatalogue:
    def test_two_strategies_with_family(self):
        items = glue.list_break_strategies()
        assert [item["id"] for item in items] == ["break_1to2_d0", "break_1to2_d1"]
        assert {item["family"] for item in items} == {"break_1to2"}

    def test_cohorts_and_labels(self):
        items = glue.list_break_strategies()
        assert [item["cohort"] for item in items] == ["d0_first", "d1_first"]
        assert [item["short_label"] for item in items] == ["D0", "D1"]

    def test_metadata_survives_tagging(self):
        for item in glue.list_break_strategies():
            assert item["name"]
            assert item["description"]
            assert item["board_gate"]
            assert item["stock_gate"]
            assert item["risk_note"]


class TestRunForwarding:
    def test_trade_date_is_forwarded(self, monkeypatch):
        captured: Dict[str, Any] = {}

        def fake_run(strategy_id: str, **kwargs: Any) -> Dict[str, Any]:
            captured["strategy_id"] = strategy_id
            captured.update(kwargs)
            return {"ok": True, "picks": [], "rejected": {}, "degraded": []}

        monkeypatch.setattr("src.services.break_1to2.run_strategy", fake_run)
        result = glue.run_break_strategy("break_1to2_d0", trade_date="2026-12-03")
        assert result["ok"] is True
        assert captured["strategy_id"] == "break_1to2_d0"
        assert captured["trade_date"] == "20261203"
        assert captured["use_popularity"] is False

    def test_limit_and_popularity_are_forwarded(self, monkeypatch):
        captured: Dict[str, Any] = {}

        def fake_run(strategy_id: str, **kwargs: Any) -> Dict[str, Any]:
            captured.update(kwargs)
            return {"ok": True, "picks": [], "rejected": {}, "degraded": []}

        monkeypatch.setattr("src.services.break_1to2.run_strategy", fake_run)
        glue.run_break_strategy("break_1to2_d1", trade_date="20261203", use_popularity=True, limit=5)
        assert captured["use_popularity"] is True
        assert captured["limit"] == 5

    def test_blank_date_resolves_to_latest_session(self, monkeypatch):
        captured: Dict[str, Any] = {}

        def fake_run(strategy_id: str, **kwargs: Any) -> Dict[str, Any]:
            captured.update(kwargs)
            return {"ok": True, "picks": [], "rejected": {}, "degraded": []}

        monkeypatch.setattr("src.services.break_1to2.run_strategy", fake_run)
        monkeypatch.setattr(
            "src.services.break_1to2.calendar.latest_trade_date",
            lambda: "20261208",
        )
        glue.run_break_strategy("break_1to2_d0")
        assert captured["trade_date"] == "20261208"

    def test_unusable_calendar_degrades(self, monkeypatch):
        monkeypatch.setattr("src.services.break_1to2.calendar.latest_trade_date", lambda: None)
        result = glue.run_break_strategy("break_1to2_d0", trade_date="")
        assert result["ok"] is False
        assert result["picks"] == []
        assert "trade_calendar_unavailable" in result["degraded"]


class TestEngineContract:
    """A live call through the glue must keep the engine's result contract."""

    @pytest.fixture()
    def pools(self) -> Dict[str, List[Dict[str, Any]]]:
        def row(code: str, height: int, industry: str = "半导体") -> Dict[str, Any]:
            return {
                "code": code,
                "name": f"股{code}",
                "consecutive_boards": height,
                "first_limit_time": "093500",
                "break_count": 0,
                "turnover_rate": 5.0,
                "industry": industry,
                "price": 10.0,
                "change_pct": 10.0,
                "amount": 2e8,
                "seal_amount": 1e8,
            }

        return {
            "20261201": [row("600001", 2)],
            "20261202": [row("600001", 7)],
            "20261203": [row("600101", 1), row("600102", 1, "白酒")],
            "20261204": [],
        }

    def test_result_shape(self, pools, monkeypatch):
        from src.services.break_1to2 import context as break_context

        monkeypatch.setattr(break_context, "default_pool_loader", lambda day: list(pools.get(day) or []))
        monkeypatch.setattr(
            "src.services.break_1to2.strategy.build_day_concept_stats",
            lambda zt_pool, **kwargs: {},
        )
        monkeypatch.setattr(
            "src.services.break_1to2.strategy.stock_concepts",
            lambda code, **kwargs: [],
        )
        result = glue.run_break_strategy("break_1to2_d0", trade_date="20261203")
        assert result["ok"] is True
        for key in ("strategy", "cohort", "picks", "stats", "rejected", "degraded", "as_of", "auction_day"):
            assert key in result
        assert result["cohort"] == "d0_first"
        assert all(pick["consecutive_boards"] == 1 for pick in result["picks"])
