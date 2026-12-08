# -*- coding: utf-8 -*-
"""Tests for the limit-up ladder: layering, scoring, promotion, and API shape.

No network: the pure functions are fed hand-built pool rows, and the API tests
mount the router on a bare FastAPI app with the pool reads replaced, so the
request/response contract is exercised without an upstream or a lifespan.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.services.industry import limit_up_ladder as ladder

ROW_FIELDS = {
    "code",
    "name",
    "price",
    "change_pct",
    "consecutive_boards",
    "consecutive_boards_raw",
    "industry",
    "seal_amount_yi",
    "break_count",
    "first_limit_time",
    "last_limit_time",
    "turnover_rate",
    "amount_yi",
    "limit_stat",
    "board_type",
    "is_yizi",
    "seal_strength",
}


def _stock(
    code: str,
    boards: Any = 1,
    *,
    name: str = "",
    industry: str = "半导体",
    seal_amount: float = 1e8,
    amount: float = 5e8,
    break_count: int = 0,
    first: str = "093500",
    last: str = "093500",
) -> Dict[str, Any]:
    return {
        "code": code,
        "name": name or f"股票{code}",
        "price": 10.0,
        "change_pct": 10.0,
        "amount": amount,
        "turnover_rate": 8.0,
        "seal_amount": seal_amount,
        "first_limit_time": first,
        "last_limit_time": last,
        "break_count": break_count,
        "limit_stat": f"{boards}/{boards}" if isinstance(boards, int) else "",
        "consecutive_boards": boards,
        "industry": industry,
    }


# Ten stocks, boards 5/3/2/2/1 x6 -- the level counts are distinct by level.
POOL = [
    _stock("000001", 5, industry="半导体"),
    _stock("000002", 3, industry="半导体"),
    _stock("000003", 2, industry="光学光电"),
    _stock("000004", 2, industry="半导体"),
    _stock("000005", 1),
    _stock("000006", 1),
    _stock("000007", 1),
    _stock("000008", 1),
    _stock("000009", 1),
    _stock("000010", 1),
]


class TestBuildLadder:
    def test_levels_are_descending_and_counts_match(self):
        result = ladder.build_ladder(POOL, as_of="2026-12-04")
        assert result["ok"] is True
        assert result["as_of"] == "2026-12-04"
        assert result["total"] == len(POOL)
        levels = [item["level"] for item in result["levels"]]
        assert levels == sorted(levels, reverse=True)
        assert levels == [5, 3, 2, 1]
        counts = {item["level"]: item["count"] for item in result["levels"]}
        assert counts == {5: 1, 3: 1, 2: 2, 1: 6}
        assert result["max_level"] == 5
        assert result["distribution"] == {"1": 6, "2": 2, "3": 1, "5": 1}

    def test_every_row_carries_the_full_contract(self):
        result = ladder.build_ladder(POOL, as_of="2026-12-04")
        for level in result["levels"]:
            assert 0.0 <= level["avg_seal_strength"] <= 100.0
            assert isinstance(level["industries"], list)
            assert sum(item["count"] for item in level["industries"]) <= level["count"]
            for row in level["stocks"]:
                assert ROW_FIELDS <= set(row), ROW_FIELDS - set(row)
                assert row["seal_amount_yi"] == pytest.approx(1.0)
                assert row["amount_yi"] == pytest.approx(5.0)
                assert row["consecutive_boards"] == level["level"]

    def test_stocks_inside_a_level_are_sorted_by_strength(self):
        strong = _stock("000101", 2, seal_amount=2.5e8, amount=5e8, break_count=0, first="093100")
        weak = _stock("000102", 2, seal_amount=1e6, amount=5e8, break_count=3, first="145500")
        result = ladder.build_ladder([weak, strong], as_of="2026-12-04")
        stocks = result["levels"][0]["stocks"]
        assert [row["code"] for row in stocks] == ["000101", "000102"]
        assert stocks[0]["seal_strength"] > stocks[1]["seal_strength"]

    def test_industry_distribution_is_capped_at_five(self):
        pool = [
            _stock(f"0002{index:02d}", 1, industry=f"行业{index}")
            for index in range(7)
        ]
        result = ladder.build_ladder(pool, as_of="2026-12-04")
        assert len(result["levels"][0]["industries"]) == 5

    def test_levels_are_capped_but_distribution_stays_complete(self, monkeypatch):
        monkeypatch.setattr(ladder, "LADDER_MAX_LEVELS", 2)
        pool = [_stock(f"0003{index:02d}", index + 1) for index in range(4)]
        result = ladder.build_ladder(pool, as_of="2026-12-04")
        assert [item["level"] for item in result["levels"]] == [4, 3]
        assert result["max_level"] == 4
        assert set(result["distribution"]) == {"1", "2", "3", "4"}


class TestMissingBoards:
    def test_none_boards_fall_back_to_one_and_keep_raw(self):
        row = ladder.level_row(_stock("000201", None))
        assert row["consecutive_boards"] == 1
        assert row["consecutive_boards_raw"] is None

    def test_missing_boards_land_on_the_first_level(self):
        pool = [_stock("000202", None), _stock("000203", 2)]
        result = ladder.build_ladder(pool, as_of="2026-12-04")
        assert result["distribution"] == {"1": 1, "2": 1}

    def test_zero_boards_is_treated_as_first_board(self):
        row = ladder.level_row(_stock("000204", 0))
        assert row["consecutive_boards"] == 1
        assert row["consecutive_boards_raw"] == 0


class TestPromotionStats:
    def test_counts_promoted_and_failed_by_level(self):
        previous = [
            _stock("000301", 1),
            _stock("000302", 1),
            _stock("000303", 1),
            _stock("000304", 2),
        ]
        current = [
            _stock("000301", 2),  # promoted 1 -> 2
            _stock("000304", 3),  # promoted 2 -> 3
            _stock("000305", 1),  # new name, not counted
        ]
        stats = ladder.promotion_stats(current, previous)
        assert stats["available"] is True
        assert stats["promoted"] == 2
        assert stats["failed"] == 2
        assert stats["promotion_rate"] == pytest.approx(0.5)
        by_level = {item["from"]: item for item in stats["by_level"]}
        assert by_level[1]["total"] == 3
        assert by_level[1]["promoted"] == 1
        assert by_level[1]["rate"] == pytest.approx(0.3333)
        assert by_level[2]["total"] == 1
        assert by_level[2]["promoted"] == 1
        assert stats["highest_successor"] == {"code": "000304", "name": "股票000304", "level": 3}

    def test_same_board_height_is_not_a_promotion(self):
        previous = [_stock("000311", 2)]
        current = [_stock("000311", 2)]
        stats = ladder.promotion_stats(current, previous)
        assert stats["promoted"] == 0
        assert stats["failed"] == 1

    def test_missing_previous_pool_marks_unavailable(self):
        stats = ladder.promotion_stats(POOL, None)
        assert stats["available"] is False
        assert stats["promotion_rate"] == 0.0
        assert stats["by_level"] == []
        assert stats["highest_successor"]["level"] == 5

    def test_unavailable_promotion_is_reported_in_degraded(self):
        result = ladder.build_ladder(POOL, as_of="2026-12-04")
        assert result["promotion"]["available"] is False
        assert "previous_pool_unavailable" in result["degraded"]

    def test_available_promotion_leaves_degraded_empty(self):
        previous = [_stock("000321", 1)]
        current = [_stock("000321", 2)]
        result = ladder.build_ladder(current, previous_pool=previous, as_of="2026-12-04")
        assert result["promotion"]["available"] is True
        assert result["degraded"] == []


class TestEmptyPool:
    def test_empty_pool_is_a_valid_empty_ladder(self):
        result = ladder.build_ladder([], as_of="2026-12-04")
        assert result["ok"] is True
        assert result["levels"] == []
        assert result["total"] == 0
        assert result["max_level"] == 0
        assert result["distribution"] == {}
        assert "previous_pool_unavailable" in result["degraded"]

    def test_none_and_blank_rows_are_ignored(self):
        result = ladder.build_ladder([None, "oops", {}], as_of="2026-12-04")  # type: ignore[list-item]
        assert result["total"] == 1
        assert result["distribution"] == {"1": 1}


class TestBoardType:
    def test_early_never_broken_seal_is_yizi(self):
        row = ladder.level_row(_stock("000401", 1, first="092500", last="092500", break_count=0))
        assert row["board_type"] == "yizi"
        assert row["is_yizi"] is True

    def test_early_broken_then_resealed_is_t_word(self):
        row = ladder.level_row(_stock("000402", 2, first="092500", last="104500", break_count=1))
        assert row["board_type"] == "t_word"
        assert row["is_yizi"] is False

    def test_late_seal_is_normal(self):
        row = ladder.level_row(_stock("000403", 1, first="134500", last="134500"))
        assert row["board_type"] == "normal"

    def test_broken_and_never_resealed_is_broken(self):
        row = ladder.level_row(_stock("000404", 1, first="093500", last="", break_count=2))
        assert row["board_type"] == "broken"

    def test_missing_times_stay_normal(self):
        row = ladder.level_row(_stock("000405", 1, first="", last="", break_count=0))
        assert row["board_type"] == "normal"

    def test_build_counts_broken_and_yizi(self):
        pool = [
            _stock("000411", 1, first="092500", last="092500"),
            _stock("000412", 1, first="093500", last="", break_count=1),
            _stock("000413", 1, first="134500", last="134500"),
        ]
        result = ladder.build_ladder(pool, as_of="2026-12-04")
        assert result["yizi_count"] == 1
        assert result["broken_count"] == 1


class TestSealStrength:
    def test_strong_seal_outranks_weak_seal_clearly(self):
        strong = ladder.level_row(
            _stock("000501", 1, seal_amount=4e8, amount=5e8, break_count=0, first="093100", last="093100")
        )
        weak = ladder.level_row(
            _stock("000502", 1, seal_amount=5e6, amount=5e8, break_count=3, first="145700", last="145700")
        )
        assert strong["seal_strength"] - weak["seal_strength"] > 40
        assert 0.0 <= weak["seal_strength"] <= 100.0

    def test_breaks_lower_the_score(self):
        clean = ladder.level_row(_stock("000511", 1, break_count=0))
        broken = ladder.level_row(_stock("000512", 1, break_count=3))
        assert clean["seal_strength"] - broken["seal_strength"] == pytest.approx(
            ladder.STRENGTH_BREAK_PENALTY * 3
        )

    def test_break_penalty_is_capped(self):
        # The penalty is 8 per break and saturates at 30, i.e. after 4 breaks.
        two = ladder.level_row(_stock("000521", 1, seal_amount=0, amount=0, break_count=2))
        three = ladder.level_row(_stock("000522", 1, seal_amount=0, amount=0, break_count=3))
        four = ladder.level_row(_stock("000523", 1, seal_amount=0, amount=0, break_count=4))
        ten = ladder.level_row(_stock("000524", 1, seal_amount=0, amount=0, break_count=10))
        assert two["seal_strength"] - three["seal_strength"] == pytest.approx(
            ladder.STRENGTH_BREAK_PENALTY
        )
        assert four["seal_strength"] == ten["seal_strength"]

    def test_missing_seal_time_scores_neutral_timing(self):
        no_time = ladder.level_row(_stock("000531", 1, seal_amount=0, amount=0, first="", last=""))
        # No ratio input + neutral timing + no breaks
        assert no_time["seal_strength"] == pytest.approx(ladder.STRENGTH_TIME_NEUTRAL, abs=0.1)
        # An unknown seal time must not read as sealed at the open.
        early = ladder.level_row(_stock("000532", 1, seal_amount=0, amount=0, first="093000", last="093000"))
        assert early["seal_strength"] > no_time["seal_strength"]

    def test_early_seal_scores_higher_than_late_seal(self):
        early = ladder.level_row(_stock("000541", 1, first="093000", last="093000"))
        late = ladder.level_row(_stock("000542", 1, first="145900", last="145900"))
        assert early["seal_strength"] > late["seal_strength"]


# --------------------------------------------------------------------------
# API surface
# --------------------------------------------------------------------------


@pytest.fixture()
def api(monkeypatch):
    """Mount the ladder router with both pool reads replaced by fixtures.

    ``_fetch_pool`` is stubbed per session date so the endpoint's date
    resolution (current session, previous session, explicit date) is what gets
    asserted.
    """
    from api.v1.endpoints import ladder as ladder_endpoint

    previous = [
        _stock("000601", 1),
        _stock("000602", 1),
        _stock("000603", 2),
    ]
    current = [
        _stock("000601", 2),
        _stock("000603", 3),
        _stock("000604", 1),
        _stock("000605", 1),
    ]
    pools = {
        "2026-12-04": current,
        "2026-12-03": previous,
    }
    calls: List[str] = []

    def fake_fetch(trade_date):
        key = trade_date.isoformat()
        calls.append(key)
        return list(pools.get(key, [])), None

    monkeypatch.setattr(ladder_endpoint, "_fetch_pool", fake_fetch)
    monkeypatch.setattr(
        ladder_endpoint,
        "_session_dates",
        lambda: (date(2026, 12, 4), date(2026, 12, 3)),
    )

    app = FastAPI()
    app.include_router(ladder_endpoint.router, prefix="/api/v1/ladder")
    return TestClient(app), calls


class TestLadderApi:
    def test_root_returns_the_ladder(self, api):
        client, calls = api
        response = client.get("/api/v1/ladder/")
        assert response.status_code == 200
        payload = response.json()
        assert payload["ok"] is True
        assert payload["as_of"] == "2026-12-04"
        assert payload["total"] == 4
        assert payload["max_level"] == 3
        assert payload["distribution"] == {"1": 2, "2": 1, "3": 1}
        assert payload["promotion"]["available"] is True
        assert payload["promotion"]["promoted"] == 2
        assert set(payload["levels"][0]["stocks"][0]) >= ROW_FIELDS
        # Current session plus the previous session, once each.
        assert calls == ["2026-12-04", "2026-12-03"]

    def test_levels_returns_only_the_distribution(self, api):
        client, _ = api
        response = client.get("/api/v1/ladder/levels")
        assert response.status_code == 200
        payload = response.json()
        assert set(payload) == {"distribution", "max_level", "total"}
        assert payload["distribution"] == {"1": 2, "2": 1, "3": 1}
        assert payload["max_level"] == 3
        assert payload["total"] == 4

    def test_invalid_date_degrades_without_500(self, api):
        client, _ = api
        response = client.get("/api/v1/ladder/", params={"date": "2026/12/04"})
        assert response.status_code == 200
        payload = response.json()
        assert payload["ok"] is False
        assert payload["levels"] == []
        assert "invalid_date" in payload["degraded"]
        assert payload["error"] == "invalid_date"

    def test_explicit_date_compares_against_the_session_before_it(self, api):
        client, calls = api
        response = client.get("/api/v1/ladder/", params={"date": "2026-12-03"})
        assert response.status_code == 200
        payload = response.json()
        assert payload["ok"] is True
        assert payload["as_of"] == "2026-12-03"
        # 2026-12-03 as the shown day, 2026-12-02 as its previous session.
        assert calls == ["2026-12-03", "2026-12-02"]

    def test_missing_previous_session_marks_promotion_unavailable(self, monkeypatch):
        from api.v1.endpoints import ladder as ladder_endpoint

        monkeypatch.setattr(ladder_endpoint, "_session_dates", lambda: (date(2026, 12, 4), None))
        monkeypatch.setattr(
            ladder_endpoint,
            "_fetch_pool",
            lambda trade_date: ([_stock("000701", 1)], None),
        )
        app = FastAPI()
        app.include_router(ladder_endpoint.router, prefix="/api/v1/ladder")
        payload = TestClient(app).get("/api/v1/ladder/").json()
        assert payload["ok"] is True
        assert payload["promotion"]["available"] is False
        assert "previous_pool_unavailable" in payload["degraded"]
        assert "previous_trade_date_unavailable" in payload["degraded"]

    def test_empty_current_session_falls_back_to_the_last_session(self, monkeypatch):
        """Before the open the current pool is legitimately empty; show the last one."""
        from api.v1.endpoints import ladder as ladder_endpoint

        previous = [_stock("000801", 2)]
        monkeypatch.setattr(ladder_endpoint, "_session_dates", lambda: (date(2026, 12, 4), date(2026, 12, 3)))
        monkeypatch.setattr(
            ladder_endpoint,
            "_fetch_pool",
            lambda trade_date: (
                (list(previous), None) if trade_date == date(2026, 12, 3) else ([], None)
            ),
        )
        app = FastAPI()
        app.include_router(ladder_endpoint.router, prefix="/api/v1/ladder")
        payload = TestClient(app).get("/api/v1/ladder/").json()
        assert payload["ok"] is True
        assert payload["as_of"] == "2026-12-03"
        assert payload["max_level"] == 2
        assert "current_session_pool_empty" in payload["degraded"]

    def test_no_pool_anywhere_reports_unavailable(self, monkeypatch):
        from api.v1.endpoints import ladder as ladder_endpoint

        monkeypatch.setattr(ladder_endpoint, "_session_dates", lambda: (date(2026, 12, 4), date(2026, 12, 3)))
        monkeypatch.setattr(ladder_endpoint, "_fetch_pool", lambda trade_date: ([], None))
        app = FastAPI()
        app.include_router(ladder_endpoint.router, prefix="/api/v1/ladder")
        payload = TestClient(app).get("/api/v1/ladder/").json()
        assert payload["ok"] is False
        assert payload["levels"] == []
        assert "limit_up_pool_unavailable" in payload["degraded"]

    def test_requested_date_without_a_pool_says_so(self, api):
        client, _ = api
        payload = client.get("/api/v1/ladder/", params={"date": "2026-11-02"}).json()
        assert payload["ok"] is False
        assert payload["as_of"] == "2026-11-02"
        assert "requested_date_unavailable" in payload["degraded"]

    def test_upstream_failure_degrades_without_500(self, api, monkeypatch):
        from api.v1.endpoints import ladder as ladder_endpoint

        def boom(trade_date):
            raise RuntimeError("upstream down")

        monkeypatch.setattr(ladder_endpoint, "_fetch_pool", boom)
        client, _ = api
        response = client.get("/api/v1/ladder/")
        assert response.status_code == 200
        payload = response.json()
        assert payload["ok"] is False
        assert payload["levels"] == []
        assert payload["error"]
