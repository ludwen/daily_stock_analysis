# -*- coding: utf-8 -*-
"""Portrait-friendly market review: turnover baseline, signal block, 5-section skeleton, split tables."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from src.market_analyzer import MarketAnalyzer, MarketIndex, MarketOverview


def _cn_overview(**overrides) -> MarketOverview:
    base = dict(
        date="2026-12-08",
        indices=[
            MarketIndex(
                code="sh000001",
                name="上证指数",
                current=3639.59,
                change=38.8,
                change_pct=1.08,
                open=3600.10,
                high=3644.41,
                low=3583.17,
                prev_close=3600.79,
                amount=7431 * 1e8,
                amplitude=1.70,
            )
        ],
        up_count=5234,
        down_count=312,
        flat_count=32,
        limit_up_count=108,
        limit_down_count=6,
        total_amount=15681.0,
        prev_total_amount=14000.0,
        prev_trade_date="2026-12-05",
        turnover_change_pct=12.0,
        turnover_source="history",
        top_sectors=[{"name": "渔业", "change_pct": 6.6}],
        bottom_sectors=[{"name": "房屋建筑业", "change_pct": -1.85}],
    )
    base.update(overrides)
    return MarketOverview(**base)


def _bare_analyzer(region: str = "cn") -> MarketAnalyzer:
    analyzer = MarketAnalyzer.__new__(MarketAnalyzer)
    analyzer.region = region
    analyzer.data_manager = MagicMock()
    analyzer.config = SimpleNamespace(
        report_language="zh",
        market_review_color_scheme="green_up",
    )
    from src.core.market_profile import CN_PROFILE
    from src.core.market_strategy import get_market_strategy_blueprint

    analyzer.profile = CN_PROFILE
    analyzer.strategy = get_market_strategy_blueprint(region)
    return analyzer


class FakeAnalyzer:
    """Real class so ``getattr_static`` sees the public analyzer contract (unlike MagicMock)."""

    def __init__(self, text: str = "# 标题\n\n正文"):
        from src.llm.generation_backend import GenerationResult

        self._result = GenerationResult(text=text, provider="mock", model="mock-model", backend="mock", usage={})
        self.calls: list = []

    def is_available(self) -> bool:
        return True

    def get_generation_backend_config_error(self):
        return None

    def get_generation_backend_identity(self):
        return "mock", "mock-model"

    def generate_text_with_metadata(self, prompt, *, max_tokens, temperature):
        self.calls.append({"prompt": prompt, "max_tokens": max_tokens, "temperature": temperature})
        return self._result


class TestTurnoverBaseline:
    def test_attach_index_history_context_fills_range_and_proxies_prev_turnover(self):
        analyzer = _bare_analyzer()
        bars = pd.DataFrame(
            {
                "date": ["2026-12-04", "2026-12-05", "2026-12-08"],
                "open": [3560.0, 3590.0, 3600.1],
                "high": [3575.0, 3620.0, 3644.41],
                "low": [3540.0, 3580.12, 3583.17],
                "close": [3570.0, 3600.79, 3639.59],
                "amount": [6.0e11, 6.6e11, 7.431e11],
            }
        )
        analyzer.data_manager.get_daily_data.return_value = (bars, "mock")
        overview = _cn_overview(
            prev_total_amount=0.0,
            prev_trade_date="",
            turnover_change_pct=None,
            turnover_source="",
        )
        overview.indices[0].prev_close = 0.0

        index_bars = analyzer._attach_index_history_context(overview)

        idx = overview.indices[0]
        assert idx.high_20d == 3644.41
        assert idx.low_20d == 3540.0
        assert idx.prev_close == 3600.79
        assert set(index_bars) == {"sh000001"}
        assert idx.to_dict()["high_20d"] == 3644.41
        assert idx.to_dict()["prev_close"] == 3600.79

        with patch.object(analyzer, "_load_prev_total_amount_from_history", return_value=(0.0, "", "")):
            analyzer._attach_turnover_context(overview, index_bars)

        # proxy: 15681 * (6.6e11 / 7.431e11) -> previous total, change computed against it
        assert overview.turnover_source == "index_proxy"
        assert overview.prev_trade_date == "2026-12-05"
        expected_prev = 15681.0 * 6.6e11 / 7.431e11
        assert overview.prev_total_amount == pytest.approx(expected_prev)
        assert overview.turnover_change_pct == pytest.approx(round((15681.0 - expected_prev) / expected_prev * 100, 1))

    def test_attach_turnover_context_prefers_history_record(self):
        analyzer = _bare_analyzer()
        overview = _cn_overview(prev_total_amount=0.0, prev_trade_date="", turnover_change_pct=None, turnover_source="")
        with patch.object(analyzer, "_load_prev_total_amount_from_history", return_value=(14000.0, "2026-12-05", "history")):
            analyzer._attach_turnover_context(overview, {})

        assert overview.prev_total_amount == 14000.0
        assert overview.prev_trade_date == "2026-12-05"
        assert overview.turnover_source == "history"
        assert overview.turnover_change_pct == pytest.approx(12.0)

    def test_attach_turnover_context_keeps_absolute_wording_without_baseline(self):
        analyzer = _bare_analyzer()
        overview = _cn_overview(prev_total_amount=0.0, prev_trade_date="", turnover_change_pct=None, turnover_source="")
        with patch.object(analyzer, "_load_prev_total_amount_from_history", return_value=(0.0, "", "")):
            analyzer._attach_turnover_context(overview, {})

        assert overview.turnover_change_pct is None
        assert "放量" not in analyzer._describe_turnover(overview)
        assert analyzer._describe_turnover(overview) == "高活跃度"

    def test_non_cn_region_skips_index_history(self):
        analyzer = _bare_analyzer(region="hk")
        overview = _cn_overview()
        assert analyzer._attach_index_history_context(overview) == {}
        analyzer.data_manager.get_daily_data.assert_not_called()

    def test_describe_turnover_uses_relative_change_when_available(self):
        analyzer = _bare_analyzer()
        assert analyzer._describe_turnover(_cn_overview(turnover_change_pct=12.3)) == "放量"
        assert analyzer._describe_turnover(_cn_overview(turnover_change_pct=25.0)) == "显著放量"
        assert analyzer._describe_turnover(_cn_overview(turnover_change_pct=-8.1)) == "缩量"
        assert analyzer._describe_turnover(_cn_overview(turnover_change_pct=1.2)) == "量能持平"
        assert analyzer._describe_turnover(_cn_overview(turnover_change_pct=None)) == "高活跃度"

    def test_stats_block_carries_turnover_change_and_payload_fields(self):
        analyzer = _bare_analyzer()
        block = analyzer._build_stats_block(_cn_overview())
        assert "| 两市成交额 | 15681 亿（较 2026-12-05 +12.0%） | 放量 |" in block

        payload = analyzer.build_market_review_payload(_cn_overview(), [], "## 2026-12-08 大盘复盘\n\n### 一、盘面总览\n正文")
        assert payload["breadth"]["prev_total_amount"] == 14000.0
        assert payload["breadth"]["prev_trade_date"] == "2026-12-05"
        assert payload["breadth"]["turnover_change_pct"] == 12.0
        assert payload["breadth"]["turnover_source"] == "history"
        assert payload["indices"][0]["high_20d"] is None


class TestSignalConsistency:
    def test_cn_prompt_carries_market_signal_and_position_range(self):
        analyzer = MarketAnalyzer(region="cn")
        prompt = analyzer._build_review_prompt(_cn_overview(), [])

        assert "## 盘面信号" in prompt
        signal_block = prompt.split("## 盘面信号", 1)[1].split("\n## ", 1)[0]
        assert "83/100（可进攻）" in signal_block
        assert "情绪极值日" in signal_block  # extreme-session guidance replaces the generic green guidance
        assert "- 参考仓位区间: 6—8成为上限，情绪极值日不加仓追高" in signal_block
        assert "较 2026-12-05 +12.0%" in prompt
        assert "结论须与【盘面信号】一致" in prompt

    def test_tw_prompt_has_no_signal_block(self):
        with patch("src.market_analyzer.DataFetcherManager"):
            from src.config import Config

            analyzer = MarketAnalyzer(region="tw", config=Config(report_language="zh"))
        prompt = analyzer._build_review_prompt(MarketOverview(date="2026-12-08"), [])
        assert "## 盘面信号" not in prompt

    def test_position_range_caps_on_extreme_sentiment(self):
        analyzer = _bare_analyzer()
        assert analyzer._build_position_range(_cn_overview()) == "6—8成为上限，情绪极值日不加仓追高"
        calm = _cn_overview(up_count=3000, down_count=2000, limit_up_count=60, limit_down_count=10)
        assert analyzer._build_position_range(calm) == "5—7成"
        weak = _cn_overview(up_count=500, down_count=4500, limit_up_count=2, limit_down_count=80, indices=[])
        assert analyzer._build_position_range(weak) == "0—3成"

    def test_en_prompt_uses_market_signal_wording(self):
        with patch("src.market_analyzer.get_config", return_value=SimpleNamespace(report_language="en")):
            analyzer = MarketAnalyzer(region="cn")
        prompt = analyzer._build_review_prompt(_cn_overview(), [])
        assert "## Market Signal" in prompt
        assert "Reference position range: 60-80% at most; do not add exposure into sentiment extremes" in prompt
        assert "(+12.0% vs 2026-12-05, volume expanding)" in prompt


class TestFiveSectionSkeleton:
    def test_cn_skeleton_without_news_drops_catalyst_section(self):
        analyzer = MarketAnalyzer(region="cn")
        prompt = analyzer._build_review_prompt(_cn_overview(), [])

        assert "### 一、盘面总览" in prompt
        assert "### 二、指数结构" in prompt
        assert "### 三、板块主线" in prompt
        assert "### 四、明日交易计划" in prompt
        assert "不要输出“消息催化”段" in prompt
        assert "### 四、资金与情绪" not in prompt
        assert "### 五、消息催化" not in prompt
        assert "### 七、风险提示" not in prompt
        assert "支撑/压力只引用已提供的前收盘与20日区间" in prompt

    def test_cn_skeleton_with_news_numbers_catalysts_before_plan(self):
        analyzer = MarketAnalyzer(region="cn")
        prompt = analyzer._build_review_prompt(
            _cn_overview(),
            [{"title": "半导体设备获政策支持", "snippet": "", "source": "x", "published_date": "", "url": ""}],
        )
        assert "### 三、板块主线" in prompt
        assert "### 四、消息催化" in prompt
        assert "### 五、明日交易计划" in prompt
        assert "### 六、" not in prompt

    def test_zh_fallback_template_numbers_sections_sequentially(self):
        analyzer = MarketAnalyzer(region="cn")
        report = analyzer._generate_template_review(
            _cn_overview(),
            [{"title": "半导体设备获政策支持", "snippet": "", "source": "x", "published_date": "", "url": ""}],
        )
        assert "### 一、盘面总览" in report
        assert "### 二、指数结构" in report
        assert "### 三、板块主线" in report
        assert "### 四、消息催化" in report
        assert "#### 近三日市场线索" in report
        assert "### 五、明日交易计划" in report
        assert "（盘面信号 83/100）" in report
        assert "- 主要风险：" in report
        assert "### 七、" not in report
        assert "### 四、资金与情绪" not in report

    def test_zh_fallback_template_without_news_skips_catalysts(self):
        analyzer = MarketAnalyzer(region="cn")
        report = analyzer._generate_template_review(_cn_overview(), [])
        assert "消息催化" not in report
        assert "### 四、明日交易计划" in report

    def test_indices_block_splits_into_two_narrow_tables(self):
        analyzer = _bare_analyzer()
        block = analyzer._build_indices_block(_cn_overview())
        first, second = block.split("\n\n")
        assert first.splitlines()[0] == "| 指数 | 最新 | 涨跌幅 | 振幅 | 成交额(亿) |"
        assert "| 上证指数 | 3639.59 | 🟢 +1.08% | 1.70% | 7431 |" in first
        assert second.splitlines()[0] == "| 指数 | 开盘 | 最高 | 最低 |"
        assert "| 上证指数 | 3600.10 | 3644.41 | 3583.17 |" in second

    def test_indices_block_adds_range_column_when_history_available(self):
        analyzer = _bare_analyzer()
        overview = _cn_overview()
        overview.indices[0].high_20d = 3650.4
        overview.indices[0].low_20d = 3580.12
        block = analyzer._build_indices_block(overview)
        assert "| 指数 | 开盘 | 最高 | 最低 | 20日高/低 |" in block
        assert "| 上证指数 | 3600.10 | 3644.41 | 3583.17 | 3650.40 / 3580.12 |" in block

    def test_prompt_index_lines_carry_prev_close_and_range(self):
        analyzer = _bare_analyzer()
        overview = _cn_overview()
        overview.indices[0].high_20d = 3650.4
        overview.indices[0].low_20d = 3580.12
        prompt = analyzer._build_review_prompt(overview, [])
        assert "- 上证指数: 3639.59 (↑1.08%) [前收 3600.79；20日区间 3580.12—3650.40]" in prompt


class TestArticleVariant:
    SOURCE = "## 2026-12-08 大盘复盘\n\n### 一、盘面总览\n- 指数共振上行 ✅\n\n### 四、明日交易计划\n**仓位区间：5—7成**"

    def test_prompt_keeps_source_as_the_only_fact_base(self):
        analyzer = _bare_analyzer()
        prompt = analyzer.build_article_review_prompt(self.SOURCE, title="2026-12-08 大盘复盘")

        assert "事实零增量" in prompt
        assert "不要写具体仓位百分比或区间" in prompt
        assert "不要出现 ✅/❌ 勾选项" in prompt
        assert "25 字以内" in prompt
        assert prompt.endswith("# 原始复盘（唯一事实来源）\n# 2026-12-08 大盘复盘\n" + self.SOURCE + "\n")

    def test_prompt_switches_to_english_shell_for_non_zh_output(self):
        analyzer = _bare_analyzer()
        analyzer.config = SimpleNamespace(report_language="en", market_review_color_scheme="green_up")
        prompt = analyzer.build_article_review_prompt("## Recap\nbody", title="Recap")
        assert "Zero new facts" in prompt
        assert "Write the entire article in English" in prompt
        assert prompt.endswith("# Source recap (the only source of facts)\n# Recap\n## Recap\nbody\n")

    def test_generate_article_returns_none_without_analyzer_or_source(self):
        analyzer = _bare_analyzer()
        analyzer.analyzer = None
        assert analyzer.generate_article_review("") is None
        assert analyzer.generate_article_review(self.SOURCE) is None

    def test_generate_article_uses_restrained_sampling_and_records_run(self):
        analyzer = _bare_analyzer()
        fake = FakeAnalyzer(text="# 成长唱戏，权重缺席\n\n正文")
        analyzer.analyzer = fake

        with patch("src.market_analyzer.record_llm_run") as record, patch(
            "src.market_analyzer.record_llm_run_started"
        ) as record_started:
            article = analyzer.generate_article_review(self.SOURCE, title="2026-12-08 大盘复盘")

        assert article == "# 成长唱戏，权重缺席\n\n正文"
        assert fake.calls[0]["temperature"] == 0.5
        assert fake.calls[0]["max_tokens"] == 4096
        assert record_started.call_args.kwargs["call_type"] == "market_review_article"
        assert record.call_args.kwargs["success"] is True
        assert record.call_args.kwargs["call_type"] == "market_review_article"

    def test_generate_article_records_empty_response(self):
        analyzer = _bare_analyzer()
        analyzer.analyzer = FakeAnalyzer(text="   ")

        with patch("src.market_analyzer.record_llm_run") as record, patch(
            "src.market_analyzer.record_llm_run_started"
        ):
            assert analyzer.generate_article_review(self.SOURCE) is None
        assert record.call_args.kwargs["error_type"] == "EmptyResponse"

    def test_api_endpoint_rewrites_request_content_without_touching_history(self):
        pytest.importorskip("fastapi")
        from api.v1.endpoints import analysis as analysis_endpoint
        from api.v1.schemas.analysis import MarketReviewArticleRequest

        fake_analyzer = FakeAnalyzer(text="# 标题\n\n正文")
        config = SimpleNamespace(report_language="zh", market_review_color_scheme="green_up")

        with patch.object(
            analysis_endpoint, "_runtime_build_market_review_llm_analyzer", return_value=fake_analyzer
        ), patch.object(MarketAnalyzer, "_extract_report_title", return_value="标题"):
            response = analysis_endpoint.generate_market_review_article(
                request=MarketReviewArticleRequest(content="## 2026-12-08 大盘复盘\n正文", region="cn"),
                config=config,
                db_manager=MagicMock(),
            )

        assert response.source == "request"
        assert response.title == "标题"
        assert response.language == "zh"
        assert response.content == "# 标题\n\n正文"
        assert fake_analyzer.calls[0]["temperature"] == 0.5

    def test_api_endpoint_requires_content_or_record_id(self):
        pytest.importorskip("fastapi")
        from pydantic import ValidationError

        from api.v1.schemas.analysis import MarketReviewArticleRequest

        with pytest.raises(ValidationError):
            MarketReviewArticleRequest(content="   ")

    def test_api_endpoint_maps_missing_llm_to_503(self):
        pytest.importorskip("fastapi")
        from fastapi import HTTPException

        from api.v1.endpoints import analysis as analysis_endpoint
        from api.v1.schemas.analysis import MarketReviewArticleRequest

        with patch.object(analysis_endpoint, "_runtime_build_market_review_llm_analyzer", return_value=None):
            with pytest.raises(HTTPException) as ctx:
                analysis_endpoint.generate_market_review_article(
                    request=MarketReviewArticleRequest(content="## 复盘\n正文"),
                    config=SimpleNamespace(report_language="zh", market_review_color_scheme="green_up"),
                    db_manager=MagicMock(),
                )
        assert ctx.value.status_code == 503
