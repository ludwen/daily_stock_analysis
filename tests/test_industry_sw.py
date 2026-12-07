# -*- coding: utf-8 -*-
"""Unit tests for Shenwan industry integration.

Covers the taxonomy loader, the industry whitelist filter, and the dynamic
theme board (BK1717) priority rules. No network access: the dynamic theme
fetch is never exercised here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from src.data_service.contracts import DataKey, DataType
from src.data_service.router import get_router
from src.services.industry import dynamic_themes as dt
from src.services.industry import sw_taxonomy as sw
from src.services.screening.filter import apply_hard_filters
from src.services.screening.models import HardFilterConfig

REPO_ROOT = Path(__file__).resolve().parents[1]
REPO_INDUSTRY_DIR = REPO_ROOT / "data" / "industry"


@pytest.fixture(autouse=True)
def _reset_caches():
    sw.reset_taxonomy_cache()
    dt.reset_dynamic_theme_cache()
    yield
    sw.reset_taxonomy_cache()
    dt.reset_dynamic_theme_cache()


@pytest.fixture()
def sample_taxonomy(tmp_path, monkeypatch):
    """Build a tiny taxonomy so tests do not depend on the 700KB snapshot."""
    tree = {
        "version": "test",
        "levels": {"一级": 2, "二级": 2, "三级": 3},
        "tree": [
            {
                "code": "100000",
                "index": "801000",
                "name": "银行",
                "children": [
                    {
                        "code": "100100",
                        "index": "801010",
                        "name": "股份制银行",
                        "children": [
                            {"code": "100101", "index": "850101", "name": "股份制银行Ⅲ", "constituents": 2},
                        ],
                    },
                    {
                        "code": "100200",
                        "index": "801020",
                        "name": "国有银行",
                        "children": [
                            {"code": "100201", "index": "850201", "name": "国有大型银行Ⅲ", "constituents": 1},
                        ],
                    },
                ],
            },
            {
                "code": "300000",
                "index": "802000",
                "name": "医药生物",
                "children": [
                    {
                        "code": "300100",
                        "index": "802010",
                        "name": "化学制药",
                        "children": [
                            {"code": "300101", "index": "850301", "name": "化学制剂", "constituents": 1},
                        ],
                    },
                ],
            },
        ],
    }
    constituents = {
        "meta": {},
        "行业": {
            "100101": {"三级": "股份制银行Ⅲ", "成分股": [
                {"代码": "000001", "简称": "平安银行", "市场": "深"},
                {"代码": "600036", "简称": "招商银行", "市场": "沪"},
            ]},
            "100201": {"三级": "国有大型银行Ⅲ", "成分股": [
                {"代码": "601398", "简称": "工商银行", "市场": "沪"},
            ]},
            "300101": {"三级": "化学制剂", "成分股": [
                {"代码": "600276", "简称": "恒瑞医药", "市场": "沪"},
            ]},
        },
    }
    registry = {
        "meta": {},
        "summary": {
            "100101": {"l1": "银行", "l2": "股份制银行", "l3": "股份制银行Ⅲ", "bk": "BK1610"},
            "100201": {"l1": "银行", "l2": "国有银行", "l3": "国有大型银行Ⅲ", "bk": "BK1611"},
            "300101": {"l1": "医药生物", "l2": "化学制药", "l3": "化学制剂", "bk": "BK1594"},
        },
    }
    for name, payload in (
        (sw.TREE_FILENAME, tree),
        (sw.CONSTITUENTS_FILENAME, constituents),
        (sw.REGISTRY_FILENAME, registry),
    ):
        (tmp_path / name).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    monkeypatch.setenv("SW_INDUSTRY_DIR", str(tmp_path))
    monkeypatch.setenv("SW_INDUSTRY_ENABLED", "true")
    sw.reset_taxonomy_cache()
    return tmp_path


# --------------------------------------------------------------------------
# taxonomy
# --------------------------------------------------------------------------


class TestSwTaxonomy:
    def test_loads_three_levels(self, sample_taxonomy):
        taxonomy = sw.get_taxonomy()
        assert taxonomy.is_loaded
        assert len(taxonomy.l1_names) == 2
        assert len(taxonomy.l2_names) == 3
        assert len(taxonomy.industries) == 3

    def test_stock_to_industry(self, sample_taxonomy):
        taxonomy = sw.get_taxonomy()
        industry = taxonomy.industry_of("000001")
        assert industry is not None
        assert industry.l1 == "银行"
        assert industry.l2 == "股份制银行"
        assert industry.l3 == "股份制银行Ⅲ"

    def test_flags_shape(self, sample_taxonomy):
        flags = sw.get_taxonomy().flags_of("600276")
        assert flags == {
            "sw_l1": "医药生物",
            "sw_l2": "化学制药",
            "sw_l3": "化学制剂",
            "sw_l3_code": "300101",
        }

    def test_unknown_stock_returns_empty(self, sample_taxonomy):
        assert sw.get_taxonomy().flags_of("999999") == {}

    def test_normalizes_exchange_prefix(self, sample_taxonomy):
        taxonomy = sw.get_taxonomy()
        assert taxonomy.industry_of("sh600276") is not None
        assert taxonomy.industry_of("600276.SH") is not None

    def test_constituents_by_code_and_name(self, sample_taxonomy):
        taxonomy = sw.get_taxonomy()
        by_code = taxonomy.constituents_of("100101")
        by_name = taxonomy.constituents_of("股份制银行Ⅲ")
        assert len(by_code) == 2
        assert [item["code"] for item in by_code] == [item["code"] for item in by_name]

    def test_level2_constituents_merge_children(self, sample_taxonomy):
        """A level-2 industry returns the union of its level-3 children."""
        resolved = sw.get_taxonomy().resolve_constituents("银行/股份制银行")
        assert resolved is not None
        level, name, _code, stocks = resolved
        assert level == "l2"
        assert name == "股份制银行"
        assert len(stocks) == 2

    def test_level1_constituents_merge_all_descendants(self, sample_taxonomy):
        resolved = sw.get_taxonomy().resolve_constituents("银行")
        assert resolved is not None
        level, _name, _code, stocks = resolved
        assert level == "l1"
        # 2 股份制银行 + 1 国有银行, no duplicates.
        assert len(stocks) == 3
        codes = [item["code"] for item in stocks]
        assert len(codes) == len(set(codes))

    def test_level2_bare_name_resolves(self, sample_taxonomy):
        resolved = sw.get_taxonomy().resolve_constituents("股份制银行")
        assert resolved is not None
        assert resolved[0] == "l2"

    def test_constituents_of_accepts_parent_levels(self, sample_taxonomy):
        taxonomy = sw.get_taxonomy()
        assert len(taxonomy.constituents_of("银行")) == 3
        assert len(taxonomy.constituents_of("银行/股份制银行")) == 2
        assert len(taxonomy.constituents_of("股份制银行Ⅲ")) == 2

    def test_unknown_token_returns_none(self, sample_taxonomy):
        assert sw.get_taxonomy().resolve_constituents("不存在的行业") is None

    def test_resolve_by_bk(self, sample_taxonomy):
        industry = sw.get_taxonomy().industry_by_bk("BK1594")
        assert industry is not None
        assert industry.l3 == "化学制剂"

    def test_expand_whitelist_level2(self, sample_taxonomy):
        """A level-2 name must expand to all of its level-3 children."""
        expanded = sw.get_taxonomy().expand_whitelist(["股份制银行"])
        assert expanded == ["股份制银行Ⅲ"]

    def test_expand_whitelist_level1(self, sample_taxonomy):
        expanded = sw.get_taxonomy().expand_whitelist(["银行"])
        assert set(expanded) == {"股份制银行Ⅲ", "国有大型银行Ⅲ"}

    def test_expand_whitelist_keeps_unknown(self, sample_taxonomy):
        assert sw.get_taxonomy().expand_whitelist(["不存在的行业"]) == ["不存在的行业"]

    def test_resolve_industry_accepts_multiple_forms(self, sample_taxonomy):
        taxonomy = sw.get_taxonomy()
        for token in ("100101", "股份制银行Ⅲ", "BK1610"):
            assert taxonomy.resolve_industry(token) is not None, token


class TestRealSnapshot:
    """Sanity checks against the real snapshot when it is present."""

    @pytest.fixture(autouse=True)
    def _point_at_repo(self, monkeypatch):
        if not (REPO_INDUSTRY_DIR / sw.TREE_FILENAME).exists():
            pytest.skip("real industry snapshot not present")
        monkeypatch.setenv("SW_INDUSTRY_DIR", str(REPO_INDUSTRY_DIR))
        sw.reset_taxonomy_cache()

    def test_real_snapshot_counts(self):
        taxonomy = sw.get_taxonomy()
        assert len(taxonomy.industries) == 346
        assert len(taxonomy.l1_names) == 31
        assert len(taxonomy.stock_to_l3) > 5000

    def test_real_known_stock(self):
        industry = sw.get_taxonomy().industry_of("600519")
        assert industry is not None
        assert industry.l1 == "食品饮料"
        assert industry.l3 == "白酒Ⅲ"

    def test_real_bucket_counts_match_tree(self):
        """The aggregate buckets must equal the tree's own L1/L2 counts."""
        taxonomy = sw.get_taxonomy()
        assert len(taxonomy.l1_constituents) == len(taxonomy.l1_names) == 31
        assert len(taxonomy.l2_constituents) == len(taxonomy.l2_names) == 134

    def test_real_level1_union_not_less_than_children(self):
        taxonomy = sw.get_taxonomy()
        resolved = taxonomy.resolve_constituents("农林牧渔")
        assert resolved is not None
        level, _name, _code, stocks = resolved
        assert level == "l1"
        assert len(stocks) >= 100
        # Union must be de-duplicated.
        codes = [item["code"] for item in stocks]
        assert len(codes) == len(set(codes))


# --------------------------------------------------------------------------
# industry whitelist filter
# --------------------------------------------------------------------------


@pytest.fixture()
def snapshot_df():
    return pd.DataFrame(
        {
            "code": ["600519", "000001", "300750", "601398", "600276"],
            "name": ["贵州茅台", "平安银行", "宁德时代", "工商银行", "恒瑞医药"],
            "sw_l1": ["食品饮料", "银行", "电力设备", "银行", "医药生物"],
            "sw_l2": ["白酒Ⅱ", "股份制银行", "电池", "国有银行", "化学制药"],
            "sw_l3": ["白酒Ⅲ", "股份制银行Ⅲ", "锂电池", "国有大型银行Ⅲ", "化学制剂"],
        }
    )


class TestIndustryFilter:
    def test_no_whitelist_passes_everything(self, snapshot_df):
        out = apply_hard_filters(snapshot_df, HardFilterConfig())
        assert len(out) == 5

    def test_exact_level3_name(self, snapshot_df):
        out = apply_hard_filters(snapshot_df, HardFilterConfig(industry_whitelist=["化学制剂"]))
        assert out["code"].tolist() == ["600276"]

    def test_level2_name_expands(self, sample_taxonomy, snapshot_df):
        out = apply_hard_filters(snapshot_df, HardFilterConfig(industry_whitelist=["股份制银行"]))
        assert out["code"].tolist() == ["000001"]

    def test_level1_name_expands(self, sample_taxonomy, snapshot_df):
        out = apply_hard_filters(snapshot_df, HardFilterConfig(industry_whitelist=["银行"]))
        assert set(out["code"].tolist()) == {"000001", "601398"}

    def test_unknown_industry_returns_empty(self, snapshot_df):
        out = apply_hard_filters(snapshot_df, HardFilterConfig(industry_whitelist=["不存在的行业"]))
        assert out.empty

    def test_missing_column_returns_empty_not_raise(self, snapshot_df):
        """Enrichment columns are optional; a missing one must not crash."""
        without_sw = snapshot_df.drop(columns=["sw_l3"])
        out = apply_hard_filters(without_sw, HardFilterConfig(industry_whitelist=["化学制剂"]))
        assert out.empty

    def test_custom_field(self, snapshot_df):
        out = apply_hard_filters(
            snapshot_df,
            HardFilterConfig(industry_whitelist=["医药生物"], industry_field="sw_l1"),
        )
        assert out["code"].tolist() == ["600276"]

    def test_combines_with_other_filters(self, snapshot_df):
        df = snapshot_df.copy()
        df["amount"] = [1e9, 5e8, 2e9, 3e8, 8e8]
        # 000001 has amount 5e8, so it must be excluded by amount_min=1e8? No:
        # 5e8 >= 1e8, so use a threshold that keeps only one bank stock.
        out = apply_hard_filters(
            df,
            HardFilterConfig(industry_whitelist=["银行"], amount_min=4e8),
        )
        assert out["code"].tolist() == ["000001"]

    def test_combined_filters_can_exclude_all(self, snapshot_df):
        """When amount and industry disagree, the intersection is empty."""
        df = snapshot_df.copy()
        df["amount"] = [1e9, 5e8, 2e9, 3e8, 8e8]
        out = apply_hard_filters(
            df,
            HardFilterConfig(industry_whitelist=["银行"], amount_min=1e9),
        )
        assert out.empty


# --------------------------------------------------------------------------
# dynamic theme board
# --------------------------------------------------------------------------


class TestDynamicThemes:
    def test_save_and_load(self, sample_taxonomy):
        themes = dt.DynamicThemes(
            stocks=[
                {"code": "605058", "name": "澳弘电子", "market": "沪"},
                {"code": "603980", "name": "吉华集团", "market": "沪"},
            ],
            fetched_at="2026-12-06T00:00:00+00:00",
        )
        dt.save_dynamic_themes(themes)
        dt.reset_dynamic_theme_cache()
        loaded = dt.get_dynamic_themes()
        assert loaded.is_loaded
        assert len(loaded.stocks) == 2
        assert loaded.bk_code == dt.DYNAMIC_THEME_BK

    def test_flags_shape(self, sample_taxonomy):
        dt.save_dynamic_themes(dt.DynamicThemes(stocks=[{"code": "605058", "name": "澳弘电子", "market": "沪"}]))
        dt.reset_dynamic_theme_cache()
        flags = dt.get_dynamic_themes().flags_of("605058")
        assert flags["sw_l1"] == dt.DYNAMIC_THEME_NAME
        assert flags["sw_l3_code"] == dt.DYNAMIC_THEME_BK

    def test_non_member_returns_empty(self, sample_taxonomy):
        dt.save_dynamic_themes(dt.DynamicThemes(stocks=[{"code": "605058", "name": "x", "market": "沪"}]))
        dt.reset_dynamic_theme_cache()
        assert dt.get_dynamic_themes().flags_of("600519") == {}

    def test_missing_file_is_empty_not_error(self, sample_taxonomy):
        themes = dt.load_dynamic_themes()
        assert themes.is_loaded is False

    def test_corrupt_file_is_tolerated(self, sample_taxonomy):
        path = dt.resolve_store_path()
        path.write_text("{ not json", encoding="utf-8")
        assert dt.load_dynamic_themes().is_loaded is False

    def test_stored_separately_from_taxonomy(self, sample_taxonomy):
        """The theme store must not touch the Shenwan files."""
        before = sorted(p.name for p in sample_taxonomy.iterdir())
        dt.save_dynamic_themes(dt.DynamicThemes(stocks=[{"code": "605058", "name": "x", "market": "沪"}]))
        after = sorted(p.name for p in sample_taxonomy.iterdir())
        assert set(after) - set(before) == {dt.DYNAMIC_THEME_FILE}


class TestThemePriority:
    """A real industry must always win over the 题材股 fallback grouping."""

    def test_shenwan_wins_over_theme(self, sample_taxonomy, monkeypatch):
        from src.services.screening.industry import enrich_industry_concepts

        # 600276 has a Shenwan industry; also put it on the theme board.
        dt.save_dynamic_themes(
            dt.DynamicThemes(stocks=[{"code": "600276", "name": "恒瑞医药", "market": "沪"}])
        )
        dt.reset_dynamic_theme_cache()

        df = pd.DataFrame({"code": ["600276"], "name": ["恒瑞医药"]})
        out, _notes = enrich_industry_concepts(df)
        assert out.loc[0, "sw_l1"] == "医药生物"
        assert out.loc[0, "sw_l3"] == "化学制剂"

    def test_theme_fills_unclassified_row(self, sample_taxonomy):
        from src.services.screening.industry import enrich_industry_concepts

        dt.save_dynamic_themes(
            dt.DynamicThemes(stocks=[{"code": "999999", "name": "测试题材股", "market": "深"}])
        )
        dt.reset_dynamic_theme_cache()

        df = pd.DataFrame({"code": ["999999"], "name": ["测试题材股"]})
        out, _notes = enrich_industry_concepts(df)
        assert out.loc[0, "sw_l1"] == dt.DYNAMIC_THEME_NAME
        assert out.loc[0, "sw_l3_code"] == dt.DYNAMIC_THEME_BK

    def test_enrichment_fills_sw_columns(self, sample_taxonomy):
        from src.services.screening.industry import enrich_industry_concepts

        df = pd.DataFrame({"code": ["000001", "600276"], "name": ["平安银行", "恒瑞医药"]})
        out, notes = enrich_industry_concepts(df)
        assert (out["sw_l3"] != "").all()
        assert any("shenwan industry applied" in note for note in notes)


# --------------------------------------------------------------------------
# data service wiring
# --------------------------------------------------------------------------


class TestDataServiceWiring:
    def test_dual_quote_types_exist(self):
        assert DataType.SECTOR_QUOTE_EM.value == "sector_quote_em"
        assert DataType.SECTOR_QUOTE_PUSH.value == "sector_quote_push"
        assert DataType.INDUSTRY_CONSTITUENTS.value == "industry_constituents"

    def test_dual_quote_routes_are_distinct(self):
        router = get_router()
        em = router.route_for(DataType.SECTOR_QUOTE_EM)
        push = router.route_for(DataType.SECTOR_QUOTE_PUSH)
        assert em.channels == ("eastmoney",)
        assert push.channels == ("sina",)
        # Whole-market feeds must never be sharded across channels.
        assert router.is_whole_market(DataType.SECTOR_QUOTE_EM) is True
        assert router.is_whole_market(DataType.SECTOR_QUOTE_PUSH) is True

    def test_industry_constituents_not_whole_market(self):
        assert get_router().is_whole_market(DataType.INDUSTRY_CONSTITUENTS) is False

    def test_ttl_registered(self):
        from src.data_service.service import resolve_ttl

        # Board quotes are a current-session snapshot: five minutes keeps tab
        # switching cheap without showing a stale list for long. The trade-date
        # history lives in BOARD_DAILY_K, not here.
        assert resolve_ttl(DataType.SECTOR_QUOTE_EM) == 300.0
        assert resolve_ttl(DataType.SECTOR_QUOTE_PUSH) == 300.0
        assert resolve_ttl(DataType.INDUSTRY_CONSTITUENTS) == 86400.0

    def test_adapters_registered(self):
        from src.data_service import default_fetchers

        for data_type in (
            DataType.SECTOR_QUOTE_EM,
            DataType.SECTOR_QUOTE_PUSH,
            DataType.INDUSTRY_CONSTITUENTS,
        ):
            assert data_type in default_fetchers._ADAPTERS

    def test_industry_constituents_fetch(self, sample_taxonomy):
        from src.data_service import default_fetchers

        key = DataKey.build(DataType.INDUSTRY_CONSTITUENTS, "化学制剂")
        result = default_fetchers._fetch_industry_constituents(key, ["multi"])
        assert result is not None
        payload, source = result
        assert source == "shenwan_local"
        assert payload["count"] == 1
        assert payload["sw_l1"] == "医药生物"
