# -*- coding: utf-8 -*-
"""Tests for the break-1to2 API adapter.

The engine had unit tests but the adapter in :mod:`api.v1.endpoints.industry`
had none, so a signature mismatch between the adapter and the glue (which
forwarded ``pool`` / ``cap_yi`` / ``quote_loader``) only surfaced as a live 500.
These tests drive the real HTTP surface and would fail on that mismatch.
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.endpoints import industry as industry_endpoint
from src.services.break_1to2 import strategy as break_strategy

STRATEGY_RUN = "/api/v1/industry/strategy/run"
STRATEGY_LIST = "/api/v1/industry/strategy/list"


def _row(code: str, *, height: int = 1, industry: str = "半导体") -> Dict[str, Any]:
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


# 20261201 has no space leader, 20261202 does (7 boards) and it is gone on the
# 3rd, so the 3rd is a break day whose first boards can be scored.
POOLS: Dict[str, List[Dict[str, Any]]] = {
    "20261201": [_row("600001", height=2)],
    "20261202": [_row("600001", height=7)],
    "20261203": [_row("600101"), _row("600102", industry="白酒")],
    "20261204": [],
}


@pytest.fixture()
def client(monkeypatch):
    """Mount the real router and keep every upstream offline."""
    monkeypatch.setattr(
        break_strategy,
        "default_pool_loader",
        lambda day: list(POOLS.get(str(day)) or []),
    )
    monkeypatch.setattr(
        break_strategy,
        "build_day_concept_stats",
        lambda zt_pool, **kwargs: {},
    )
    monkeypatch.setattr(
        break_strategy,
        "stock_concepts",
        lambda code, **kwargs: [],
    )
    # The run cache must never short-circuit these assertions.
    monkeypatch.setattr(industry_endpoint, "_read_strategy_run_cache", lambda *a, **k: None)
    monkeypatch.setattr(industry_endpoint, "_write_strategy_run_cache", lambda *a, **k: None)

    app = FastAPI()
    app.include_router(industry_endpoint.router, prefix="/api/v1/industry")
    return TestClient(app)


class TestStrategyRunEndpoint:
    def test_break_strategy_returns_200_not_500(self, client):
        response = client.get(
            STRATEGY_RUN,
            params={"strategy_id": "break_1to2_d0", "trade_date": "20261203", "limit": 3},
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        for key in ("ok", "picks", "degraded"):
            assert key in payload
        assert payload["ok"] is True
        assert payload["as_of"] == "20261203"
        assert isinstance(payload["picks"], list) and payload["picks"]
        assert payload["cap_yi"] == 60.0
        assert payload["cap_max_yuan"] == 6e9

    def test_default_date_degrades_without_a_500(self, client):
        """No trade date means "latest session"; an empty pool is a degrade."""
        response = client.get(STRATEGY_RUN, params={"strategy_id": "break_1to2_d1"})
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["ok"] is False
        assert payload["picks"] == []
        assert break_strategy.DEGRADED_NO_BREAK_SIGNAL in payload["degraded"]

    def test_use_popularity_is_accepted(self, client):
        response = client.get(
            STRATEGY_RUN,
            params={
                "strategy_id": "break_1to2_d0",
                "trade_date": "20261203",
                "use_popularity": "false",
            },
        )
        assert response.status_code == 200, response.text
        assert "ok" in response.json()

    def test_cap_yi_query_param_is_gone(self, client):
        """The ceiling is fixed at 60亿, so a cap tier knob must not exist."""
        schema = industry_endpoint.router.routes
        run_routes = [route for route in schema if getattr(route, "path", "") == "/strategy/run"]
        assert run_routes, "strategy/run route must be registered"
        names = {param.name for param in run_routes[0].dependant.query_params}
        assert "cap_yi" not in names
        assert {"strategy_id", "limit", "trade_date", "use_popularity"} <= names


class TestStrategyListEndpoint:
    def test_break_family_is_listed_once(self, client):
        response = client.get(STRATEGY_LIST)
        assert response.status_code == 200, response.text
        items = response.json()["strategies"]
        break_items = [item for item in items if item.get("family") == "break_1to2"]
        assert len(break_items) == 2
        assert [item["id"] for item in break_items] == ["break_1to2_d0", "break_1to2_d1"]
        for item in break_items:
            for key in ("id", "name", "short_label", "cohort"):
                assert item.get(key), f"{item.get('id')} missing {key}"


class TestRunCacheScope:
    def _patch_cache(self, monkeypatch) -> Dict[str, Any]:
        """In-memory cache keyed by the real cache key, so keys are what is tested."""
        store: Dict[str, Any] = {}

        def fake_read(strategy_id: str, board_type: str, limit: int, trade_date: str = ""):
            key = industry_endpoint._strategy_run_cache_key(strategy_id, board_type, limit, trade_date)
            return store.get(key.cache_key)

        def fake_write(
            strategy_id: str,
            board_type: str,
            limit: int,
            trade_date: str,
            result: Dict[str, Any],
        ) -> None:
            key = industry_endpoint._strategy_run_cache_key(strategy_id, board_type, limit, trade_date)
            store[key.cache_key] = result

        monkeypatch.setattr(industry_endpoint, "_read_strategy_run_cache", fake_read)
        monkeypatch.setattr(industry_endpoint, "_write_strategy_run_cache", fake_write)
        return store

    def test_cache_key_carries_the_requested_trade_date(self):
        today = industry_endpoint._strategy_run_cache_key("break_1to2_d0", "break", 3)
        monday = industry_endpoint._strategy_run_cache_key("break_1to2_d0", "break", 3, "20261207")
        friday = industry_endpoint._strategy_run_cache_key("break_1to2_d0", "break", 3, "2026-12-04")
        assert monday.cache_key != friday.cache_key
        assert monday.cache_key != today.cache_key
        assert "20261207" in monday.cache_key
        assert "20261204" in friday.cache_key

    def test_different_trade_dates_each_hit_the_engine(self, monkeypatch):
        store = self._patch_cache(monkeypatch)
        calls: List[str] = []

        def fake_run(strategy_id: str, **kwargs: Any) -> Dict[str, Any]:
            calls.append(str(kwargs.get("trade_date") or ""))
            return {"ok": True, "picks": [{"code": "600001"}], "rejected": {}, "degraded": []}

        monkeypatch.setattr("src.services.break_1to2.run_strategy", fake_run)

        industry_endpoint._run_break_strategy("break_1to2_d0", limit=3, trade_date="20261204")
        industry_endpoint._run_break_strategy("break_1to2_d0", limit=3, trade_date="20261207")
        assert calls == ["20261204", "20261207"], "each trade date must run on its own"
        assert len(store) == 2

    def test_same_trade_date_is_served_from_cache(self, monkeypatch):
        self._patch_cache(monkeypatch)
        calls: List[str] = []

        def fake_run(strategy_id: str, **kwargs: Any) -> Dict[str, Any]:
            calls.append(str(kwargs.get("trade_date") or ""))
            return {"ok": True, "picks": [{"code": "600001"}], "rejected": {}, "degraded": []}

        monkeypatch.setattr("src.services.break_1to2.run_strategy", fake_run)

        first = industry_endpoint._run_break_strategy("break_1to2_d0", limit=3, trade_date="20261204")
        second = industry_endpoint._run_break_strategy("break_1to2_d0", limit=3, trade_date="20261204")
        assert calls == ["20261204"]
        assert first == second


class TestAdapterForwardsArguments:
    def test_popularity_flag_reaches_the_glue(self, monkeypatch):
        captured: Dict[str, Any] = {}

        def fake_glue(strategy_id: str, **kwargs: Any) -> Dict[str, Any]:
            captured.update(kwargs)
            return {"ok": False, "picks": [], "rejected": {}, "degraded": ["no_break_signal"]}

        monkeypatch.setattr("api.v1.endpoints.break_strategy_glue.run_break_strategy", fake_glue)
        monkeypatch.setattr(industry_endpoint, "_read_strategy_run_cache", lambda *a, **k: None)
        monkeypatch.setattr(industry_endpoint, "_write_strategy_run_cache", lambda *a, **k: None)

        industry_endpoint._run_break_strategy(
            "break_1to2_d0",
            limit=5,
            trade_date="20261207",
            use_popularity=True,
        )
        assert captured == {
            "trade_date": "20261207",
            "use_popularity": True,
            "limit": 5,
        }
