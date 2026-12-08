# -*- coding: utf-8 -*-
"""Tests for the two break-1to2 strategies.

Everything is injected: pools per session, quote caps, concepts and the
popularity history. Nothing here touches the network, and the central assertion
is the one the previous implementation failed — every pick is a *first* board and
every scanned session comes from a real break signal.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from src.services.break_1to2 import strategy
from src.services.break_1to2.scorer import score_candidate

DRAGON_CODE = "600001"


def _row(
    code: str,
    *,
    height: int = 1,
    name: str = "",
    fbt: str = "093500",
    zbc: int = 0,
    industry: str = "半导体",
    amount: float = 2e8,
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


FIRST_BOARDS_1203 = [
    _row("600101", industry="半导体", fbt="093500"),
    _row("600102", industry="半导体", fbt="100000"),
    _row("600103", industry="白酒", fbt="140000"),
    _row("600104", height=2, industry="半导体"),
    _row("600105", name="ST测试"),
    _row("300106"),
    _row("600107", fbt="092500", zbc=0),
    _row("600108", amount=100e8),
]

FIRST_BOARDS_1204 = [
    _row("600201", industry="机器人", fbt="094000"),
    _row("600202", industry="机器人", fbt="103000"),
]

# 20261201 has no space leader, 20261202 does (7 boards), and it is gone on the
# 3rd -> 20261203 is the break day.
BASE_POOLS: Dict[str, List[Dict[str, Any]]] = {
    "20261201": [_row("600001", height=2)],
    "20261202": [_row(DRAGON_CODE, height=7, name="空间龙", industry="机器人")],
    "20261203": FIRST_BOARDS_1203,
    "20261204": [],
    "20261207": [],
}

CONCEPTS = {
    "600101": [{"code": "BK1001", "name": "半导体"}],
    "600102": [{"code": "BK1001", "name": "半导体"}],
    "600103": [{"code": "BK1002", "name": "白酒"}],
    "600104": [{"code": "BK1001", "name": "半导体"}],
    "600105": [{"code": "BK1002", "name": "白酒"}],
    "300106": [{"code": "BK1001", "name": "半导体"}],
    "600107": [{"code": "BK1001", "name": "半导体"}],
    "600108": [{"code": "BK1001", "name": "半导体"}],
    "600201": [{"code": "BK1003", "name": "机器人"}],
    "600202": [{"code": "BK1003", "name": "机器人"}],
}


def _loader(pools: Dict[str, List[Dict[str, Any]]]):
    def load(day: str) -> List[Dict[str, Any]]:
        return list(pools.get(day) or [])

    return load


def _concepts(code: str) -> List[Dict[str, Any]]:
    return CONCEPTS.get(str(code), [])


def _run(
    strategy_id: str,
    *,
    trade_date: str = "20261203",
    pools: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    use_popularity: bool = False,
    popularity_loader=None,
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    data = BASE_POOLS if pools is None else pools
    return strategy.run_strategy(
        strategy_id,
        trade_date=trade_date,
        pool_loader=_loader(data),
        concept_loader=_concepts,
        popularity_loader=popularity_loader,
        use_popularity=use_popularity,
        limit=limit,
    )


class TestCatalogue:
    def test_two_strategies(self):
        metas = strategy.list_strategies()
        assert [meta["id"] for meta in metas] == list(strategy.STRATEGY_IDS)

    def test_ids_and_cohorts(self):
        metas = {meta["id"]: meta for meta in strategy.list_strategies()}
        assert metas["break_1to2_d0"]["cohort"] == "d0_first"
        assert metas["break_1to2_d1"]["cohort"] == "d1_first"
        assert metas["break_1to2_d0"]["short_label"] == "D0"
        assert metas["break_1to2_d1"]["short_label"] == "D1"
        assert metas["break_1to2_d0"]["name"] == "断板日首板"
        assert metas["break_1to2_d1"]["name"] == "断板次日首板"

    def test_metadata_is_complete(self):
        for meta in strategy.list_strategies():
            for key in (
                "id",
                "name",
                "short_label",
                "cohort",
                "description",
                "plain_summary",
                "board_gate",
                "stock_gate",
                "risk_note",
                "icon",
            ):
                assert meta.get(key), f"{meta['id']} missing {key}"


class TestNoSignal:
    def test_no_break_day_degrades(self):
        pools = {"20261201": [_row("600001", height=3)], "20261202": [_row("600001", height=4)]}
        result = _run("break_1to2_d0", trade_date="20261202", pools=pools)
        assert result["ok"] is False
        assert result["picks"] == []
        assert strategy.DEGRADED_NO_BREAK_SIGNAL in result["degraded"]
        assert result["error"] == strategy.NO_SIGNAL_ERROR

    def test_unknown_strategy(self):
        result = strategy.run_strategy("break_1to2_60yi", trade_date="20261203", pool_loader=_loader(BASE_POOLS))
        assert result["ok"] is False
        assert "unknown strategy" in result["error"]

    def test_blank_trade_date_has_no_context(self):
        result = _run("break_1to2_d0", trade_date="")
        assert result["ok"] is False
        assert strategy.DEGRADED_NO_BREAK_SIGNAL in result["degraded"]


class TestD0Run:
    def test_picks_are_all_first_boards(self):
        result = _run("break_1to2_d0")
        assert result["ok"] is True
        assert result["cohort"] == "d0_first"
        assert result["as_of"] == "20261203"
        assert result["auction_day"] == "20261204"
        picks = result["picks"]
        assert picks, "a break day with strong first boards must produce picks"
        assert all(pick["consecutive_boards"] == 1 for pick in picks)
        assert [pick["rank"] for pick in picks] == list(range(1, len(picks) + 1))
        assert [pick["sort_score"] for pick in picks] == sorted(
            (pick["sort_score"] for pick in picks), reverse=True
        )

    def test_filter_counts_are_reported(self):
        result = _run("break_1to2_d0")
        stats = result["stats"]
        assert stats["filtered_non_first"] == 1  # 600104
        assert stats["filtered_universe"] == 2  # ST 600105 + 300106
        assert stats["filtered_yizi"] == 1  # 600107
        assert stats["filtered_over_cap_pool"] == 1  # 600108
        assert stats["filtered_cap_unknown"] == 0
        assert stats["total"] == 3

    def test_candidates_without_cap_are_reported_separately(self):
        pools = dict(BASE_POOLS)
        pools["20261203"] = [*FIRST_BOARDS_1203, _row("600109", amount=0, hs=0)]
        result = _run("break_1to2_d0", pools=pools)
        assert result["stats"]["filtered_cap_unknown"] == 1
        assert result["stats"]["filtered_over_cap_pool"] == 1
        assert result["cap_yi"] == 60.0

    def test_cap_is_fixed_at_sixty_yi(self):
        result = _run("break_1to2_d0")
        assert result["cap_yi"] == 60.0
        assert result["cap_max_yuan"] == 6e9
        assert result["cap_meta"]["tier_label"] == "fixed"
        assert result["cap_meta"]["source"] == "fixed"
        assert result["cap_meta"]["turnover_trillion"] is None

    def test_break_context_fields_surface(self):
        result = _run("break_1to2_d0")
        assert result["space_dragon_label"] == "空间龙(600001) 7板断"
        assert result["dragon_theme"] == "机器人"

    def test_limit_trims_picks(self):
        result = _run("break_1to2_d0", limit=1)
        assert len(result["picks"]) == 1
        assert result["picks"][0]["rank"] == 1

    def test_pick_contract(self):
        pick = _run("break_1to2_d0")["picks"][0]
        for key in (
            "rank",
            "code",
            "name",
            "cohort",
            "score",
            "sort_score",
            "consecutive_boards",
            "price",
            "change_pct",
            "turnover_rate",
            "seal_amount_yi",
            "first_limit_time",
            "break_count",
            "limit_up_type",
            "industry",
            "float_cap_yi",
            "first_board_strength",
            "first_board_strength_label",
            "strength_breakdown",
            "board_speed_pattern",
            "shape",
            "concept_heat",
            "theme_rank",
            "concept_rank",
            "theme",
            "matched_concept",
            "matched",
            "tier_hits",
            "explain",
        ):
            assert key in pick, key
        assert pick["explain"].endswith("。")


class TestD1Run:
    def test_d1_scans_the_next_session(self):
        pools = dict(BASE_POOLS)
        pools["20261204"] = FIRST_BOARDS_1204
        result = _run("break_1to2_d1", trade_date="20261204", pools=pools)
        assert result["ok"] is True
        assert result["cohort"] == "d1_first"
        assert result["as_of"] == "20261204"
        assert result["auction_day"] == "20261207"
        assert {pick["code"] for pick in result["picks"]} <= {"600201", "600202"}

    def test_d0_on_the_day_after_auctions_today(self):
        pools = dict(BASE_POOLS)
        pools["20261204"] = FIRST_BOARDS_1204
        result = _run("break_1to2_d0", trade_date="20261204", pools=pools)
        assert result["as_of"] == "20261203"
        assert result["auction_day"] == "20261204"


class TestPromotionGate:
    def test_promoted_candidate_has_true(self):
        pools = dict(BASE_POOLS)
        pools["20261204"] = [_row("600101", height=2), _row("600102", height=1)]
        result = _run("break_1to2_d0", pools=pools)
        assert [pick["code"] for pick in result["picks"]] == ["600101"]
        blocked = {item["code"] for item in result["rejected"]["hard_gate"]}
        assert "600102" in blocked
        assert result["stats"]["hard_gate_blocked"] >= 1

    def test_unknown_auction_keeps_candidates_and_flags(self, monkeypatch):
        # Auction day is still ahead of the settled session: its pool cannot exist
        # yet, so the candidate stays and the code says "unknown", not "missing".
        monkeypatch.setattr(strategy, "_settled_day", lambda: "20261202")
        result = _run("break_1to2_d0")
        assert strategy.DEGRADED_PROMOTION_UNKNOWN in result["degraded"]
        assert strategy.DEGRADED_PROMOTION_UNAVAILABLE not in result["degraded"]
        assert result["stats"]["hard_gate_blocked"] == 0
        assert all(pick["code"] != "" for pick in result["picks"])

    def test_settled_auction_without_pool_reports_unavailable(self, monkeypatch):
        """A settled auction day must have a pool; missing data is a data gap."""
        monkeypatch.setattr(strategy, "_settled_day", lambda: "20261208")
        result = _run("break_1to2_d0")
        assert strategy.DEGRADED_PROMOTION_UNAVAILABLE in result["degraded"]
        assert strategy.DEGRADED_PROMOTION_UNKNOWN not in result["degraded"]
        assert result["stats"]["hard_gate_blocked"] == 0
        assert result["picks"], "a missing promotion pool must not drop candidates"

    def test_not_promoted_goes_to_hard_gate(self):
        pools = dict(BASE_POOLS)
        pools["20261204"] = [_row("600102", height=1)]
        result = _run("break_1to2_d0", pools=pools)
        assert result["picks"] == []
        assert {item["code"] for item in result["rejected"]["hard_gate"]} == {"600101", "600102", "600103"}


class TestPopularityIsOptional:
    def test_not_called_when_disabled(self):
        calls: List[str] = []

        def loader(code: str) -> Dict[str, int]:
            calls.append(code)
            return {}

        result = _run("break_1to2_d0", use_popularity=False, popularity_loader=loader)
        assert result["ok"] is True
        assert calls == []
        assert all("em_popularity_rank" not in pick for pick in result["picks"])

    def test_called_when_enabled(self):
        calls: List[str] = []

        def loader(code: str) -> Dict[str, int]:
            calls.append(code)
            return {"20261203": 5, "20261202": 200}

        result = _run("break_1to2_d0", use_popularity=True, popularity_loader=loader)
        assert calls, "popularity must be fetched for every candidate when enabled"
        assert result["picks"]
        assert all("em_popularity_rank" in pick for pick in result["picks"])
        assert any(pick["em_popularity_bucket"] == "人气Top10" for pick in result["picks"])


class TestScoreCandidate:
    def _features(self, **overrides: Any) -> Dict[str, Any]:
        base = {
            "shape": "题材共振",
            "concept_heat": "概念冷(<2涨停)",
            "theme_rank_is_first": False,
            "concept_rank_is_first": False,
            "cap_bucket": "市值25-50亿",
            "fbt_bucket": "早盘封板(≤10:30)",
            "zbc_bucket": "零开板",
            "dragon_theme_link": "题材无关",
            "concept_chg_bucket": "板块涨跌未知",
            "float_cap_yi": 40.0,
            "promoted_1to2": None,
        }
        base.update(overrides)
        return base

    def test_fixed_bonus_is_thirteen_points(self):
        """题材第一 +5 and 独苗 +8, independent of the fitted weights."""
        rules = {"d0_first": {"feature_weights": [], "min_score": 55}}
        plain = score_candidate(self._features(), rules=rules, cohort="d0_first")
        boosted = score_candidate(
            self._features(theme_rank_is_first=True, shape="独苗"), rules=rules, cohort="d0_first"
        )
        assert boosted["sort_score"] - plain["sort_score"] == 13.0

    def test_display_score_is_capped(self):
        result = _run("break_1to2_d0")
        rules = strategy.load_rules()
        strong = self._features(
            shape="独苗",
            concept_heat="概念热(≥2涨停)",
            theme_rank_is_first=True,
            concept_rank_is_first=True,
            promoted_1to2=True,
        )
        strong["surge_pattern"] = "午后直线拉升"
        scored = score_candidate(strong, rules=rules, cohort="d0_first")
        assert scored["sort_score"] > 100
        assert scored["score"] == 100
        assert result["picks"], "the run above must still be valid"

    def test_cap_gate_rejects(self):
        rules = strategy.load_rules()
        scored = score_candidate(self._features(float_cap_yi=900.0), rules=rules, cohort="d0_first")
        assert scored["cap_excluded"] is True
        assert scored["passed"] is False

    def test_promotion_false_is_hard_gate(self):
        rules = strategy.load_rules()
        scored = score_candidate(self._features(promoted_1to2=False), rules=rules, cohort="d0_first")
        assert scored["hard_gate_failed"] is True
        assert scored["passed"] is False

    def test_promotion_unknown_passes_gate(self):
        rules = strategy.load_rules()
        scored = score_candidate(self._features(promoted_1to2=None), rules=rules, cohort="d0_first")
        assert scored["hard_gate_failed"] is False
        assert scored["promotion_unknown"] is True
