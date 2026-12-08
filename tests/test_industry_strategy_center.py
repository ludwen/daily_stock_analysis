# -*- coding: utf-8 -*-
"""Tests for the board strategy centre: engine, budget, and API surface.

No network: boards, board history, constituents and quotes are injected. The
API tests mount the real router on a bare FastAPI app so the request/response
contract is exercised without the full application lifespan.
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.services.industry import board_strategy as bs

PICK_FIELDS = {
    "rank",
    "code",
    "name",
    "board",
    "board_bk",
    "board_phase",
    "board_phase_label",
    "board_change_pct",
    "board_breadth",
    "board_chg_5d",
    "board_main_net_inflow_yi",
    "board_activity_label",
    "price",
    "change_pct",
    "turnover_rate",
    "volume_ratio",
    "amount_yi",
    "main_inflow_pct",
    "activity_score",
    "activity_label",
    "chase_risk",
    "chase_risk_label",
    "estimated_premium_pct",
    "best_entry",
    "best_entry_label",
    "trend",
    "signals",
    "verdict_reasons",
    "explain",
    "score",
}

TREND_FIELDS = {
    "chg_5d",
    "chg_10d",
    "ma5",
    "ma20",
    "price_vs_ma20_pct",
    "pct_in_20d_range",
    "rise_days_5d",
}


def _bars(start: float, step: float, count: int = 25) -> List[Dict[str, Any]]:
    return [
        {
            "date": f"2026-11-{index + 1:02d}",
            "close": start + step * index,
            "open": start + step * index,
            "high": start + step * index,
            "low": start + step * index,
            "amount": 1e9,
            "change_pct": 0.6 if step >= 0 else -0.6,
            "turnover_pct": 2.0,
        }
        for index in range(count)
    ]


def _quote(
    name: str,
    *,
    change: float,
    price: float,
    open_price: float,
    high: float,
    low: float,
    turnover: float,
    volume_ratio: float,
    amount: float,
    inflow: float | None = None,
) -> Dict[str, Any]:
    return {
        "name": name,
        "price": price,
        "open_price": open_price,
        "high": high,
        "low": low,
        "change_pct": change,
        "turnover_rate": turnover,
        "volume_ratio": volume_ratio,
        "amount": amount,
        "main_net_inflow": inflow,
    }


BOARDS = [
    {
        "bk_code": "BK1575",
        "name": "白酒Ⅲ",
        "change_pct": 2.4,
        "amount": 6e9,
        "rise_count": 16,
        "fall_count": 4,
        "leader_stock": "突破股",
        "main_net_inflow": 4e8,
    },
    {
        "bk_code": "BK0477",
        "name": "半导体Ⅲ",
        "change_pct": 1.9,
        "amount": 9e9,
        "rise_count": 14,
        "fall_count": 6,
        "leader_stock": "追高股",
        "main_net_inflow": 6e8,
    },
    {
        "bk_code": "BK0727",
        "name": "退潮板块",
        "change_pct": -1.2,
        "amount": 2e9,
        "rise_count": 5,
        "fall_count": 15,
        "leader_stock": "逆势股",
        "main_net_inflow": -1e8,
    },
]


SERIES = {
    "ok": True,
    "as_of": "2026-12-04",
    "settled": True,
    "series": {
        "BK1575": _bars(100.0, 0.6),
        "BK0477": _bars(100.0, 0.2),
        "BK0727": _bars(120.0, -0.4),
    },
    "summaries": {
        "BK1575": {"chg_5d": 4.2, "chg_10d": 7.0, "rise_days_5d": 4, "amount_ma5": 4e9, "bars_count": 25},
        "BK0477": {"chg_5d": 1.1, "chg_10d": 2.0, "rise_days_5d": 3, "amount_ma5": 6e9, "bars_count": 25},
        "BK0727": {"chg_5d": 5.5, "chg_10d": 9.0, "rise_days_5d": 2, "amount_ma5": 3e9, "bars_count": 25},
    },
}

QUOTES = {
    # breakout: up 2.8%, closed at the high, volume expanded
    "600001": _quote("突破股", change=2.8, price=10.28, open_price=10.0, high=10.3, low=10.0, turnover=5.0, volume_ratio=1.6, amount=4e8, inflow=4e7),
    # chase: ran 6% from the open, already far above any sane entry
    "600002": _quote("追高股", change=6.4, price=10.64, open_price=10.0, high=10.7, low=10.0, turnover=9.0, volume_ratio=1.8, amount=8e8, inflow=1e8),
    # dip: flat-ish day with turnover above the board median
    "600003": _quote("低吸股", change=0.4, price=10.04, open_price=10.0, high=10.2, low=9.95, turnover=4.0, volume_ratio=1.3, amount=2e8, inflow=2e7),
    # ebbing-board rebound: up against a falling board, big turnover
    "600004": _quote("逆势股", change=2.2, price=10.22, open_price=10.0, high=10.25, low=9.98, turnover=6.0, volume_ratio=1.4, amount=5e8, inflow=3e7),
    # quiet name, should never rank
    "600005": _quote("缩量股", change=-0.2, price=9.98, open_price=10.0, high=10.05, low=9.9, turnover=0.3, volume_ratio=0.5, amount=1e7),
}

CONSTITUENTS = {
    "BK1575": [
        {"code": "600001", "name": "突破股"},
        {"code": "600002", "name": "追高股"},
        {"code": "600003", "name": "低吸股"},
        {"code": "600005", "name": "缩量股"},
    ],
    "BK0477": [{"code": "600001", "name": "突破股"}, {"code": "600002", "name": "追高股"}],
    "BK0727": [{"code": "600004", "name": "逆势股"}, {"code": "600005", "name": "缩量股"}],
}


def _stock_loader(token: str) -> List[Dict[str, Any]]:
    return CONSTITUENTS.get(token, [])


class _QuoteRecorder:
    """Quote loader that records every call so the test can assert "once"."""

    def __init__(self, quotes: Dict[str, Dict[str, Any]] | None = None) -> None:
        self.calls: List[List[str]] = []
        self._quotes = quotes if quotes is not None else QUOTES

    def __call__(self, codes: List[str]) -> Dict[str, Dict[str, Any]]:
        self.calls.append(list(codes))
        return {code: self._quotes[code] for code in codes if code in self._quotes}


@pytest.fixture()
def recorder() -> _QuoteRecorder:
    return _QuoteRecorder()


class TestStrategyCatalog:
    def test_four_strategies_with_required_fields(self):
        metas = bs.list_strategies()
        assert [meta["id"] for meta in metas] == list(bs.STRATEGY_IDS)
        for meta in metas:
            for key in ("id", "name", "description", "plain_summary", "board_gate", "stock_gate", "risk_note", "icon"):
                assert meta.get(key), f"{meta.get('id')} missing {key}"

    def test_unknown_strategy_is_rejected(self, recorder):
        result = bs.run_strategy(
            "not_a_strategy",
            boards=BOARDS,
            board_series=SERIES,
            stock_loader=_stock_loader,
            quote_loader=recorder,
        )
        assert result["ok"] is False
        assert result["picks"] == []
        assert recorder.calls == []


class TestStrategyRuns:
    @pytest.mark.parametrize("spec_id", bs.STRATEGY_IDS)
    def test_every_strategy_returns_structured_picks(self, spec_id, recorder):
        result = bs.run_strategy(
            spec_id,
            boards=BOARDS,
            board_series=SERIES,
            stock_loader=_stock_loader,
            quote_loader=recorder,
            limit=6,
        )
        assert result["ok"] is True
        assert result["as_of"] == "2026-12-04"
        assert result["boards_total"] == len(BOARDS)
        assert result["boards_scanned"] <= len(BOARDS)
        assert result["boards_matched"] >= result["boards_scanned"]
        assert isinstance(result["rejected"], dict)
        assert isinstance(result["degraded"], list)
        for pick in result["picks"]:
            assert PICK_FIELDS <= set(pick), PICK_FIELDS - set(pick)
            assert 0.0 <= pick["score"] <= 100.0
            assert pick["board_phase"] in ("rising", "igniting", "ebbing", "freezing", "neutral")
            assert pick["best_entry"] in ("chase", "dip", "breakout", "avoid")
            assert isinstance(pick["verdict_reasons"], list)
            assert pick["explain"].endswith("。")
            assert set(pick["trend"]) >= TREND_FIELDS
        ranks = [pick["rank"] for pick in result["picks"]]
        assert ranks == list(range(1, len(ranks) + 1))

    def test_hot_board_momentum_rejects_chase_risk(self, recorder):
        result = bs.run_strategy(
            "hot_board_momentum",
            boards=BOARDS,
            board_series=SERIES,
            stock_loader=_stock_loader,
            quote_loader=recorder,
        )
        codes = [pick["code"] for pick in result["picks"]]
        assert "600002" not in codes, "a stock already up 6% from the open must not be picked"
        assert result["rejected"]["chase"]["count"] >= 1
        assert any(sample["code"] == "600002" for sample in result["rejected"]["chase"]["samples"])
        assert all(pick["chase_risk"] != "high" for pick in result["picks"])
        assert all(pick["best_entry"] == "breakout" for pick in result["picks"])

    def test_ignition_dip_requires_activity(self, recorder):
        result = bs.run_strategy(
            "ignition_dip",
            boards=BOARDS,
            board_series=SERIES,
            stock_loader=_stock_loader,
            quote_loader=recorder,
        )
        assert result["boards_matched"] == 1
        assert all(pick["best_entry"] == "dip" for pick in result["picks"])
        assert all((pick["activity_score"] or 0) >= 50 for pick in result["picks"])

    def test_ebb_rebound_only_positive_against_falling_board(self, recorder):
        result = bs.run_strategy(
            "ebb_rebound",
            boards=BOARDS,
            board_series=SERIES,
            stock_loader=_stock_loader,
            quote_loader=recorder,
        )
        assert all(pick["board_phase"] == "ebbing" for pick in result["picks"])
        assert all((pick["change_pct"] or 0) > 0 for pick in result["picks"])

    def test_capital_rotation_needs_inflow_and_breadth(self, recorder):
        result = bs.run_strategy(
            "capital_rotation",
            boards=BOARDS,
            board_series=SERIES,
            stock_loader=_stock_loader,
            quote_loader=recorder,
        )
        assert result["boards_matched"] == 2  # the outflow board is excluded
        assert all(pick["board_bk"] != "BK0727" for pick in result["picks"])
        inflows = [pick["main_inflow_pct"] or 0 for pick in result["picks"]]
        assert inflows == sorted(inflows, reverse=True)


class TestBudgetAndDegradation:
    def test_stock_budget_trims_and_reports(self, recorder, monkeypatch):
        # Isolate the global cap: this test is about MAX_STOCKS, not the
        # per-board cap, so lift the per-board limit for one oversized board.
        monkeypatch.setattr(bs, "MAX_STOCKS_PER_BOARD", bs.MAX_STOCKS + 100)
        wide_boards = [
            {
                "bk_code": "BK9001",
                "name": "宽板块",
                "change_pct": 2.2,
                "amount": 1e10,
                "rise_count": 300,
                "fall_count": 20,
                "main_net_inflow": 1e8,
            }
        ]
        wide_series = {
            "ok": True,
            "as_of": "2026-12-04",
            "series": {"BK9001": _bars(100.0, 0.6)},
            "summaries": {"BK9001": {"chg_5d": 4.0, "amount_ma5": 5e9, "bars_count": 25}},
        }
        wide_quotes = {
            f"60{index:04d}": _quote(
                f"S{index}", change=2.5, price=10.25, open_price=10.0, high=10.3, low=10.0,
                turnover=5.0, volume_ratio=1.6, amount=1e8,
            )
            for index in range(bs.MAX_STOCKS + 25)
        }
        stocks = [{"code": code, "name": f"S{index}"} for index, code in enumerate(wide_quotes)]

        loader = _QuoteRecorder(wide_quotes)
        result = bs.run_strategy(
            "hot_board_momentum",
            boards=wide_boards,
            board_series=wide_series,
            stock_loader=lambda token: stocks,
            quote_loader=loader,
        )
        assert bs.DEGRADED_BUDGET in result["degraded"]
        assert loader.calls and len(loader.calls[0]) == bs.MAX_STOCKS
        assert result["stocks_scanned"] <= bs.MAX_STOCKS

    def test_per_board_quota_keeps_other_boards_in_play(self, recorder, monkeypatch):
        """One oversized board must not starve the rest of the run."""
        monkeypatch.setattr(bs, "MAX_STOCKS_PER_BOARD", 2)
        huge = {
            "bk_code": "BK9101", "name": "巨板块", "change_pct": 2.5, "amount": 1e10,
            "rise_count": 90, "fall_count": 10, "main_net_inflow": 3e8,
        }
        small = {
            "bk_code": "BK9102", "name": "小板块", "change_pct": 2.1, "amount": 5e9,
            "rise_count": 14, "fall_count": 6, "main_net_inflow": 2e8,
        }
        series = {
            "ok": True, "as_of": "2026-12-04",
            "series": {"BK9101": _bars(100.0, 0.6), "BK9102": _bars(100.0, 0.6)},
            "summaries": {
                "BK9101": {"chg_5d": 4.0, "amount_ma5": 5e9, "bars_count": 25},
                "BK9102": {"chg_5d": 4.0, "amount_ma5": 5e9, "bars_count": 25},
            },
        }
        quotes = {
            f"30{index:04d}": _quote(
                f"H{index}", change=2.5, price=10.25, open_price=10.0, high=10.3, low=10.0,
                turnover=5.0, volume_ratio=1.6, amount=1e8,
            )
            for index in range(10)
        }
        stocks = {
            "BK9101": [{"code": code, "name": f"H{index}"} for index, code in enumerate(quotes)],
            "BK9102": [{"code": "300009", "name": "H9"}],
        }
        result = bs.run_strategy(
            "hot_board_momentum",
            boards=[huge, small],
            board_series=series,
            stock_loader=lambda token: stocks.get(token, []),
            quote_loader=_QuoteRecorder(quotes),
        )
        assert bs.DEGRADED_BOARD_TRUNCATED in result["degraded"]
        # 2 from the oversized board + 1 from the small board, not 10 + 1.
        assert result["stocks_scanned"] <= 3

    def test_missing_board_history_degrades_without_raising(self, recorder):
        result = bs.run_strategy(
            "hot_board_momentum",
            boards=BOARDS,
            board_series={},
            stock_loader=_stock_loader,
            quote_loader=recorder,
        )
        assert result["ok"] is True
        assert "board_history_unavailable" in result["degraded"]
        assert result["picks"] == []

    def test_quote_failure_degrades(self):
        def boom(codes):
            raise RuntimeError("upstream down")

        result = bs.run_strategy(
            "hot_board_momentum",
            boards=BOARDS,
            board_series=SERIES,
            stock_loader=_stock_loader,
            quote_loader=boom,
        )
        assert result["ok"] is True
        assert "quote_unavailable" in result["degraded"]
        assert result["picks"] == []


class TestRunAllStrategies:
    def test_quotes_fetched_exactly_once(self, recorder):
        payload = bs.run_all_strategies(
            boards=BOARDS,
            board_series=SERIES,
            stock_loader=_stock_loader,
            quote_loader=recorder,
        )
        assert len(recorder.calls) == 1
        assert set(payload["strategies"]) == set(bs.STRATEGY_IDS)
        assert payload["boards_scanned"] == len(BOARDS)
        for result in payload["strategies"].values():
            assert result["ok"] is True
            assert isinstance(result["picks"], list)

    def test_shared_quotes_reach_every_strategy(self, recorder):
        payload = bs.run_all_strategies(
            boards=BOARDS,
            board_series=SERIES,
            stock_loader=_stock_loader,
            quote_loader=recorder,
        )
        matched = {
            spec_id: result["boards_matched"] for spec_id, result in payload["strategies"].items()
        }
        assert matched["hot_board_momentum"] == 1
        assert matched["ignition_dip"] == 1
        assert matched["ebb_rebound"] == 1


# --------------------------------------------------------------------------
# API surface
# --------------------------------------------------------------------------


@pytest.fixture()
def api(monkeypatch):
    """Mount the real industry router without the app lifespan.

    Assembly is replaced with the injected snapshot so the endpoint contract
    (paths, query params, response shape) is what gets asserted. The per-board
    clist prefetch is replaced by an in-memory map so no network is touched.
    """
    from api.v1.endpoints import industry as industry_endpoint

    recorder = _QuoteRecorder()
    prefetch_calls: List[List[str]] = []

    def fake_context(board_type: str):
        return {
            "boards": [dict(board) for board in BOARDS],
            "board_series": SERIES,
            "stock_loader": _stock_loader,
            "quote_loader": recorder,
            "degraded": [],
            "unresolved": [],
        }

    def fake_prefetch(boards, limit_per_board=60):
        prefetch_calls.append([str(board.get("bk_code") or "") for board in boards])
        return dict(QUOTES), []

    monkeypatch.setattr(industry_endpoint, "_assemble_strategy_context", fake_context)
    monkeypatch.setattr(industry_endpoint, "_fetch_board_quotes", fake_prefetch)
    monkeypatch.setattr(industry_endpoint, "_attach_stock_trends", lambda picks: picks)
    # The run result is cached per trade date to keep tab switching instant.
    # These tests assert the assembly path, so the cache must not short-circuit.
    monkeypatch.setattr(industry_endpoint, "_read_strategy_run_cache", lambda *a, **k: None)
    monkeypatch.setattr(industry_endpoint, "_write_strategy_run_cache", lambda *a, **k: None)

    app = FastAPI()
    app.include_router(industry_endpoint.router, prefix="/api/v1/industry")
    return TestClient(app), prefetch_calls


class TestStrategyApi:
    def test_strategy_list(self, api):
        client, _ = api
        response = client.get("/api/v1/industry/strategy/list")
        assert response.status_code == 200
        payload = response.json()
        ids = [item["id"] for item in payload["strategies"]]
        # The board strategies must all be present and keep their order.
        assert ids[: len(bs.STRATEGY_IDS)] == list(bs.STRATEGY_IDS)
        # The list now also carries the break-1to2 family, tagged so the UI can
        # group them without hardcoding ids.
        families = {item.get("family") for item in payload["strategies"]}
        assert "board" in families
        break_ids = [item["id"] for item in payload["strategies"] if item.get("family") == "break_1to2"]
        assert break_ids == ["break_1to2_d0", "break_1to2_d1"]

    def test_strategy_run(self, api):
        client, prefetches = api
        response = client.get(
            "/api/v1/industry/strategy/run",
            params={"strategy_id": "hot_board_momentum", "limit": 3},
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["ok"] is True
        assert payload["strategy"]["id"] == "hot_board_momentum"
        assert payload["as_of"] == "2026-12-04"
        assert isinstance(payload["picks"], list)
        assert isinstance(payload["rejected"], dict)
        assert isinstance(payload["degraded"], list)
        # One prefetch round for the whole run: quotes are resolved once.
        assert len(prefetches) == 1

    def test_strategy_run_unknown_id_is_404(self, api):
        client, _ = api
        response = client.get("/api/v1/industry/strategy/run", params={"strategy_id": "nope"})
        assert response.status_code == 404

    def test_strategy_overview(self, api):
        client, prefetches = api
        response = client.get("/api/v1/industry/strategy/overview")
        assert response.status_code == 200
        payload = response.json()
        assert set(payload["board_phase_counts"]) == set(("rising", "igniting", "ebbing", "freezing", "neutral"))
        assert sum(payload["board_phase_counts"].values()) == len(BOARDS)
        assert set(payload["all_strategies"]) == set(bs.STRATEGY_IDS)
        assert len(payload["top_inflow_boards"]) <= 5
        assert len(payload["top_breadth_boards"]) <= 5
        for row in payload["top_inflow_boards"]:
            assert {"bk_code", "name", "main_net_inflow_yi", "breadth", "phase_label"} <= set(row)
        # All four strategies share one prefetch round, not one each.
        assert len(prefetches) == 1, "overview must fetch quotes once for all strategies"


class TestBoardQuotesEnrichment:
    @pytest.fixture()
    def quotes_api(self, monkeypatch):
        from api.v1.endpoints import industry as industry_endpoint

        def fake_raw(board_type, *, force_refresh=False, trade_date=""):
            return {
                "ok": True,
                "status": "eastmoney",
                "board_type": board_type,
                "source": "eastmoney",
                "boards": [dict(board) for board in BOARDS],
                "count": len(BOARDS),
                "as_of": "2026-12-04",
            }

        monkeypatch.setattr(industry_endpoint, "_raw_board_quotes", fake_raw)
        monkeypatch.setattr(
            industry_endpoint.bm,
            "build_board_multi_period",
            lambda codes, limit=120, budget_seconds=None, as_of=None: SERIES,
        )
        monkeypatch.setattr(industry_endpoint, "_schedule_remaining_warmup", lambda rows, history: None)
        app = FastAPI()
        app.include_router(industry_endpoint.router, prefix="/api/v1/industry")
        return TestClient(app)

    def test_history_budget_is_forwarded_and_cap_reported(self, monkeypatch):
        """History must finish inside the page budget and say when it truncated."""
        import api.v1.endpoints.industry as endpoint

        captured = {}

        def fake_build(codes, *, limit=120, budget_seconds=None):
            # Record the request-path call only; background warming may run too.
            captured.setdefault("codes", list(codes))
            captured.setdefault("budget", budget_seconds)
            return {"ok": True, "as_of": "2026-12-04", "series": {}, "summaries": {}}

        monkeypatch.setattr(endpoint, "_raw_board_quotes", lambda board_type, *, force_refresh=False, trade_date="": {
            "ok": True, "status": "eastmoney", "board_type": board_type, "source": "eastmoney",
            "boards": [dict(board) for board in BOARDS], "count": len(BOARDS), "as_of": "2026-12-04",
        })
        monkeypatch.setattr(endpoint.bm, "build_board_multi_period", fake_build)
        monkeypatch.setattr(endpoint, "BOARD_HISTORY_MAX_BOARDS", 2)
        # Warming is a separate concern; keep it out of a request-path assertion.
        monkeypatch.setattr(endpoint, "_schedule_remaining_warmup", lambda rows, history: None)

        table, history = endpoint._build_board_table("industry", include_metrics=True)
        # The point is that history is bounded by a positive budget forwarded to
        # the data layer, not that it equals one specific (operational) knob.
        assert isinstance(captured["budget"], float) and captured["budget"] > 0
        assert len(captured["codes"]) == 2
        assert "board_history_truncated" in table["degraded"]
        assert history["ok"] is True

    def test_unmapped_board_is_reported(self, monkeypatch):
        """A board with no Shenwan counterpart must be named, not silently dropped."""
        import api.v1.endpoints.industry as endpoint

        monkeypatch.setattr(
            endpoint,
            "_assemble_strategy_context",
            lambda board_type: {
                "boards": [{
                    "bk_code": "BK9999", "name": "不存在的板块", "change_pct": 2.4, "amount": 6e9,
                    "rise_count": 16, "fall_count": 4, "main_net_inflow": 4e8,
                }],
                "board_series": SERIES,
                "stock_loader": lambda token: [],
                "quote_loader": _QuoteRecorder(),
                "degraded": [],
                "unresolved": ["BK9999"],
            },
        )
        monkeypatch.setattr(endpoint, "_fetch_board_quotes", lambda boards, limit_per_board=60: ({}, []))
        app = FastAPI()
        app.include_router(endpoint.router, prefix="/api/v1/industry")
        response = TestClient(app).get(
            "/api/v1/industry/strategy/run", params={"strategy_id": "hot_board_momentum"}
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["picks"] == []
        assert "board_unmapped" in payload["degraded"]
        assert payload["unmapped_boards"] == ["BK9999"]

    def test_board_quotes_adds_metrics_without_breaking_old_fields(self, quotes_api):
        response = quotes_api.get("/api/v1/industry/board-quotes")
        assert response.status_code == 200
        payload = response.json()
        assert payload["metrics_available"] is True
        assert payload["metrics_as_of"] == "2026-12-04"
        row = next(item for item in payload["boards"] if item["bk_code"] == "BK1575")
        for key in ("bk_code", "name", "change_pct", "amount", "rise_count", "fall_count", "leader_stock"):
            assert key in row
        assert row["breadth"] == pytest.approx(0.8)
        assert row["phase"] == "rising"
        assert row["phase_label"] == "主升"
        assert row["chg_5d"] == pytest.approx(4.2)
        assert row["amount_yi"] == pytest.approx(60.0)
        assert row["metrics_available"] is True

    def test_board_quotes_include_metrics_false_skips_history(self, quotes_api):
        response = quotes_api.get("/api/v1/industry/board-quotes", params={"include_metrics": "false"})
        assert response.status_code == 200
        payload = response.json()
        assert payload["metrics_available"] is False
        row = payload["boards"][0]
        assert row["phase"] is None
        assert row["chg_5d"] is None


class TestBoardQuotesTradeDate:
    @pytest.fixture()
    def trade_date_api(self, monkeypatch):
        import datetime as dt

        from api.v1.endpoints import industry as industry_endpoint

        monkeypatch.setattr(
            industry_endpoint,
            "_board_session_dates",
            lambda: (dt.date(2026, 12, 8), dt.date(2026, 12, 5)),
        )
        monkeypatch.setattr(
            industry_endpoint.bm,
            "build_board_multi_period",
            lambda codes, limit=120, budget_seconds=None, as_of=None: {
                "ok": True,
                "as_of": as_of or "2026-12-04",
                "series": {},
                "summaries": {},
            },
        )
        monkeypatch.setattr(industry_endpoint, "_schedule_remaining_warmup", lambda rows, history: None)
        app = FastAPI()
        app.include_router(industry_endpoint.router, prefix="/api/v1/industry")
        return TestClient(app), industry_endpoint

    def test_invalid_trade_date_returns_422(self, trade_date_api):
        client, _ = trade_date_api
        response = client.get("/api/v1/industry/board-quotes", params={"trade_date": "20261204"})
        assert response.status_code == 422

    def test_archive_hit_returns_archived_view(self, trade_date_api, monkeypatch):
        client, endpoint = trade_date_api

        def fake_historical(board_type, trade_date, *, force_refresh=False):
            assert trade_date == "2026-12-04"
            return {
                "ok": True,
                "status": "archived",
                "view_mode": "archived",
                "board_type": board_type,
                "source": "eastmoney",
                "boards": [dict(BOARDS[0])],
                "count": 1,
                "as_of": trade_date,
                "trade_date": trade_date,
            }

        monkeypatch.setattr(endpoint, "_raw_board_quotes_historical", fake_historical)
        response = client.get(
            "/api/v1/industry/board-quotes",
            params={"trade_date": "2026-12-04", "include_metrics": "false"},
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["view_mode"] == "archived"
        assert payload["trade_date"] == "2026-12-04"
        assert payload["status"] == "archived"

    def test_archive_miss_rebuilds_from_daily(self, trade_date_api, monkeypatch):
        client, endpoint = trade_date_api
        captured = {}

        monkeypatch.setattr(endpoint, "_read_board_quotes_archive", lambda *args, **kwargs: None)

        def fake_rebuild(board_type, trade_date):
            captured["trade_date"] = trade_date
            return {
                "ok": True,
                "status": "historical_daily",
                "view_mode": "historical_daily",
                "board_type": board_type,
                "source": "board_daily_rebuild",
                "boards": [dict(BOARDS[0])],
                "count": 1,
                "as_of": trade_date,
                "trade_date": trade_date,
                "degraded": ["archive_miss_rebuilt_from_daily"],
            }

        monkeypatch.setattr(endpoint, "_rebuild_board_quotes_from_daily", fake_rebuild)
        response = client.get(
            "/api/v1/industry/board-quotes",
            params={"trade_date": "2026-12-04"},
        )
        assert response.status_code == 200
        payload = response.json()
        assert captured["trade_date"] == "2026-12-04"
        assert payload["view_mode"] == "historical_daily"
        assert payload["status"] == "historical_daily"
        assert "archive_miss_rebuilt_from_daily" in (payload.get("degraded") or [])

    def test_future_trade_date_is_rejected(self, trade_date_api):
        client, _ = trade_date_api
        response = client.get(
            "/api/v1/industry/board-quotes",
            params={"trade_date": "2099-01-01", "include_metrics": "false"},
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["ok"] is False
        assert "invalid_date" in payload["degraded"]
