# -*- coding: utf-8 -*-
"""
===================================
大盘复盘分析模块
===================================

职责：
1. 获取大盘指数数据（上证、深证、创业板）
2. 搜索市场新闻形成复盘情报
3. 使用大模型生成每日大盘复盘报告
"""

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from inspect import getattr_static
from typing import Optional, Dict, Any, List

import pandas as pd

from src.agent.provider_trace import resolved_model_provider_identity
from src.config import get_config
from src.report_language import normalize_report_language
from src.search_service import SearchService
from src.core.market_profile import get_profile, MarketProfile
from src.core.market_strategy import get_market_strategy_blueprint
from src.core.trading_calendar import get_market_now
from src.llm.backend_registry import (
    LOCAL_CLI_GENERATION_BACKEND_IDS,
    LITELLM_BACKEND_ID,
    resolve_generation_backend_id,
    resolve_generation_fallback_backend_id,
)
from src.llm.generation_backend import GenerationError, GenerationResult
from src.schemas.market_light import MARKET_LIGHT_REGIONS, MarketLightSnapshot
from src.services.run_diagnostics import record_llm_run, record_llm_run_started
from src.services.intelligence_service import IntelligenceService
from src.services.stock_list_parser import ParseStatus, parse_analysis_target
from data_provider.base import DataFetcherManager

logger = logging.getLogger(__name__)

_LEGACY_ANALYZER_BACKEND_ID = "legacy_analyzer"

# 指数历史上下文：用于前收盘、20 日高低点与成交额环比代理的日线窗口。
_INDEX_HISTORY_DAYS = 20
# 成交额环比：|变化| 低于该阈值视为持平，高于该阈值视为显著放量/缩量。
_TURNOVER_FLAT_THRESHOLD_PCT = 3.0
_TURNOVER_SIGNIFICANT_PCT = 20.0
# 情绪极值判定：上涨占比或涨跌停差达到该水平时，盘面信号给出“极值日”提醒。
_EXTREME_UP_RATIO = 0.90
_EXTREME_LIMIT_DIFF = 80

_ENGLISH_SECTION_PATTERNS = {
    "market_summary": r"###\s*(?:1\.\s*)?Market Summary",
    "index_commentary": r"###\s*(?:2\.\s*)?(?:Index Commentary|Major Indices)",
    "sector_highlights": r"###\s*(?:4\.\s*)?(?:Sector Highlights|Sector/Theme Highlights)",
}

# 中文骨架已收敛为 5 段（一盘面总览 / 二指数结构 / 三板块主线 / 四消息催化 / 五明日交易计划）。
# 资金与情绪并入盘面总览；保留旧编号的匹配是为了兼容历史报告与模型偶发输出。
_CHINESE_SECTION_PATTERNS = {
    "market_summary": r"###\s*一、(?:盘面总览|市场总结)",
    "index_commentary": r"###\s*二、(?:指数结构|指数点评|主要指数)",
    "sector_highlights": r"###\s*三、(?:板块主线|热点解读|板块表现)",
    "funds_sentiment": r"###\s*(?:一|四)、(?:资金与情绪|资金动向)",
    "news_catalysts": r"###\s*(?:四|五)、(?:消息催化|后市展望)",
}


@dataclass
class MarketIndex:
    """大盘指数数据"""
    code: str                    # 指数代码
    name: str                    # 指数名称
    current: float = 0.0         # 当前点位
    change: float = 0.0          # 涨跌点数
    change_pct: float = 0.0      # 涨跌幅(%)
    open: float = 0.0            # 开盘点位
    high: float = 0.0            # 最高点位
    low: float = 0.0             # 最低点位
    prev_close: float = 0.0      # 昨收点位
    volume: float = 0.0          # 成交量（手）
    amount: float = 0.0          # 成交额（元）
    amplitude: float = 0.0       # 振幅(%)
    high_20d: Optional[float] = None   # 近 20 个交易日最高点（含当日）
    low_20d: Optional[float] = None    # 近 20 个交易日最低点（含当日）
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'code': self.code,
            'name': self.name,
            'current': self.current,
            'change': self.change,
            'change_pct': self.change_pct,
            'open': self.open,
            'high': self.high,
            'low': self.low,
            'prev_close': self.prev_close,
            'volume': self.volume,
            'amount': self.amount,
            'amplitude': self.amplitude,
            'high_20d': self.high_20d,
            'low_20d': self.low_20d,
        }


@dataclass
class MarketOverview:
    """市场概览数据"""
    date: str                           # 日期
    indices: List[MarketIndex] = field(default_factory=list)  # 主要指数
    up_count: int = 0                   # 上涨家数
    down_count: int = 0                 # 下跌家数
    flat_count: int = 0                 # 平盘家数
    limit_up_count: int = 0             # 涨停家数
    limit_down_count: int = 0           # 跌停家数
    total_amount: float = 0.0           # 两市成交额（亿元）
    # 成交额环比基准：优先取历史复盘记录，其次用指数日线同口径估算。
    prev_total_amount: float = 0.0      # 上一交易日两市成交额（亿元）
    prev_trade_date: str = ""           # 对比基准日
    turnover_change_pct: Optional[float] = None  # 成交额环比(%)
    turnover_source: str = ""           # 环比来源：history | index_proxy
    # north_flow: float = 0.0           # 北向资金净流入（亿元）- 已废弃，接口不可用
    
    # 板块涨幅榜
    top_sectors: List[Dict] = field(default_factory=list)     # 涨幅前5板块
    bottom_sectors: List[Dict] = field(default_factory=list)  # 跌幅前5板块
    top_concepts: List[Dict] = field(default_factory=list)    # 涨幅前5概念
    bottom_concepts: List[Dict] = field(default_factory=list) # 跌幅前5概念


@dataclass
class MarketLightReviewResult:
    """Internal market-review parts built from one overview fetch."""

    overview: MarketOverview
    report: str
    market_light_snapshot: Optional[Dict[str, Any]]
    structured_payload: Dict[str, Any] = field(default_factory=dict)


class MarketAnalyzer:
    """
    大盘复盘分析器
    
    功能：
    1. 获取大盘指数实时行情
    2. 获取市场涨跌统计
    3. 获取板块涨跌榜
    4. 搜索市场新闻
    5. 生成大盘复盘报告
    """
    
    def __init__(
        self,
        search_service: Optional[SearchService] = None,
        analyzer=None,
        region: str = "cn",
        config: Optional[Any] = None,
    ):
        """
        初始化大盘分析器

        Args:
            search_service: 搜索服务实例
            analyzer: AI分析器实例（用于调用LLM）
            region: 市场区域 cn=A股 hk=港股 us=美股 jp=日本 kr=韩国 tw=台股
            config: 本次复盘使用的配置；未传时读取全局配置
        """
        self.config = config or get_config()
        self.search_service = search_service
        self.analyzer = analyzer
        self.data_manager = DataFetcherManager()
        self.region = region if region in ("cn", "us", "hk", "jp", "kr", "tw") else "cn"
        self.profile: MarketProfile = get_profile(self.region)
        self.strategy = get_market_strategy_blueprint(self.region)

    def _log_context(self) -> str:
        return f"component=market_review region={self.region}"

    @staticmethod
    def _resolve_configured_response_provider(
        configured_model: str,
        response_model: str,
        model_list: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        """Match the actual response model against all deployments of one alias."""
        normalized_configured_model = str(configured_model or "").strip()
        normalized_response_model = str(response_model or "").strip().lower()
        if not normalized_configured_model or not normalized_response_model or not model_list:
            return ""

        for entry in model_list:
            params = entry.get("litellm_params", {}) or {}
            model_name = str(entry.get("model_name") or "").strip()
            if not model_name:
                model_name = str(params.get("model") or "").strip()
            if model_name != normalized_configured_model:
                continue

            deployment_model = str(params.get("model") or "").strip()
            if deployment_model.lower() != normalized_response_model:
                continue

            normalized_deployment_model = deployment_model.lower()
            if normalized_deployment_model.startswith("openai/~") or "openrouter" in normalized_deployment_model:
                return "openrouter"

            _resolved_model, resolved_provider = resolved_model_provider_identity(
                deployment_model,
            )
            if resolved_provider:
                return resolved_provider
        return ""

    def _resolve_recorded_provider(
        self,
        *,
        provider: str,
        model: str,
        backend: str,
        usage_provider: str = "",
        response_model: str = "",
    ) -> str:
        """Resolve LiteLLM router aliases before persisting diagnostics."""
        normalized_backend = str(backend or "").strip().lower()
        normalized_model = str(model or "").strip()
        normalized_usage_provider = str(usage_provider or "").strip()
        normalized_response_model = str(response_model or "").strip()
        normalized_provider = str(provider or "").strip()
        resolved_route_provider = ""
        if normalized_backend == "litellm" and normalized_model:
            resolved_route_model, resolved_route_provider = resolved_model_provider_identity(
                normalized_model,
                getattr(self.config, "llm_model_list", None) or [],
            )
            normalized_route = str(resolved_route_model or normalized_model).strip().lower()
            if normalized_route.startswith("openai/~") or "openrouter" in normalized_route:
                resolved_route_provider = "openrouter"
        resolved_response_provider = ""
        if normalized_response_model:
            resolved_response_provider = self._resolve_configured_response_provider(
                normalized_model,
                normalized_response_model,
                getattr(self.config, "llm_model_list", None) or [],
            )
            if resolved_response_provider == "openrouter":
                return resolved_response_provider
        if normalized_usage_provider:
            return normalized_usage_provider
        if normalized_response_model:
            if resolved_response_provider:
                return resolved_response_provider
            if resolved_route_provider == "openrouter":
                return resolved_route_provider
            _wire_model, resolved_provider = resolved_model_provider_identity(
                normalized_response_model,
            )
            if resolved_provider:
                return resolved_provider
        if normalized_backend != "litellm" or not normalized_model:
            return normalized_provider
        return resolved_route_provider or normalized_provider or "openai"

    def _resolve_recorded_error_model(
        self,
        *,
        error: Any,
        fallback_model: str = "",
    ) -> str:
        """Preserve route/model diagnostics for LiteLLM configuration failures."""
        details = getattr(error, "details", None)
        if isinstance(details, dict):
            visited: set[int] = set()

            def _find_error_model(payload: Dict[str, Any]) -> str:
                payload_id = id(payload)
                if payload_id in visited:
                    return ""
                visited.add(payload_id)
                for key in ("last_model", "route_name"):
                    candidate = str(payload.get(key) or "").strip()
                    if candidate:
                        return candidate
                fallback_error = payload.get("fallback_error")
                if isinstance(fallback_error, dict):
                    nested_details = fallback_error.get("details")
                    if isinstance(nested_details, dict):
                        candidate = _find_error_model(nested_details)
                        if candidate:
                            return candidate
                    return _find_error_model(fallback_error)
                return ""

            candidate = _find_error_model(details)
            if candidate:
                return candidate
        backend = str(getattr(error, "backend", "") or "").strip()
        configured_model = str(getattr(self.config, "litellm_model", "") or "").strip()
        normalized_fallback_model = str(fallback_model or "").strip()
        if backend == "litellm":
            return normalized_fallback_model or configured_model or backend
        return normalized_fallback_model or backend

    def _get_output_language(self) -> str:
        """Return the truthful report language (zh/en/ko) for payload and directives."""
        return normalize_report_language(
            getattr(getattr(self, "config", None), "report_language", "zh")
        )

    def _get_review_language(self) -> str:
        # Structural/template language. Korean reuses the English scaffolding;
        # the Korean output directive is applied in the prompt builder.
        language = self._get_output_language()
        return "en" if language == "ko" else language

    def _get_template_review_language(self) -> str:
        return self._get_review_language()

    def _get_market_scope_name(self, review_language: str | None = None) -> str:
        review_language = review_language or self._get_review_language()
        if self.region == "us":
            return "US market" if review_language == "en" else "美股市场"
        if self.region == "hk":
            return "Hong Kong market" if review_language == "en" else "港股市场"
        if self.region == "jp":
            return "Japan market" if review_language == "en" else "日本市场"
        if self.region == "kr":
            return "Korea market" if review_language == "en" else "韩国市场"
        if self.region == "tw":
            return "Taiwan market" if review_language == "en" else "台股市场"
        if review_language == "en":
            return "A-share market"
        return "A股市场"

    def _get_turnover_unit_label(self) -> str:
        """Return the turnover unit label for the current market/language."""
        if self.region == "us":
            return "USD bn" if self._get_review_language() == "en" else "十亿美元"
        if self.region == "hk":
            return "HKD bn" if self._get_review_language() == "en" else "十亿港元"
        if self.region == "jp":
            return "JPY bn" if self._get_review_language() == "en" else "十亿日元"
        if self.region == "kr":
            return "KRW bn" if self._get_review_language() == "en" else "十亿韩元"
        if self.region == "tw":
            return "TWD bn" if self._get_review_language() == "en" else "十亿新台币"
        return "CNY 100m" if self._get_review_language() == "en" else "亿"

    def _format_turnover_value(self, amount_raw: float) -> str:
        """Format raw turnover according to market-specific units."""
        if amount_raw == 0.0:
            return "N/A"
        if self.region in ("us", "hk", "jp", "kr", "tw"):
            return f"{amount_raw / 1e9:.2f}"
        if amount_raw > 1e6:
            return f"{amount_raw / 1e8:.0f}"
        return f"{amount_raw:.0f}"

    def _get_index_change_arrow(self, change_pct: float) -> str:
        if change_pct == 0:
            return "⚪"
        color_scheme = getattr(getattr(self, "config", None), "market_review_color_scheme", "green_up")
        if color_scheme == "red_up":
            return "🔴" if change_pct > 0 else "🟢"
        return "🟢" if change_pct > 0 else "🔴"

    def _get_review_title(self, date: str) -> str:
        if self._get_review_language() == "en":
            market_names = {
                "us": "US Market Recap",
                "hk": "HK Market Recap",
                "jp": "Japan Market Recap",
                "kr": "Korea Market Recap",
                "tw": "Taiwan Market Recap",
            }
            market_name = market_names.get(self.region, "A-share Market Recap")
            return f"## {date} {market_name}"
        if self.region == "tw":
            return f"## {date} 台股大盘复盘"
        return f"## {date} 大盘复盘"

    def _get_index_hint(self) -> str:
        if self._get_review_language() == "en":
            if self.region == "us":
                return "Analyze the key moves in the S&P 500, Nasdaq, Dow, and other major indices."
            if self.region == "hk":
                return "Analyze the key moves in the HSI, Hang Seng Tech, HSCEI, and other major indices."
            if self.region == "jp":
                return "Analyze the key moves in the Nikkei 225, TOPIX, and other major Japanese indices."
            if self.region == "kr":
                return "Analyze the key moves in the KOSPI, KOSDAQ, and other major Korean indices."
            if self.region == "tw":
                return "Analyze TAIEX and the TPEx index; disclose missing indices without inferring their moves."
            return "Analyze the price action in the SSE, SZSE, ChiNext, and other major indices."
        return self.profile.prompt_index_hint

    def _get_strategy_prompt_block(self) -> str:
        if self.region == "tw" and self._get_review_language() == "en":
            return """## Strategy Blueprint: Taiwan Index and News Recap
Assess Taiwan market risk from available TAIEX/TPEx index data and verified news.

### Strategy Principles
- Check index coverage before comparing TAIEX and TPEx direction.
- Distinguish semiconductor heavyweight signals from smaller-company themes.
- Do not invent institutional flows, breadth, aggregate turnover, or sector rankings.

### Analysis Dimensions
- Index Structure: assess trend and divergence only for indices with available data.
- News Catalysts: examine sourced semiconductor, export-chain, and global technology news.

### Action Framework
- Risk-on: available indices and news align; state data limitations.
- Neutral: indices diverge or coverage is incomplete; wait for confirmation.
- Risk-off: indices weaken or external risk rises; prioritize drawdown control."""
        if self.region == "hk" and self._get_review_language() == "en":
            return """## Strategy Blueprint: Hong Kong Market Regime Strategy
Focus on HSI trend, southbound flow dynamics, and sector rotation to define next-session risk posture.

### Strategy Principles
- Read market regime from HSI, HSTECH, and HSCEI alignment first.
- Track southbound capital flow as a key sentiment driver.
- Translate recap into actionable risk-on/risk-off stance with clear invalidation points.

### Analysis Dimensions
- Trend Regime: Classify the market as momentum, range, or risk-off.
  - Are HSI/HSTECH/HSCEI directionally aligned
  - Did volume confirm the move
  - Are key index levels reclaimed or lost
- Capital Flows: Map southbound flow and macro narrative into equity risk appetite.
  - Southbound net flow direction and magnitude
  - USD/HKD and China policy implications
  - Breadth and leadership concentration
- Sector Themes: Identify persistent leaders and vulnerable laggards.
  - Tech/internet platform trend persistence
  - Financials/property sensitivity to policy shifts
  - Defensive vs growth factor rotation

### Action Framework
- Risk-on: broad index breakout with expanding southbound participation.
- Neutral: mixed index signals; focus on selective relative strength.
- Risk-off: failed breakouts and rising volatility; prioritize capital preservation."""
        if self.region == "jp" and self._get_review_language() == "en":
            return """## Strategy Blueprint: Japan Market Regime Strategy
Focus on Nikkei 225, TOPIX, currency dynamics, and global risk appetite to define the next-session trading plan.

### Strategy Principles
- Read Nikkei 225 and TOPIX alignment first, then assess yen moves, semiconductor/export chains, and financials.
- Translate index conclusions into position sizing, trading pace, and risk-control actions.
- Base judgments only on available index data, news, and price action without inventing breadth or sector statistics.

### Analysis Dimensions
- Trend Regime: Classify Japan equities as advancing, range-bound, or defensive.
  - Are Nikkei 225 and TOPIX directionally aligned
  - Have key index ranges been reclaimed or lost
  - Are large-cap weights and growth chains moving together
- Macro & FX: Map yen, rates, and global risk appetite into equity impact.
  - Yen direction and implications for exporters
  - Bank of Japan and US Treasury yield narratives
  - Overseas technology and semiconductor read-through
- Theme Signals: Identify durable leadership and crowded areas to avoid.
  - Semiconductor, automation, and auto-chain persistence
  - Rotation between financials and domestic-demand stocks
  - Whether news catalysts confirm price action

### Action Framework
- Risk-on: major indices rise together with improving external risk appetite and stronger leadership.
- Neutral: index divergence or FX disruption; avoid chasing and wait for confirmation.
- Risk-off: major indices weaken or external risk rises; prioritize position control."""
        if self.region == "kr" and self._get_review_language() == "en":
            return """## Strategy Blueprint: Korea Market Regime Strategy
Focus on KOSPI, KOSDAQ, semiconductor heavyweights, and global technology risk appetite to define the next-session trading plan.

### Strategy Principles
- Read KOSPI and KOSDAQ alignment first, then assess heavyweight signals from Samsung Electronics, SK Hynix, and related technology leaders.
- Separate broad index beta, semiconductor cycle exposure, and growth-stock risk appetite.
- Base judgments only on available index data, news, and price action without inventing breadth or sector statistics.

### Analysis Dimensions
- Trend Regime: Classify Korea equities as advancing, range-bound, or defensive.
  - Are KOSPI and KOSDAQ directionally aligned
  - Are heavyweight technology names supporting the indices
  - Have key support or resistance levels been reclaimed or lost
- Technology Cycle: Map semiconductor, AI hardware, and global technology moves into Korea equity risk.
  - Memory and semiconductor-chain catalysts
  - US technology-market read-through
  - Foreign investor risk appetite signals
- Theme Signals: Identify durable leadership and crowded areas to avoid.
  - Rotation across batteries, autos, and internet platforms
  - KOSDAQ growth-stock risk appetite
  - Whether news catalysts confirm price action

### Action Framework
- Risk-on: KOSPI and KOSDAQ rise together with confirmed technology leadership and improving external risk appetite.
- Neutral: index or heavyweight divergence; keep sizing controlled and wait for confirmation.
- Risk-off: technology heavyweights weaken or external risk rises; prioritize drawdown control."""
        if self.region == "us" and self._get_review_language() == "zh":
            return """## 美股市场三段式复盘策略
聚焦指数趋势、宏观叙事与板块轮动，给出次日风控与仓位框架。

### 策略原则
- 先看标普500、纳斯达克、道琼斯是否同向，确认主线是否一致。
- 结合宏观与流动性指标，识别风险偏好是修复还是转弱。
- 将复盘输出映射为“进攻/均衡/防守”动作建议，并给出明确触发失效条件。

### 分析维度
- 趋势结构：明确市场处于上冲、震荡还是防守转向，判断是否存在关键支撑位背离。
- 资金与情绪：区分宏观政策、货币面与波动率对权益风险的影响。
- 主题线索：识别持续性最强的主题与板块轮动是否形成可交易主线。

### 行动框架
- 进攻：主板块联动上行且量能/风险位同步改善。
- 均衡：指数分化或量能未明显放大，仓位保守执行。
- 防守：突破失守且波动率抬升时，优先减码并保留反弹可交易性。"""
        if not (self.region == "cn" and self._get_review_language() == "en"):
            return self.strategy.to_prompt_block()
        return """## Strategy Blueprint: A-share Three-Phase Recap Strategy
Focus on index trend, liquidity, and sector rotation to shape the next-session trading plan.

### Strategy Principles
- Read index direction first, then confirm liquidity structure, and finally test sector persistence.
- Every conclusion must map to position sizing, trading pace, and risk-control actions.
- Base judgments on today's data and the latest 3-day news flow without inventing unverified information.

### Analysis Dimensions
- Trend Structure: Determine whether the market is in an uptrend, range, or defensive phase.
  - Are the SSE, SZSE, and ChiNext moving in the same direction
  - (only when prev-session turnover is provided) Is the market advancing on expanding volume or slipping on contracting volume
  - (only when prev close / 20-day range is provided) Have key levels been reclaimed or broken; otherwise compare relative strength only
- Liquidity & Sentiment: Identify near-term risk appetite and market temperature.
  - Advance/decline breadth and limit-up/limit-down structure
  - (only when prev-session turnover is provided) Whether turnover is expanding or fading
  - Whether the limit-up/limit-down structure points to a sentiment extreme prone to next-session divergence
- Leading Themes: Distill tradable leadership and areas to avoid.
  - (only when news is provided) Whether leading sectors have clear event catalysts
  - Whether leadership looks like a sustained institutional theme or scattered hot-money rotation
  - Whether weakness is broadening across lagging sectors

### Action Framework
- Offensive: indices rise in sync, turnover expands, and core themes strengthen.
- Balanced: index divergence or low-volume consolidation; keep sizing controlled and wait for confirmation.
- Defensive: indices weaken and laggards broaden; prioritize risk control and de-risking.
- Position sizing follows the system-provided Market Signal reference range; never add exposure into sentiment extremes."""

    def _get_strategy_markdown_block(self, review_language: str | None = None) -> str:
        review_language = review_language or self._get_review_language()
        if self.region == "tw" and review_language == "en":
            return """### 6. Strategy Framework
- **Index Structure**: Assess TAIEX/TPEx direction using available data; disclose missing coverage.
- **News Catalysts**: Follow verified semiconductor, export-chain, and global technology news.
- **Data Limits**: No market breadth, institutional flows, aggregate turnover, or sector rankings.
"""
        if self.region == "hk" and review_language == "en":
            return """### 6. Strategy Framework
- **Trend Regime**: Classify the market as momentum, range, or risk-off based on HSI/HSTECH/HSCEI alignment.
- **Capital Flows**: Track southbound flow direction and macro narrative for risk appetite signals.
- **Sector Themes**: Focus on tech/internet platform persistence and financials/property policy sensitivity.
"""
        if self.region == "jp" and review_language == "en":
            return """### 6. Strategy Framework
- **Trend Regime**: Classify Japan equities as advancing, range-bound, or defensive based on Nikkei 225/TOPIX alignment.
- **Macro & FX**: Track yen, rates, and global risk appetite for exporter and financial-sector implications.
- **Theme Signals**: Focus on semiconductor, automation, auto-chain, financial, and domestic-demand rotation.
"""
        if self.region == "kr" and review_language == "en":
            return """### 6. Strategy Framework
- **Trend Regime**: Classify Korea equities as advancing, range-bound, or defensive based on KOSPI/KOSDAQ alignment.
- **Technology Cycle**: Track semiconductor, AI hardware, and global technology read-through for market risk appetite.
- **Theme Signals**: Focus on battery, auto, internet-platform, and KOSDAQ growth-stock rotation.
"""
        if self.region == "us" and review_language == "zh":
            return """### 六、策略框架
- **趋势结构**：判断市场在进攻、震荡与防守中的状态是否一致。
- **资金与情绪**：结合波动率、宽度和主题轮动评估风险偏好。
- **主题主线**：识别可延续和可放大的行业主线与防守线索。
"""
        if not (self.region == "cn" and review_language == "en"):
            return self.strategy.to_markdown_block()
        return """### 6. Strategy Framework
- **Trend Structure**: Determine whether the market is in an uptrend, range, or defensive phase.
- **Liquidity & Sentiment**: Track breadth, turnover expansion, and whether leaders are diverging.
- **Leading Themes**: Focus on sectors with catalysts and sustained leadership while avoiding broadening weakness.
"""

    def _get_market_mood_text(self, mood_key: str, review_language: str | None = None) -> str:
        review_language = review_language or self._get_review_language()
        if review_language == "en":
            mapping = {
                "strong_up": "strong gains",
                "mild_up": "moderate gains",
                "mild_down": "mild losses",
                "strong_down": "clear weakness",
                "range": "range-bound trading",
            }
        else:
            mapping = {
                "strong_up": "强势上涨",
                "mild_up": "小幅上涨",
                "mild_down": "小幅下跌",
                "strong_down": "明显下跌",
                "range": "震荡整理",
            }
        return mapping[mood_key]

    def get_market_overview(self) -> MarketOverview:
        """
        获取市场概览数据
        
        Returns:
            MarketOverview: 市场概览数据对象
        """
        now = get_market_now("tw") if self.region == "tw" else datetime.now()
        today = now.strftime('%Y-%m-%d')
        overview = MarketOverview(date=today)
        
        # 1. 获取主要指数行情（按 region 切换 A 股/美股）
        overview.indices = self._get_main_indices()

        # 1b. 指数日线上下文：补前收盘、20 日高低点，并为成交额环比提供同口径基准
        index_bars = self._attach_index_history_context(overview)

        # 2. 获取涨跌统计（A 股有，美股无等效数据）
        if self.profile.has_market_stats:
            self._get_market_statistics(overview)
            self._attach_turnover_context(overview, index_bars)

        # 3. 获取板块涨跌榜（A 股有，美股暂无）
        if self.profile.has_sector_rankings:
            self._get_sector_rankings(overview)
            self._get_concept_rankings(overview)
        
        # 4. 获取北向资金（可选）
        # self._get_north_flow(overview)
        
        return overview

    def _attach_index_history_context(self, overview: MarketOverview) -> Dict[str, pd.DataFrame]:
        """Fill prev_close / 20-day high-low for indices that have daily bars.

        Returns the normalized bars keyed by index code so the turnover
        comparison can reuse them without a second fetch. Everything here is
        best-effort: a failed history fetch never blocks the review.
        """
        bars_by_code: Dict[str, pd.DataFrame] = {}
        if self.region != "cn":
            return bars_by_code
        for idx in overview.indices:
            try:
                target = parse_analysis_target(idx.code)
                if target.asset_type != ParseStatus.INDEX:
                    continue
                code = target.canonical_id or idx.code
                df, _source = self.data_manager.get_daily_data(code, days=_INDEX_HISTORY_DAYS + 5)
            except Exception as exc:
                logger.debug(
                    "[Market] %s action=get_index_history code=%s status=failed error=%s",
                    self._log_context(),
                    idx.code,
                    exc,
                )
                continue
            if df is None or getattr(df, "empty", True) or "date" not in df.columns:
                continue
            normalized = df.copy()
            normalized["date"] = normalized["date"].astype(str).str.slice(0, 10)
            normalized = normalized.sort_values("date").reset_index(drop=True)
            bars_by_code[idx.code] = normalized
            recent = normalized.tail(_INDEX_HISTORY_DAYS)
            if "high" in recent.columns:
                highs = pd.to_numeric(recent["high"], errors="coerce").dropna()
                if not highs.empty:
                    idx.high_20d = round(float(highs.max()), 2)
            if "low" in recent.columns:
                lows = pd.to_numeric(recent["low"], errors="coerce").dropna()
                if not lows.empty:
                    idx.low_20d = round(float(lows.min()), 2)
            if not idx.prev_close and "close" in normalized.columns:
                prior = normalized[normalized["date"] < overview.date].tail(1)
                if not prior.empty:
                    prev_close = pd.to_numeric(prior["close"], errors="coerce").dropna()
                    if not prev_close.empty:
                        idx.prev_close = float(prev_close.iloc[-1])
            if idx.high_20d is not None or idx.low_20d is not None or idx.prev_close:
                logger.info(
                    "[Market] %s action=get_index_history code=%s status=success prev_close=%.2f high_20d=%s low_20d=%s",
                    self._log_context(),
                    idx.code,
                    idx.prev_close,
                    idx.high_20d,
                    idx.low_20d,
                )
        return bars_by_code

    def _attach_turnover_context(
        self,
        overview: MarketOverview,
        index_bars: Dict[str, pd.DataFrame],
    ) -> None:
        """Resolve the previous-session turnover baseline and compute the change."""
        if overview.total_amount <= 0:
            return
        prev_amount, prev_date, source = self._load_prev_total_amount_from_history(overview.date)
        if prev_amount <= 0:
            prev_amount, prev_date = self._estimate_prev_total_amount_from_index_bars(overview, index_bars)
            source = "index_proxy" if prev_amount > 0 else ""
        if prev_amount <= 0:
            logger.info(
                "[Market] %s action=resolve_turnover_baseline status=unavailable amount=%.0f(100M)",
                self._log_context(),
                overview.total_amount,
            )
            return
        overview.prev_total_amount = prev_amount
        overview.prev_trade_date = prev_date
        overview.turnover_source = source
        overview.turnover_change_pct = round((overview.total_amount - prev_amount) / prev_amount * 100, 1)
        logger.info(
            "[Market] %s action=resolve_turnover_baseline status=success source=%s prev_date=%s prev_amount=%.0f(100M) change_pct=%s",
            self._log_context(),
            source,
            prev_date,
            prev_amount,
            overview.turnover_change_pct,
        )

    def _load_prev_total_amount_from_history(self, trade_date: str) -> tuple[float, str, str]:
        """Read the most recent earlier market-review record with a turnover value."""
        try:
            from src.core.market_review import MARKET_REVIEW_HISTORY_CODE
            from src.storage import DatabaseManager

            records = DatabaseManager.get_instance().get_analysis_history(
                code=MARKET_REVIEW_HISTORY_CODE,
                days=20,
                limit=30,
            )
        except Exception as exc:
            logger.debug(
                "[Market] %s action=load_prev_turnover source=history status=failed error=%s",
                self._log_context(),
                exc,
            )
            return 0.0, "", ""
        for record in records or []:
            try:
                snapshot = json.loads(getattr(record, "context_snapshot", None) or "")
            except (TypeError, ValueError):
                continue
            if not isinstance(snapshot, dict):
                continue
            if snapshot.get("market_review_region", self.region) != self.region:
                continue
            payload = snapshot.get("market_review_payload") or {}
            if isinstance(payload, dict) and isinstance(payload.get("markets"), dict):
                payload = payload["markets"].get(self.region) or {}
            breadth = payload.get("breadth") if isinstance(payload, dict) else None
            if not isinstance(breadth, dict):
                continue
            record_date = str(payload.get("date") or "")[:10]
            amount = float(breadth.get("total_amount") or 0)
            if amount > 0 and (not record_date or record_date < trade_date):
                return amount, record_date, "history"
        return 0.0, "", ""

    def _estimate_prev_total_amount_from_index_bars(
        self,
        overview: MarketOverview,
        index_bars: Dict[str, pd.DataFrame],
    ) -> tuple[float, str]:
        """Estimate previous-session aggregate turnover from index bars.

        Both the aggregate and the index amounts are proportional intraday, so
        ``today_total * prev_index_amount / today_index_amount`` recovers the
        previous full-session total even when today's bar is still partial.
        """
        today_sum = 0.0
        prev_sum = 0.0
        prev_date = ""
        for df in index_bars.values():
            if df is None or "amount" not in df.columns:
                continue
            today_rows = df[df["date"] == overview.date]
            prior_rows = df[df["date"] < overview.date].tail(1)
            if today_rows.empty or prior_rows.empty:
                continue
            today_amount = float(pd.to_numeric(today_rows["amount"], errors="coerce").fillna(0).iloc[-1])
            prev_amount = float(pd.to_numeric(prior_rows["amount"], errors="coerce").fillna(0).iloc[-1])
            if today_amount <= 0 or prev_amount <= 0:
                continue
            today_sum += today_amount
            prev_sum += prev_amount
            prev_date = str(prior_rows["date"].iloc[-1])
        if today_sum <= 0 or prev_sum <= 0:
            return 0.0, ""
        return overview.total_amount * prev_sum / today_sum, prev_date

    
    def _get_main_indices(self) -> List[MarketIndex]:
        """获取主要指数实时行情"""
        indices = []

        try:
            logger.info("[Market] %s action=get_main_indices status=start", self._log_context())

            # 使用 DataFetcherManager 获取指数行情（按 region 切换）
            data_list = self.data_manager.get_main_indices(region=self.region)

            if data_list:
                for item in data_list:
                    index = MarketIndex(
                        code=item['code'],
                        name=item['name'],
                        current=item['current'],
                        change=item['change'],
                        change_pct=item['change_pct'],
                        open=item['open'],
                        high=item['high'],
                        low=item['low'],
                        prev_close=item['prev_close'],
                        volume=item['volume'],
                        amount=item['amount'],
                        amplitude=item['amplitude']
                    )
                    indices.append(index)

            if not indices:
                logger.warning("[Market] %s action=get_main_indices status=empty", self._log_context())
            else:
                logger.info(
                    "[Market] %s action=get_main_indices status=success count=%d",
                    self._log_context(),
                    len(indices),
                )

        except Exception as e:
            logger.error("[Market] %s action=get_main_indices status=failed error=%s", self._log_context(), e)

        return indices

    def _get_market_statistics(self, overview: MarketOverview):
        """获取市场涨跌统计"""
        try:
            logger.info("[Market] %s action=get_market_stats status=start", self._log_context())

            stats = self.data_manager.get_market_stats(purpose=f"market_review:{self.region}")

            if stats:
                overview.up_count = stats.get('up_count', 0)
                overview.down_count = stats.get('down_count', 0)
                overview.flat_count = stats.get('flat_count', 0)
                overview.limit_up_count = stats.get('limit_up_count', 0)
                overview.limit_down_count = stats.get('limit_down_count', 0)
                overview.total_amount = stats.get('total_amount', 0.0)

                logger.info(
                    "[Market] %s action=get_market_stats status=success up=%s down=%s flat=%s "
                    "limit_up=%s limit_down=%s amount=%.0f(100M)",
                    self._log_context(),
                    overview.up_count,
                    overview.down_count,
                    overview.flat_count,
                    overview.limit_up_count,
                    overview.limit_down_count,
                    overview.total_amount,
                )
            else:
                logger.warning("[Market] %s action=get_market_stats status=empty", self._log_context())

        except Exception as e:
            logger.error("[Market] %s action=get_market_stats status=failed error=%s", self._log_context(), e)

    def _get_sector_rankings(self, overview: MarketOverview):
        """获取板块涨跌榜"""
        try:
            logger.info("[Market] %s action=get_sector_rankings status=start", self._log_context())

            top_sectors, bottom_sectors = self.data_manager.get_sector_rankings(5)

            if top_sectors or bottom_sectors:
                overview.top_sectors = top_sectors
                overview.bottom_sectors = bottom_sectors

                logger.info(
                    "[Market] %s action=get_sector_rankings status=success top=%s bottom=%s",
                    self._log_context(),
                    [s['name'] for s in overview.top_sectors],
                    [s['name'] for s in overview.bottom_sectors],
                )
            else:
                logger.warning("[Market] %s action=get_sector_rankings status=empty", self._log_context())

        except Exception as e:
            logger.error("[Market] %s action=get_sector_rankings status=failed error=%s", self._log_context(), e)

    def _get_concept_rankings(self, overview: MarketOverview):
        """获取概念/题材涨跌榜（fail-open）。"""
        try:
            logger.info("[Market] %s action=get_concept_rankings status=start", self._log_context())

            top_concepts, bottom_concepts = self.data_manager.get_concept_rankings(5)

            if top_concepts or bottom_concepts:
                overview.top_concepts = top_concepts
                overview.bottom_concepts = bottom_concepts

                logger.info(
                    "[Market] %s action=get_concept_rankings status=success top=%s bottom=%s",
                    self._log_context(),
                    [s.get('name') for s in overview.top_concepts],
                    [s.get('name') for s in overview.bottom_concepts],
                )
            else:
                logger.warning("[Market] %s action=get_concept_rankings status=empty", self._log_context())

        except Exception as e:
            logger.warning("[Market] %s action=get_concept_rankings status=failed error=%s", self._log_context(), e)
    
    # def _get_north_flow(self, overview: MarketOverview):
    #     """获取北向资金流入"""
    #     try:
    #         logger.info("[大盘] 获取北向资金...")
    #         
    #         # 获取北向资金数据
    #         df = ak.stock_hsgt_north_net_flow_in_em(symbol="北上")
    #         
    #         if df is not None and not df.empty:
    #             # 取最新一条数据
    #             latest = df.iloc[-1]
    #             if '当日净流入' in df.columns:
    #                 overview.north_flow = float(latest['当日净流入']) / 1e8  # 转为亿元
    #             elif '净流入' in df.columns:
    #                 overview.north_flow = float(latest['净流入']) / 1e8
    #                 
    #             logger.info(f"[大盘] 北向资金净流入: {overview.north_flow:.2f}亿")
    #             
    #     except Exception as e:
    #         logger.warning(f"[大盘] 获取北向资金失败: {e}")
    
    def search_market_news(self) -> List[Dict]:
        """
        搜索市场新闻
        
        Returns:
            新闻列表
        """
        if not self.search_service:
            logger.warning(
                "[Market] %s action=search_market_news status=skipped reason=no_search_service",
                self._log_context(),
            )
            return []
        
        all_news = []

        # 按 region 使用不同的新闻搜索词
        search_queries = self.profile.news_queries
        review_language = self._get_review_language()
        market_names = {
            "cn": "大盘" if review_language == "zh" else "A-share market",
            "us": "美股市场" if review_language == "zh" else "US market",
            "hk": "港股市场" if review_language == "zh" else "HK market",
            "jp": "日本股市" if review_language == "zh" else "Japan stock market",
            "kr": "韩国股市" if review_language == "zh" else "Korea stock market",
            "tw": "台股市场" if review_language == "zh" else "Taiwan stock market",
        }
        
        try:
            logger.info("[Market] %s action=search_market_news status=start", self._log_context())
            
            # 根据 region 设置搜索上下文名称，避免美股搜索被解读为 A 股语境
            market_name = market_names.get(self.region, "大盘")
            for query in search_queries:
                response = self.search_service.search_stock_news(
                    stock_code="market",
                    stock_name=market_name,
                    max_results=3,
                    focus_keywords=query.split()
                )
                if response and response.results:
                    all_news.extend(response.results)
                    logger.info(
                        "[Market] %s action=search_market_news status=query_success count=%d",
                        self._log_context(),
                        len(response.results),
                    )
            
            logger.info(
                "[Market] %s action=search_market_news status=success count=%d",
                self._log_context(),
                len(all_news),
            )
            
        except Exception as e:
            logger.error("[Market] %s action=search_market_news status=failed error=%s", self._log_context(), e)
        
        return all_news
    
    def generate_market_review(self, overview: MarketOverview, news: List) -> str:
        """
        使用大模型生成大盘复盘报告
        
        Args:
            overview: 市场概览数据
            news: 市场新闻列表 (SearchResult 对象列表)
            
        Returns:
            大盘复盘报告文本
        """
        backend_error = self._get_analyzer_generation_backend_config_error()
        if backend_error is not None:
            logger.error(
                "[Market] %s action=generate_review status=failed error_type=%s error=%s",
                self._log_context(),
                type(backend_error).__name__,
                backend_error,
            )
            record_llm_run(
                success=False,
                provider=backend_error.provider or backend_error.backend,
                model=self._resolve_recorded_error_model(error=backend_error),
                call_type="market_review",
                error_type=type(backend_error).__name__,
                error_message=backend_error,
            )
            raise backend_error

        if not self.analyzer or not self.analyzer.is_available():
            logger.warning(
                "[Market] %s action=generate_review status=fallback_template reason=no_analyzer",
                self._log_context(),
            )
            return self._with_tw_index_coverage(self._generate_template_review(overview, news), overview)

        # 构建 Prompt
        prompt = self._build_review_prompt(overview, news)

        logger.info("[Market] %s action=generate_review status=start", self._log_context())
        # Use public analyzer APIs so diagnostics reflect the actual execution backend.
        llm_started_at = time.perf_counter()
        provider, model = self._get_analyzer_generation_backend_identity()
        try:
            record_llm_run_started(
                provider=provider,
                model=model,
                call_type="market_review",
            )
            generation_result = self._generate_market_review_with_metadata(
                prompt,
                provider=provider,
                model=model,
            )
            review = generation_result.text if generation_result else None
            generation_diagnostics = (
                getattr(generation_result, "diagnostics", None) if generation_result is not None else None
            )
            if generation_result is not None:
                model = generation_result.model or model
                usage_payload = getattr(generation_result, "usage", None)
                provider = self._resolve_recorded_provider(
                    provider=generation_result.provider or generation_result.backend or provider,
                    model=model,
                    backend=generation_result.backend or "",
                    usage_provider=(
                        usage_payload.get("provider") if isinstance(usage_payload, dict) else ""
                    ),
                    response_model=(
                        usage_payload.get("response_model") if isinstance(usage_payload, dict) else ""
                    ),
                )
        except Exception as exc:
            error_provider = getattr(exc, "provider", None) or getattr(exc, "backend", None) or provider
            error_model = self._resolve_recorded_error_model(
                error=exc,
                fallback_model=model,
            )
            record_llm_run(
                success=False,
                provider=error_provider,
                model=error_model,
                call_type="market_review",
                duration_ms=int((time.perf_counter() - llm_started_at) * 1000),
                error_type=type(exc).__name__,
                error_message=exc,
            )
            raise

        failed_all_models = (
            isinstance(generation_diagnostics, dict)
            and generation_diagnostics.get("reason") == "all_models_failed"
        )
        record_llm_run(
            success=bool(review),
            provider=provider,
            model=model,
            call_type="market_review",
            duration_ms=int((time.perf_counter() - llm_started_at) * 1000),
            error_type=None if review else ("AllModelsFailed" if failed_all_models else "EmptyResponse"),
            error_message=(
                None
                if review
                else (
                    generation_diagnostics
                    if failed_all_models
                    else "empty market review response"
                )
            ),
        )

        if review:
            logger.info(
                "[Market] %s action=generate_review status=success length=%d",
                self._log_context(),
                len(review),
            )
            # Inject structured data tables into LLM prose sections
            return self._with_tw_index_coverage(self._inject_data_into_review(review, overview, news), overview)

        logger.warning(
            "[Market] %s action=generate_review status=fallback_template reason=empty_llm_response",
            self._log_context(),
        )
        return self._with_tw_index_coverage(self._generate_template_review(overview, news), overview)

    def build_article_review_prompt(self, report: str, *, title: str = "") -> str:
        """Build the prompt that re-renders a finished review as a phone-first article.

        The article is a second rendering of the *same* facts: narrative paragraphs
        for WeChat-style reading, no checklist scaffolding, no explicit position sizes.
        """
        source = (report or "").strip()
        output_language = self._get_output_language()
        if output_language == "zh":
            heading = f"# {title.strip()}\n" if title.strip() else ""
            return f"""你是一位同时懂交易和写作的财经编辑。下面是一份已经完成的{self._get_market_scope_name('zh')}大盘复盘，请把它改写成一篇适合微信公众号竖屏阅读的文章。

【改写原则】
- 事实零增量：只能使用原文出现的数字与结论（指数点位与涨跌幅、涨跌家数、涨停/跌停家数、成交额及其环比、板块名称、新闻线索），不得补充原文没有的数据、个股或预测。
- 删除工作台痕迹：不要出现 ✅/❌ 勾选项、“按策略框架”“置信度中等”“系统未提供数据”等系统口吻，不要输出表格。
- 仓位只做定性表达：不要写具体仓位百分比或区间，改成“仓位宜偏积极 / 宜控制 / 宜防守”这类说法。
- 保留判断的边界：原文标注“未经消息验证”“缺乏环比数据”的地方，用自然语气保留这种不确定性，不要改写成确定结论。

【文章结构】
- 第一行是标题：以 `# ` 开头，25 字以内，概括当天市场最核心的矛盾，不标题党。
- 导语：2—3 句话说清今天发生了什么、最值得关注的是什么。
- 正文：3—5 个 `## ` 小标题，小标题不带编号，每个小标题下 1—3 个短段落（每段不超过 4 行），必要时可用不超过 3 条的短列表。
- 结尾：一段“明天需要留意什么”，把原文的失效条件改写成读者能看懂的观察信号；最后一句保留“仅供参考，不构成投资建议”。

【输出要求】
- 纯 Markdown，不要代码块、不要 JSON、不要任何解释文字
- emoji 最多在标题处用 1 个

---
# 原始复盘（唯一事实来源）
{heading}{source}
"""
        shell_language_label = "Korean (한국어)" if output_language == "ko" else "English"
        heading = f"# {title.strip()}\n" if title.strip() else ""
        return f"""You are a financial editor who also trades. Below is a finished {self._get_market_scope_name('en')} market recap. Rewrite it as a phone-first article for a WeChat-style feed. Write the entire article in {shell_language_label}.

[Rewrite rules]
- Zero new facts: use only numbers and conclusions present in the source (index levels and changes, advancers/decliners, limit-up/down counts, turnover and its change, sector names, news leads). Do not add data, tickers, or forecasts.
- Remove workbench traces: no checkmarks, no "per the strategy framework", no "medium confidence", no "data not provided by the system" wording, no tables.
- Position sizing stays qualitative: no percentages or ranges; say "risk appetite can stay constructive / keep sizing restrained / stay defensive" instead.
- Keep the caveats: where the source says a view is unverified or lacks a baseline, keep that uncertainty in a natural voice.

[Article structure]
- First line is the title, starting with `# `, at most 25 characters (Chinese) / 12 words (English), naming the core tension of the session without clickbait.
- Lead: 2-3 sentences on what happened and what matters most.
- Body: 3-5 `## ` subheads without numbering; 1-3 short paragraphs each (max 4 lines), optional lists of at most 3 items.
- Closing: one section on "what to watch tomorrow" that turns the invalidation triggers into plain-language signals; end with "For reference only, not investment advice."

[Output]
- Pure Markdown, no code blocks, no JSON, no commentary
- At most one emoji, in the title only

---
# Source recap (the only source of facts)
{heading}{source}
"""

    def generate_article_review(self, report: str, *, title: str = "") -> Optional[str]:
        """Render a finished review as an article variant.

        Returns ``None`` when no LLM backend is configured or the response is empty;
        backend configuration errors are raised unchanged.
        """
        source = (report or "").strip()
        if not source:
            return None
        call_type = "market_review_article"
        backend_error = self._get_analyzer_generation_backend_config_error()
        if backend_error is not None:
            logger.error(
                "[Market] %s action=generate_article status=failed error_type=%s error=%s",
                self._log_context(),
                type(backend_error).__name__,
                backend_error,
            )
            record_llm_run(
                success=False,
                provider=backend_error.provider or backend_error.backend,
                model=self._resolve_recorded_error_model(error=backend_error),
                call_type=call_type,
                error_type=type(backend_error).__name__,
                error_message=backend_error,
            )
            raise backend_error

        if not self.analyzer or not self.analyzer.is_available():
            logger.warning("[Market] %s action=generate_article status=skipped reason=no_analyzer", self._log_context())
            return None

        prompt = self.build_article_review_prompt(source, title=title)
        logger.info("[Market] %s action=generate_article status=start", self._log_context())
        llm_started_at = time.perf_counter()
        provider, model = self._get_analyzer_generation_backend_identity()
        try:
            record_llm_run_started(provider=provider, model=model, call_type=call_type)
            generation_result = self._generate_market_review_with_metadata(
                prompt,
                provider=provider,
                model=model,
                max_tokens=4096,
                temperature=0.5,
            )
        except Exception as exc:
            error_provider = getattr(exc, "provider", None) or getattr(exc, "backend", None) or provider
            record_llm_run(
                success=False,
                provider=error_provider,
                model=self._resolve_recorded_error_model(error=exc, fallback_model=model),
                call_type=call_type,
                duration_ms=int((time.perf_counter() - llm_started_at) * 1000),
                error_type=type(exc).__name__,
                error_message=exc,
            )
            raise

        article = (generation_result.text or "").strip() if generation_result is not None else ""
        if generation_result is not None:
            model = generation_result.model or model
            provider = generation_result.provider or generation_result.backend or provider
        record_llm_run(
            success=bool(article),
            provider=provider,
            model=model,
            call_type=call_type,
            duration_ms=int((time.perf_counter() - llm_started_at) * 1000),
            error_type=None if article else "EmptyResponse",
            error_message=None if article else "empty market review article response",
        )
        if not article:
            logger.warning("[Market] %s action=generate_article status=empty", self._log_context())
            return None
        logger.info("[Market] %s action=generate_article status=success length=%d", self._log_context(), len(article))
        return article

    def _tw_index_coverage_lines(self, overview: MarketOverview) -> List[str]:
        """Keep missing Taiwan index coverage explicit even when an LLM omits it."""
        if self.region != "tw":
            return []
        available = {index.code for index in overview.indices}
        missing = [code for code in ("TWII", "TWOII") if code not in available]
        suffix = {"zh": "行情缺失", "en": "data unavailable", "ko": "데이터 없음"}[self._get_output_language()]
        return [f"- {code}: {suffix}" for code in missing]

    def _with_tw_index_coverage(self, report: str, overview: MarketOverview) -> str:
        lines = self._tw_index_coverage_lines(overview)
        if not lines:
            return report
        title = {"zh": "数据边界", "en": "Data Limits", "ko": "데이터 한계"}[self._get_output_language()]
        return f"{report.rstrip()}\n\n### {title}\n" + "\n".join(lines) + "\n"

    def _get_analyzer_generation_backend_config_error(self) -> Optional[GenerationError]:
        """Return analyzer backend config errors without relying on dynamic mock attributes."""
        if self.analyzer is None:
            try:
                resolve_generation_backend_id(self.config)
                resolve_generation_fallback_backend_id(self.config)
            except GenerationError as exc:
                return exc
            return None
        missing = object()
        if getattr_static(self.analyzer, "get_generation_backend_config_error", missing) is missing:
            return None
        method = getattr(self.analyzer, "get_generation_backend_config_error", None)
        if not callable(method):
            return None
        error = method()
        return error if isinstance(error, GenerationError) else None

    def _get_configured_generation_backend_identity(self) -> tuple[str, str]:
        """Best-effort backend identity for legacy analyzers without metadata APIs."""
        backend_id = str(getattr(self.config, "generation_backend", "") or "").strip().lower()
        if not backend_id:
            backend_id = LITELLM_BACKEND_ID
        if backend_id in LOCAL_CLI_GENERATION_BACKEND_IDS:
            return backend_id, backend_id
        return backend_id, str(getattr(self.config, "litellm_model", "") or "")

    def _get_legacy_analyzer_generation_backend_identity(self) -> tuple[str, str]:
        """Return a neutral identity for injected analyzers that expose no metadata APIs."""
        return _LEGACY_ANALYZER_BACKEND_ID, _LEGACY_ANALYZER_BACKEND_ID

    def _get_analyzer_generation_backend_identity(self) -> tuple[str, str]:
        """Use analyzer metadata API when available, otherwise fall back to configured identity."""
        if self.analyzer is None:
            return self._get_configured_generation_backend_identity()
        missing = object()
        if getattr_static(self.analyzer, "get_generation_backend_identity", missing) is not missing:
            method = getattr(self.analyzer, "get_generation_backend_identity", None)
            if callable(method):
                return method()
        return self._get_legacy_analyzer_generation_backend_identity()

    def _generate_market_review_with_metadata(
        self,
        prompt: str,
        *,
        provider: str,
        model: str,
        max_tokens: int = 8192,
        temperature: float = 0.7,
    ) -> Optional[GenerationResult]:
        """Support legacy analyzers that only implement the public generate_text() contract."""
        if self.analyzer is None:
            return None
        missing = object()
        if getattr_static(self.analyzer, "generate_text_with_metadata", missing) is not missing:
            method = getattr(self.analyzer, "generate_text_with_metadata", None)
            if callable(method):
                return method(
                    prompt,
                    max_tokens=max_tokens,
                    temperature=temperature,
                )

        if getattr_static(self.analyzer, "generate_text", missing) is missing:
            raise AttributeError(
                "analyzer must implement generate_text_with_metadata() or generate_text()"
            )
        legacy_method = getattr(self.analyzer, "generate_text", None)
        if not callable(legacy_method):
            raise AttributeError(
                "analyzer must implement generate_text_with_metadata() or generate_text()"
            )
        review = legacy_method(
            prompt,
            max_tokens=max_tokens,
            temperature=temperature,
        )
        if review is None:
            return None
        return GenerationResult(
            text=review,
            provider=provider,
            model=model,
            backend=provider,
            usage={},
        )

    def build_market_review_payload(
        self,
        overview: MarketOverview,
        news: List,
        report: str,
        market_light_snapshot: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Build the structured market-review contract consumed by API, Web, and notifications."""
        language = self._get_output_language()
        sections = self._split_report_sections(report)
        title = self._extract_report_title(report) or self._get_review_title(overview.date).lstrip("# ").strip()
        light = (
            market_light_snapshot or self.build_market_light_snapshot(overview)
            if self._supports_market_light()
            else None
        )
        breadth_dimensions = None
        if isinstance(light, dict):
            dimensions = light.get("dimensions")
            if isinstance(dimensions, dict):
                breadth_dimensions = dimensions.get("breadth")

        breadth_supported = bool(self.profile.has_market_stats)
        if breadth_supported and isinstance(breadth_dimensions, dict) and "available" in breadth_dimensions:
            breadth_supported = bool(breadth_dimensions.get("available"))

        has_breadth_data = False
        if breadth_supported:
            if isinstance(breadth_dimensions, dict) and "available" in breadth_dimensions:
                has_breadth_data = bool(breadth_dimensions.get("available"))
            else:
                breadth_available = overview.up_count + overview.down_count + overview.flat_count > 0
                limit_available = overview.limit_up_count + overview.limit_down_count > 0
                has_breadth_data = bool(breadth_available or limit_available)

        payload = {
            "version": 1,
            "kind": "market_review",
            "region": self.region,
            "language": language,
            "color_scheme": getattr(
                getattr(self, "config", None),
                "market_review_color_scheme",
                "green_up",
            ),
            "title": title,
            "generated_at": datetime.now().isoformat(),
            "date": overview.date,
            "market_scope": self._get_market_scope_name(language),
            "indices": [idx.to_dict() for idx in overview.indices],
            "sectors": {
                "top": list(overview.top_sectors or []),
                "bottom": list(overview.bottom_sectors or []),
            },
            "concepts": {
                "top": list(overview.top_concepts or []),
                "bottom": list(overview.bottom_concepts or []),
            },
            "news": [self._normalize_news_item(item) for item in (news or [])[:8]],
            "sections": sections,
            "markdown_report": report,
        }

        if light is not None:
            payload["market_light"] = light

        if has_breadth_data:
            breadth = {
                "up_count": overview.up_count,
                "down_count": overview.down_count,
                "flat_count": overview.flat_count,
                "limit_up_count": overview.limit_up_count,
                "limit_down_count": overview.limit_down_count,
                "total_amount": overview.total_amount,
                "turnover_unit": self._get_turnover_unit_label(),
            }
            if overview.turnover_change_pct is not None:
                breadth["prev_total_amount"] = overview.prev_total_amount
                breadth["prev_trade_date"] = overview.prev_trade_date
                breadth["turnover_change_pct"] = overview.turnover_change_pct
                breadth["turnover_source"] = overview.turnover_source
            payload["breadth"] = breadth

        return payload

    def _supports_market_light(self) -> bool:
        return self.region in MARKET_LIGHT_REGIONS

    @staticmethod
    def _extract_report_title(report: str) -> str:
        for line in (report or "").splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                return stripped.lstrip("#").strip()
        return ""

    @classmethod
    def _split_report_sections(cls, report: str) -> List[Dict[str, str]]:
        text = (report or "").strip()
        if not text:
            return []
        matches = list(re.finditer(r"^(#{2,3})\s+(.+?)\s*$", text, flags=re.MULTILINE))
        if not matches:
            return [{"key": "full_review", "title": "Review", "markdown": text}]

        sections: List[Dict[str, str]] = []
        first_match = matches[0]
        starts_with_report_title = first_match.start() == 0 and first_match.group(1) == "##"
        content_start_index = 1 if starts_with_report_title else 0
        intro_start = first_match.end() if starts_with_report_title else 0
        intro_end = (
            matches[1].start()
            if starts_with_report_title and len(matches) > 1
            else (len(text) if starts_with_report_title else matches[0].start())
        )
        intro = text[intro_start:intro_end].strip()
        if intro:
            sections.append({"key": "overview", "title": "Overview", "markdown": intro})

        for index, match in enumerate(matches[content_start_index:], start=content_start_index):
            start = match.end()
            end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
            title = match.group(2).strip()
            markdown = text[start:end].strip()
            if not markdown:
                continue
            key = re.sub(r"[^0-9a-zA-Z\u4e00-\u9fff]+", "_", title).strip("_").lower()
            sections.append({
                "key": key or f"section_{index + 1}",
                "title": title,
                "markdown": markdown,
            })
        return sections

    @classmethod
    def _normalize_news_item(cls, item: Any) -> Dict[str, str]:
        return {
            "title": cls._compact_news_text(cls._get_news_field(item, "title"), limit=120),
            "snippet": cls._compact_news_text(cls._get_news_field(item, "snippet"), limit=260),
            "source": cls._compact_news_text(cls._get_news_field(item, "source"), limit=80),
            "published_date": cls._compact_news_text(cls._get_news_field(item, "published_date"), limit=40),
            "url": cls._compact_news_text(cls._get_news_field(item, "url"), limit=240),
        }
    
    def _inject_data_into_review(
        self,
        review: str,
        overview: MarketOverview,
        news: Optional[List] = None,
    ) -> str:
        """Inject structured data tables into the corresponding LLM prose sections."""
        # Build data blocks
        stats_block = self._build_stats_block(overview)
        indices_block = self._build_indices_block(overview)
        sector_block = self._build_sector_block(overview)
        patterns = (
            _ENGLISH_SECTION_PATTERNS
            if self._get_review_language() == "en"
            else _CHINESE_SECTION_PATTERNS
        )

        if stats_block:
            original_review = review
            review = self._insert_after_section(
                review,
                patterns["market_summary"],
                stats_block,
            )
            if review == original_review and stats_block not in review:
                # 标题被模型改写时退而求其次：先试旧骨架的“资金与情绪”，再落到第一个小节之前。
                review = self._insert_after_section(review, patterns["funds_sentiment"], stats_block)
                if review == original_review and stats_block not in review:
                    review = self._insert_before_first_section(review, stats_block)

        if indices_block:
            original_review = review
            review = self._insert_after_section(
                review,
                patterns["index_commentary"],
                indices_block,
            )
            if review == original_review and indices_block not in review:
                if stats_block and stats_block in review:
                    review = self._insert_after_block(review, stats_block, indices_block)
                else:
                    review = self._insert_before_first_section(review, indices_block)

        if sector_block:
            original_review = review
            review = self._insert_after_section(
                review,
                patterns["sector_highlights"],
                sector_block,
            )
            if review == original_review and sector_block not in review:
                fallback_heading = (
                    "### 4. Sector Highlights"
                    if self._get_review_language() == "en"
                    else "### 三、板块主线"
                )
                review = f"{review.rstrip()}\n\n{fallback_heading}\n{sector_block}\n"

        return review

    @staticmethod
    def _insert_after_section(text: str, heading_pattern: str, block: str) -> str:
        """Insert a data block at the end of a markdown section (before the next ### heading)."""
        # Find the heading
        match = re.search(heading_pattern, text)
        if not match:
            return text
        start = match.end()
        # Find the next ### heading after this one
        next_heading = re.search(r'\n###\s', text[start:])
        if next_heading:
            insert_pos = start + next_heading.start()
        else:
            # No next heading — append at end
            insert_pos = len(text)
        # Insert the block before the next heading, with spacing
        return text[:insert_pos].rstrip() + '\n\n' + block + '\n\n' + text[insert_pos:].lstrip('\n')

    @staticmethod
    def _insert_before_first_section(text: str, block: str) -> str:
        """Insert a block right before the first ``###`` section (after title/lead)."""
        first_section = re.search(r"(?m)^###\s", text)
        if not first_section:
            return f"{text.rstrip()}\n\n{block}\n"
        return f"{text[:first_section.start()].rstrip()}\n\n{block}\n\n{text[first_section.start():]}"

    @staticmethod
    def _insert_after_block(text: str, anchor_block: str, block: str) -> str:
        """Insert a block right after an already injected anchor block."""
        anchor_pos = text.find(anchor_block)
        if anchor_pos < 0:
            return text
        insert_pos = anchor_pos + len(anchor_block)
        return f"{text[:insert_pos].rstrip()}\n\n{block}\n{text[insert_pos:]}"

    def _build_stats_block(self, overview: MarketOverview) -> str:
        """Build market statistics block."""
        has_stats = overview.up_count or overview.down_count or overview.total_amount
        has_market_signal = bool(self._supports_market_light() and (overview.indices or has_stats))
        if not has_stats and not has_market_signal:
            return ""
        light = self.build_market_light_snapshot(overview) if has_market_signal else None
        if self._get_review_language() == "en":
            lines = []
            if isinstance(light, dict):
                lines.extend(
                    [
                        f"- **Market Signal**: {light['score']}/100 "
                        f"({light['temperature_label']}, {light['label']})",
                        f"- **Drivers**: {'; '.join(light['reasons'])}",
                        f"- **Guidance**: {light['guidance']}",
                        f"- **Reference position range**: {self._build_position_range(overview)}",
                    ]
                )
            if has_stats:
                if lines:
                    lines.append("")
                lines.append(
                    f"- **Breadth**: Advancers {overview.up_count} / Decliners {overview.down_count} / "
                    f"Flat {overview.flat_count}; "
                    f"Limit-up {overview.limit_up_count} / Limit-down {overview.limit_down_count}; "
                    f"Turnover {overview.total_amount:.0f} ({self._get_turnover_unit_label()})"
                    f"{self._format_turnover_change_suffix(overview, language='en')}"
                )
            return "\n".join(lines)
        lines = []
        score = light["score"] if isinstance(light, dict) else None
        label = light["temperature_label"] if isinstance(light, dict) else ""
        participation = overview.up_count + overview.down_count
        up_ratio = overview.up_count / participation if participation else 0.0
        limit_spread = overview.limit_up_count - overview.limit_down_count
        if isinstance(light, dict) and score is not None:
            lines.extend(
                [
                    f"- **盘面信号**：{score}/100（{label}，{light['label']}）",
                    f"- **信号依据**：{'；'.join(light['reasons'])}",
                    f"- **操作建议**：{light['guidance']}",
                    f"- **参考仓位区间**：{self._build_position_range(overview)}",
                ]
            )
        if has_stats:
            if lines:
                lines.append("")
            lines.extend(
                [
                    "| 指标 | 数值 | 观察 |",
                    "|------|------|------|",
                    f"| 上涨/下跌/平盘 | {overview.up_count} / {overview.down_count} / {overview.flat_count} | 上涨占比(不含平盘) {up_ratio:.1%} |",
                    f"| 涨停/跌停 | {overview.limit_up_count} / {overview.limit_down_count} | 涨跌停差 {limit_spread:+d} |",
                    f"| 两市成交额 | {overview.total_amount:.0f} 亿{self._format_turnover_change_suffix(overview)} | {self._describe_turnover(overview)} |",
                ]
            )
        return "\n".join(lines)

    @staticmethod
    def _is_extreme_sentiment(overview: MarketOverview) -> bool:
        """Detect sentiment-extreme sessions (near-universal advance or limit-up flood)."""
        participation = overview.up_count + overview.down_count
        if participation and overview.up_count / participation >= _EXTREME_UP_RATIO:
            return True
        return (overview.limit_up_count - overview.limit_down_count) >= _EXTREME_LIMIT_DIFF

    def _build_position_range(self, overview: MarketOverview) -> str:
        """Map the market-light score to a reference position range (deterministic)."""
        scores = self._build_market_light_scores(overview)
        score = int(scores["score"])
        language = self._get_review_language()
        if language == "en":
            if score >= 75:
                base = "60-80%"
            elif score >= 60:
                base = "50-70%"
            elif score >= 45:
                base = "40-60%"
            elif score >= 30:
                base = "20-40%"
            else:
                base = "0-30%"
            if score >= 60 and self._is_extreme_sentiment(overview):
                return f"{base} at most; do not add exposure into sentiment extremes"
            return base
        if score >= 75:
            base = "6—8成"
        elif score >= 60:
            base = "5—7成"
        elif score >= 45:
            base = "4—6成"
        elif score >= 30:
            base = "2—4成"
        else:
            base = "0—3成"
        if score >= 60 and self._is_extreme_sentiment(overview):
            return f"{base}为上限，情绪极值日不加仓追高"
        return base

    @staticmethod
    def _format_turnover_change_suffix(overview: MarketOverview, *, language: str = "zh") -> str:
        change = overview.turnover_change_pct
        if change is None:
            return ""
        baseline = f" vs {overview.prev_trade_date}" if overview.prev_trade_date else ""
        if language == "en":
            return f" ({change:+.1f}%{baseline})"
        baseline = f"（较 {overview.prev_trade_date} " if overview.prev_trade_date else "（"
        return f"{baseline}{change:+.1f}%）"

    @staticmethod
    def _get_directional_index_changes(overview: MarketOverview) -> List[float]:
        """Exclude VIX volatility returns from the directional index average."""
        return [
            idx.change_pct
            for idx in overview.indices
            if idx.change_pct is not None
            and str(idx.code or "").strip().upper() not in {"VIX", "^VIX"}
        ]

    def build_market_light_snapshot(self, overview: MarketOverview) -> Dict[str, Any]:
        """Build a deterministic market-light snapshot from structured breadth data."""
        scores = self._build_market_light_scores(overview)
        score = int(scores["score"])
        temperature_label = str(scores["temperature_label"])
        if score >= 60:
            status = "green"
        elif score >= 40:
            status = "yellow"
        else:
            status = "red"

        if self._get_review_language() == "en":
            label_map = {
                "green": "risk-on",
                "yellow": "balanced",
                "red": "risk-off",
            }
            guidance_map = {
                "green": "Risk appetite is acceptable; focus on leading themes and position discipline.",
                "yellow": "Signals are mixed; keep position sizing moderate and wait for confirmation.",
                "red": "Risk is elevated; prioritize drawdown control and avoid chasing weak rebounds.",
            }
            reasons = self._build_market_light_reasons_en(overview, score)
        else:
            label_map = {
                "green": "可进攻",
                "yellow": "需观察",
                "red": "偏防守",
            }
            guidance_map = {
                "green": "风险偏好尚可，关注主线延续与仓位纪律。",
                "yellow": "信号分化，控制仓位并等待量价确认。",
                "red": "风险偏高，优先控制回撤，避免追高弱反弹。",
            }
            reasons = self._build_market_light_reasons_zh(overview, score)

        guidance = guidance_map[status]
        if status == "green" and self._is_extreme_sentiment(overview):
            guidance = (
                "Sentiment is at an extreme; expect next-session divergence, do not add exposure or chase high-level momentum."
                if self._get_review_language() == "en"
                else "情绪处于极值区间，警惕次日分歧兑现；持仓不加码、不追高位接力。"
            )
            if "情绪极值" not in " ".join(reasons) and "sentiment extreme" not in " ".join(reasons):
                reasons.append(
                    "breadth/limit spread at an extreme, sentiment extreme"
                    if self._get_review_language() == "en"
                    else "宽度/涨跌停结构处于极值，情绪极值"
                )
                reasons = reasons[:4]

        snapshot = MarketLightSnapshot(
            region=self.region,
            trade_date=overview.date,
            status=status,
            label=label_map[status],
            score=score,
            temperature_label=temperature_label,
            reasons=reasons,
            guidance=guidance,
            dimensions=scores["dimensions"],
            data_quality=str(scores["data_quality"]),
        )
        return snapshot.model_dump()

    def _build_market_light_reasons_zh(self, overview: MarketOverview, score: int) -> List[str]:
        participation = overview.up_count + overview.down_count
        up_ratio = overview.up_count / participation if participation else None
        reasons: List[str] = []
        if up_ratio is not None:
            if up_ratio >= 0.6:
                reasons.append(f"上涨家数占比 {up_ratio:.0%}，赚钱效应扩散")
            elif up_ratio <= 0.4:
                reasons.append(f"上涨家数占比 {up_ratio:.0%}，亏钱效应较强")
            else:
                reasons.append(f"上涨家数占比 {up_ratio:.0%}，市场分化")
        index_changes = self._get_directional_index_changes(overview)
        if index_changes:
            avg_change = sum(index_changes) / len(index_changes)
            reasons.append(f"主要指数平均涨跌幅 {avg_change:+.2f}%")
        if overview.limit_up_count or overview.limit_down_count:
            reasons.append(f"涨跌停差 {overview.limit_up_count - overview.limit_down_count:+d}")
        if not reasons and overview.total_amount:
            reasons.append(
                f"成交额 {overview.total_amount:.0f} 亿{self._format_turnover_change_suffix(overview)}，{self._describe_turnover(overview)}"
            )
        if not reasons:
            reasons.append("结构化涨跌数据有限，按可用行情综合判断")
        return reasons[:4]

    def _build_market_light_reasons_en(self, overview: MarketOverview, score: int) -> List[str]:
        participation = overview.up_count + overview.down_count
        up_ratio = overview.up_count / participation if participation else None
        reasons: List[str] = []
        if up_ratio is not None:
            if up_ratio >= 0.6:
                reasons.append(f"advancers ratio {up_ratio:.0%}, breadth is expanding")
            elif up_ratio <= 0.4:
                reasons.append(f"advancers ratio {up_ratio:.0%}, downside pressure dominates")
            else:
                reasons.append(f"advancers ratio {up_ratio:.0%}, breadth is mixed")
        index_changes = self._get_directional_index_changes(overview)
        if index_changes:
            avg_change = sum(index_changes) / len(index_changes)
            reasons.append(f"average major-index change {avg_change:+.2f}%")
        if overview.limit_up_count or overview.limit_down_count:
            reasons.append(f"limit-up/down spread {overview.limit_up_count - overview.limit_down_count:+d}")
        if not reasons and overview.total_amount:
            reasons.append(
                f"turnover {overview.total_amount:.0f} ({self._get_turnover_unit_label()}){self._format_turnover_change_suffix(overview, language='en')}"
            )
        if not reasons:
            reasons.append("limited structured breadth data; using available market inputs")
        return reasons[:4]

    def _build_indices_block(self, overview: MarketOverview) -> str:
        """构建指数行情表格。

        竖屏阅读时 8 列宽表会被压成逐行卡片，这里拆成两张 5 列以内的窄表：
        价格与成交（最新/涨跌幅/振幅/成交额）+ 日内区间与 20 日位置（开盘/最高/最低/20日高低）。
        """
        if not overview.indices:
            return ""
        language = self._get_review_language()
        amount_label = (
            f"Turnover ({self._get_turnover_unit_label()})"
            if language == "en"
            else f"成交额({self._get_turnover_unit_label() if self.region == 'tw' else '亿'})"
        )
        has_range_context = any(idx.high_20d is not None or idx.low_20d is not None for idx in overview.indices)
        if language == "en":
            price_header = ["Index", "Last", "Change %", "Amplitude", amount_label]
            range_header = ["Index", "Open", "High", "Low"] + (["20D High/Low"] if has_range_context else [])
        else:
            price_header = ["指数", "最新", "涨跌幅", "振幅", amount_label]
            range_header = ["指数", "开盘", "最高", "最低"] + (["20日高/低"] if has_range_context else [])
        price_lines = ["| " + " | ".join(price_header) + " |", "|" + "---|" * len(price_header)]
        range_lines = ["| " + " | ".join(range_header) + " |", "|" + "---|" * len(range_header)]
        for idx in overview.indices:
            arrow = self._get_index_change_arrow(idx.change_pct)
            amount_raw = idx.amount or 0.0
            price_lines.append(
                f"| {idx.name} | {idx.current:.2f} | {arrow} {idx.change_pct:+.2f}% | "
                f"{self._format_optional_pct(idx.amplitude)} | {self._format_turnover_value(amount_raw)} |"
            )
            range_cells = [
                idx.name,
                self._format_optional_number(idx.open),
                self._format_optional_number(idx.high),
                self._format_optional_number(idx.low),
            ]
            if has_range_context:
                high_20d = f"{idx.high_20d:.2f}" if idx.high_20d is not None else "N/A"
                low_20d = f"{idx.low_20d:.2f}" if idx.low_20d is not None else "N/A"
                range_cells.append(f"{high_20d} / {low_20d}")
            range_lines.append("| " + " | ".join(range_cells) + " |")
        return "\n".join(price_lines) + "\n\n" + "\n".join(range_lines)

    def _build_sector_block(self, overview: MarketOverview) -> str:
        """Build industry and concept ranking blocks."""
        if (
            not overview.top_sectors
            and not overview.bottom_sectors
            and not overview.top_concepts
            and not overview.bottom_concepts
        ):
            return ""
        lines = []
        language = self._get_review_language()

        def append_ranking(title: str, name_label: str, rows: List[Dict]) -> None:
            if not rows:
                return
            if lines:
                lines.append("")
            lines.extend([
                title,
                f"| {'Rank' if language == 'en' else '排名'} | {name_label} | {'Change' if language == 'en' else '涨跌幅'} |",
                "|------|------|--------|",
            ])
            for rank, item in enumerate(rows[:5], 1):
                lines.append(
                    f"| {rank} | {item.get('name', '-')} | {self._format_signed_pct(item.get('change_pct'))} |"
                )

        if language == "en":
            append_ranking("#### Leading Industry Sectors", "Sector", overview.top_sectors)
            append_ranking("#### Lagging Industry Sectors", "Sector", overview.bottom_sectors)
            append_ranking("#### Leading Concept Themes", "Concept", overview.top_concepts)
            append_ranking("#### Lagging Concept Themes", "Concept", overview.bottom_concepts)
        else:
            append_ranking("#### 行业板块领涨 Top 5", "行业板块", overview.top_sectors)
            append_ranking("#### 行业板块领跌 Top 5", "行业板块", overview.bottom_sectors)
            append_ranking("#### 概念板块领涨 Top 5", "概念板块", overview.top_concepts)
            append_ranking("#### 概念板块领跌 Top 5", "概念板块", overview.bottom_concepts)
        return "\n".join(lines)

    def _build_news_block(self, news: List) -> str:
        """Build a compact source-aware news catalyst list for the rendered report."""
        if not news:
            return ""
        language = self._get_review_language()
        if language == "en":
            lines = [
                "#### News Catalysts",
            ]
        else:
            lines = [
                "#### 近三日市场线索",
            ]

        for idx, item in enumerate(news[:5], 1):
            lines.append(self._format_news_catalyst_line(idx, item, language=language))
        return "\n".join(lines)

    @staticmethod
    def _get_news_field(item: Any, field: str) -> str:
        if hasattr(item, field):
            value = getattr(item, field, "") or ""
        elif isinstance(item, dict):
            value = item.get(field, "") or ""
        else:
            value = ""
        return str(value).strip()

    @classmethod
    def _format_news_catalyst_line(cls, idx: int, item: Any, *, language: str = "zh") -> str:
        fallback_title = "Untitled catalyst" if language == "en" else "未命名线索"
        title = cls._compact_news_text(cls._get_news_field(item, "title"), limit=90) or fallback_title
        source = cls._compact_news_text(cls._get_news_field(item, "source"), limit=40)
        date_text = cls._compact_news_text(cls._get_news_field(item, "published_date"), limit=24)
        url = cls._compact_news_text(cls._get_news_field(item, "url"), limit=0)
        title_text = cls._escape_markdown_link_label(title)
        if url:
            title_text = f"[{title_text}]({url})"
        meta_parts = [part for part in (source, date_text) if part]
        if language == "en":
            meta = f" ({' / '.join(meta_parts)})" if meta_parts else ""
        else:
            meta = f"（{' / '.join(meta_parts)}）" if meta_parts else ""
        return f"- {idx}. {title_text}{meta}"

    @staticmethod
    def _compact_news_text(value: str, *, limit: int) -> str:
        text = " ".join(str(value or "").split())
        if limit <= 0 or len(text) <= limit:
            return text
        return text[: max(0, limit - 3)].rstrip() + "..."

    @staticmethod
    def _format_optional_number(value: float) -> str:
        return "N/A" if value in (None, 0, 0.0) else f"{value:.2f}"

    @staticmethod
    def _format_optional_pct(value: float) -> str:
        return "N/A" if value in (None, 0, 0.0) else f"{value:.2f}%"

    @staticmethod
    def _format_signed_pct(value: Any) -> str:
        try:
            numeric_value = float(value)
        except (TypeError, ValueError):
            return "N/A"
        return f"{numeric_value:+.2f}%"

    @classmethod
    def _format_ranking_summary(cls, rows: List[Dict], limit: int = 3) -> str:
        parts = []
        for item in (rows or [])[:limit]:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            parts.append(f"{name}({cls._format_signed_pct(item.get('change_pct'))})")
        return ", ".join(parts)

    @staticmethod
    def _escape_markdown_link_label(value: str) -> str:
        return value.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")

    def _describe_turnover(self, overview: MarketOverview) -> str:
        """Describe turnover relative to the previous session when a baseline exists."""
        change = overview.turnover_change_pct
        if change is None:
            return self._describe_turnover_level(overview.total_amount)
        english = self._get_review_language() == "en"
        if abs(change) < _TURNOVER_FLAT_THRESHOLD_PCT:
            return "volume flat" if english else "量能持平"
        if change >= _TURNOVER_SIGNIFICANT_PCT:
            return "volume expanding sharply" if english else "显著放量"
        if change > 0:
            return "volume expanding" if english else "放量"
        if change <= -_TURNOVER_SIGNIFICANT_PCT:
            return "volume contracting sharply" if english else "显著缩量"
        return "volume contracting" if english else "缩量"

    def _describe_turnover_level(self, total_amount: float) -> str:
        """Absolute activity fallback used when no previous-session baseline is available."""
        if self._get_review_language() == "en":
            if total_amount >= 15000:
                return "high activity"
            if total_amount >= 9000:
                return "moderate activity"
            if total_amount > 0:
                return "low activity"
            return "no data"
        if total_amount >= 15000:
            return "高活跃度"
        if total_amount >= 9000:
            return "中等活跃"
        if total_amount > 0:
            return "缩量观望"
        return "暂无数据"

    def _build_market_light_scores(self, overview: MarketOverview) -> Dict[str, Any]:
        """Build the canonical Market Light scores used by reports and alerts."""

        participants = overview.up_count + overview.down_count
        breadth_available = bool(self.profile.has_market_stats and participants > 0)
        breadth_score = 50
        if breadth_available:
            breadth_score = int(overview.up_count / participants * 100)

        index_changes = self._get_directional_index_changes(overview)
        index_available = bool(index_changes)
        index_score = 50
        if index_available:
            avg_change = sum(index_changes) / len(index_changes)
            index_score = int(max(0, min(100, 50 + avg_change * 12)))

        limit_total = overview.limit_up_count + overview.limit_down_count
        limit_available = bool(self.profile.has_market_stats and limit_total > 0)
        limit_score = 50
        if limit_available:
            limit_score = int(overview.limit_up_count / limit_total * 100)

        dimensions = {
            "breadth": {"score": breadth_score, "available": breadth_available},
            "index": {"score": index_score, "available": index_available},
            "limit": {"score": limit_score, "available": limit_available},
        }

        if not index_available:
            data_quality = "unavailable"
        elif all(dimension["available"] for dimension in dimensions.values()):
            data_quality = "ok"
        else:
            data_quality = "partial"

        score = int(round(breadth_score * 0.45 + index_score * 0.35 + limit_score * 0.20))
        if self._get_review_language() == "en":
            if score >= 70:
                label = "risk-on"
            elif score >= 55:
                label = "constructive"
            elif score >= 40:
                label = "mixed"
            else:
                label = "defensive"
        else:
            if score >= 70:
                label = "强势"
            elif score >= 55:
                label = "偏暖"
            elif score >= 40:
                label = "震荡"
            else:
                label = "偏弱"
        return {
            "score": score,
            "temperature_label": label,
            "dimensions": dimensions,
            "data_quality": data_quality,
        }

    def _build_market_temperature(self, overview: MarketOverview) -> tuple[int, str]:
        scores = self._build_market_light_scores(overview)
        score = int(scores["score"])
        label = str(scores["temperature_label"])
        return score, label

    def _build_output_template_sections(self, review_language: str, *, has_news: bool = True) -> str:
        """Build LLM output sections according to market data capabilities.

        中文骨架收敛为 5 段：三板块主线（有榜单时）/ 四消息催化（有新闻时）/ 明日交易计划
        （风险提示并入计划段末尾）。资金与情绪不再单列，由盘面总览吸收。
        """
        if review_language == "en":
            sections: List[str] = []
            section_number = 3
            if self.profile.has_market_stats:
                sections.append(f"""### {section_number}. Fund Flows
(Interpret only the provided turnover, participation, breadth, and flow signals.)""")
                section_number += 1
            if self.profile.has_sector_rankings:
                sections.append(f"""### {section_number}. Sector Highlights
(Analyze only the provided industry-sector and concept/theme rankings.)""")
                section_number += 1
            if has_news:
                sections.append(f"""### {section_number}. News Catalysts
(Connect recent news to index price action and macro/external-market clues. Do not infer unsupported breadth, fund-flow, or sector-ranking data.)""")
                section_number += 1
            sections.extend([
                f"""### {section_number}. Outlook
(Provide the near-term outlook based on index price action and the available news.)""",
                f"""### {section_number + 1}. Risk Alerts
(List the main risks to monitor.)""",
                f"""### {section_number + 2}. Strategy Plan
(Provide an offensive/balanced/defensive stance, a position-sizing guideline that matches the provided Market Signal reference range, one invalidation trigger, and end with "For reference only, not investment advice.")""",
            ])
            return "\n\n".join(sections)

        numerals = ["一", "二", "三", "四", "五", "六", "七", "八"]
        section_number = 3
        sections = []

        def add_section(title: str, hint: str) -> None:
            nonlocal section_number
            sections.append(f"### {numerals[section_number - 1]}、{title}\n{hint}")
            section_number += 1

        if self.profile.has_sector_rankings:
            add_section(
                "板块主线",
                "（区分行业板块与概念题材，分析领涨/领跌背后的逻辑、持续性和是否形成主线；仅分析已提供的榜单，不扩展未提供的数据）",
            )
        if has_news:
            add_section(
                "消息催化",
                "（结合近三日新闻和指数表现，提炼真正影响明日交易的催化或扰动；新闻与盘面不一致时指出分歧；不要推断未提供的资金流或板块榜）",
            )
        plan_hint = (
            "（给出进攻/均衡/防守结论、仓位区间、关注方向、回避方向和一个触发失效条件"
            "；结论与仓位区间必须与系统给出的“盘面信号/参考仓位区间”一致，不得另给数值"
            "；末尾用一条“主要风险”概括最需警惕的风险，最后补充“建议仅供参考，不构成投资建议”。）"
            if self.profile.has_market_stats
            else "（给出进攻/均衡/防守结论、仓位建议、关注方向、回避方向和一个触发失效条件；末尾用一条“主要风险”概括最需警惕的风险，最后补充“建议仅供参考，不构成投资建议”。）"
        )
        add_section("明日交易计划", plan_hint)
        return "\n\n".join(sections)

    def _format_index_context(self, idx: MarketIndex) -> str:
        """Append prev-close / 20-day range context to an index line when available."""
        english = self._get_review_language() == "en"
        parts: List[str] = []
        if idx.prev_close:
            parts.append(f"prev close {idx.prev_close:.2f}" if english else f"前收 {idx.prev_close:.2f}")
        if idx.high_20d and idx.low_20d:
            parts.append(
                f"20D range {idx.low_20d:.2f}-{idx.high_20d:.2f}"
                if english
                else f"20日区间 {idx.low_20d:.2f}—{idx.high_20d:.2f}"
            )
        if not parts:
            return ""
        return " [" + ("; ".join(parts) if english else "；".join(parts)) + "]"

    def _build_signal_block(self, overview: MarketOverview) -> str:
        """Render the code-computed Market Signal so the LLM reuses it instead of re-deriving one."""
        if not self._supports_market_light():
            return ""
        snapshot = self.build_market_light_snapshot(overview)
        reasons = "；".join(str(item) for item in snapshot.get("reasons", []) if item)
        if self._get_review_language() == "en":
            return (
                f"\n\n## Market Signal\n"
                f"- Score: {snapshot['score']}/100 ({snapshot['label']})\n"
                f"- Basis: {reasons or 'N/A'}\n"
                f"- Reference position range: {self._build_position_range(overview)}\n"
                f"- Guidance: {snapshot['guidance']}"
            )
        return (
            f"\n\n## 盘面信号\n"
            f"- 分数: {snapshot['score']}/100（{snapshot['label']}）\n"
            f"- 依据: {reasons or 'N/A'}\n"
            f"- 参考仓位区间: {self._build_position_range(overview)}\n"
            f"- 指引: {snapshot['guidance']}"
        )

    def _build_review_prompt(self, overview: MarketOverview, news: List) -> str:
        """构建复盘报告 Prompt"""
        review_language = self._get_review_language()
        # Korean reuses the English structural template but the model is told to
        # write the entire shell, headings, guidance and conclusion in Korean.
        shell_language_label = "Korean (한국어)" if self._get_output_language() == "ko" else "English"

        # 指数行情信息（简洁格式，不用emoji）
        indices_text = ""
        for idx in overview.indices:
            direction = "↑" if idx.change_pct > 0 else "↓" if idx.change_pct < 0 else "-"
            indices_text += (
                f"- {idx.name}: {idx.current:.2f} ({direction}{abs(idx.change_pct):.2f}%)"
                f"{self._format_index_context(idx)}\n"
            )
        
        # 板块信息
        top_sectors_text = self._format_ranking_summary(overview.top_sectors)
        bottom_sectors_text = self._format_ranking_summary(overview.bottom_sectors)
        top_concepts_text = self._format_ranking_summary(overview.top_concepts)
        bottom_concepts_text = self._format_ranking_summary(overview.bottom_concepts)
        
        # 新闻信息 - 支持 SearchResult 对象或字典
        news_text = ""
        for i, n in enumerate(news[:6], 1):
            # 兼容 SearchResult 对象和字典
            title = self._compact_news_text(self._get_news_field(n, "title"), limit=90)
            snippet = self._compact_news_text(self._get_news_field(n, "snippet"), limit=220)
            source = self._compact_news_text(self._get_news_field(n, "source"), limit=60)
            published_date = self._compact_news_text(self._get_news_field(n, "published_date"), limit=30)
            url = self._compact_news_text(self._get_news_field(n, "url"), limit=180)
            meta_parts = [part for part in (source, published_date) if part]
            meta = f" ({' / '.join(meta_parts)})" if meta_parts else ""
            url_line = f"\n   URL: {url}" if url else ""
            news_text += f"{i}. {title}{meta}\n   {snippet or '-'}{url_line}\n"
        
        # 按 region 组装市场概况与板块区块（美股/港股/日韩无涨跌家数、板块数据）
        stats_block = ""
        sector_block = ""
        data_limits_block = ""
        if review_language == "en":
            if self.profile.has_market_stats:
                turnover_line = f"- Turnover: {overview.total_amount:.0f} ({self._get_turnover_unit_label()})"
                if overview.turnover_change_pct is not None:
                    turnover_line += (
                        f" ({overview.turnover_change_pct:+.1f}% vs {overview.prev_trade_date}, "
                        f"{self._describe_turnover(overview)})"
                    )
                stats_block = f"""## Market Breadth
- Advancers: {overview.up_count} | Decliners: {overview.down_count} | Flat: {overview.flat_count}
- Limit-up: {overview.limit_up_count} | Limit-down: {overview.limit_down_count}
{turnover_line}
{self._build_signal_block(overview)}"""

            if self.profile.has_sector_rankings:
                sector_block = f"""## Sector / Theme Performance
Industry leading: {top_sectors_text if top_sectors_text else "N/A"}
Industry lagging: {bottom_sectors_text if bottom_sectors_text else "N/A"}
Concept leading: {top_concepts_text if top_concepts_text else "N/A"}
Concept lagging: {bottom_concepts_text if bottom_concepts_text else "N/A"}"""

            data_limit_lines = self._tw_index_coverage_lines(overview)
            if not self.profile.has_market_stats:
                data_limit_lines.append(
                    "- Market breadth, aggregate turnover, participation, and fund-flow signals are not available for this market."
                )
            if not self.profile.has_sector_rankings:
                data_limit_lines.append("- Sector/theme ranking data is not available for this market.")
            if data_limit_lines:
                data_limits_block = "## Data Limits\n" + "\n".join(data_limit_lines)
        else:
            if self.profile.has_market_stats:
                turnover_line = f"- 两市成交额: {overview.total_amount:.0f} 亿元"
                if overview.turnover_change_pct is not None:
                    turnover_line += (
                        f"（较 {overview.prev_trade_date} {overview.turnover_change_pct:+.1f}%，"
                        f"{self._describe_turnover(overview)}）"
                    )
                stats_block = f"""## 市场概况
- 上涨: {overview.up_count} 家 | 下跌: {overview.down_count} 家 | 平盘: {overview.flat_count} 家
- 涨停: {overview.limit_up_count} 家 | 跌停: {overview.limit_down_count} 家
{turnover_line}
{self._build_signal_block(overview)}"""

            if self.profile.has_sector_rankings:
                sector_block = f"""## 板块表现
行业领涨: {top_sectors_text if top_sectors_text else "暂无数据"}
行业领跌: {bottom_sectors_text if bottom_sectors_text else "暂无数据"}
概念领涨: {top_concepts_text if top_concepts_text else "暂无数据"}
概念领跌: {bottom_concepts_text if bottom_concepts_text else "暂无数据"}"""

            data_limit_lines = self._tw_index_coverage_lines(overview)
            if not self.profile.has_market_stats:
                data_limit_lines.append("- 该市场暂无涨跌家数、涨跌停、成交额汇总、参与度或资金流信号。")
            if not self.profile.has_sector_rankings:
                data_limit_lines.append("- 该市场暂无行业板块/概念题材涨跌榜。")
            if data_limit_lines:
                data_limits_block = "## 数据边界\n" + "\n".join(data_limit_lines)

        data_no_indices_hint = (
            "注意：由于行情数据获取失败，请主要根据【市场新闻】进行定性分析和总结，不要编造具体的指数点位。"
            if not indices_text
            else ""
        )
        if review_language == "en":
            data_no_indices_hint = (
                "Note: Market data fetch failed. Rely mainly on [Market News] for qualitative analysis. Do not invent index levels."
                if not indices_text
                else ""
            )
            indices_placeholder = indices_text if indices_text else "No index data (API error)"
            news_placeholder = news_text if news_text else "No relevant news"
            data_boundary_requirement = (
                "- Respect Data Limits: do not invent or over-interpret unsupported breadth, fund-flow, turnover, participation, or sector-ranking data.\n"
                if data_limits_block
                else ""
            )
            market_summary_hint = (
                "2-3 sentences summarizing overall market tone, index moves, and liquidity."
                + (
                    " State whether turnover expanded or contracted versus the prior session."
                    if overview.turnover_change_pct is not None
                    else ""
                )
                + " Keep the tone consistent with the Market Signal."
                if self.profile.has_market_stats
                else "2-3 sentences summarizing overall market tone, index moves, and available news context."
            )
        else:
            indices_placeholder = indices_text if indices_text else "暂无指数数据（接口异常）"
            news_placeholder = news_text if news_text else "暂无相关新闻"
            data_boundary_requirement = (
                "- 严格遵守数据边界：未提供涨跌家数、资金流、成交额汇总或板块榜时，不要编造或过度解读。\n"
                if data_limits_block
                else ""
            )
            market_summary_hint = (
                "2-3句话概括指数、涨跌家数、成交额和情绪温度，明确“强势/偏暖/震荡/偏弱”判断，结论须与【盘面信号】一致"
                + (
                    "；成交额须点明较前一交易日的放量/缩量，并判断属于增量进场还是存量轮动"
                    if overview.turnover_change_pct is not None
                    else ""
                )
                if self.profile.has_market_stats
                else "2-3句话概括指数表现、新闻线索和整体风险状态，不要补写未提供的市场宽度或资金流数据"
            )

        has_news = bool(news_text)
        output_template_sections = self._build_output_template_sections(review_language, has_news=has_news)
        if review_language == "en":
            news_section_requirement = (
                ""
                if has_news
                else "- No news is available today: omit the News Catalysts section entirely instead of writing placeholder text.\n"
            )
        else:
            news_section_requirement = (
                ""
                if has_news
                else "- 今日无可用新闻：不要输出“消息催化”段，也不要写“暂无新闻”之类的占位说明；板块判断只基于盘面结构并注明未经消息验证。\n"
            )
        zh_market_scope_name = self._get_market_scope_name("zh")
        zh_report_title = f"{overview.date} 大盘复盘"
        if self.region in ("jp", "kr", "tw"):
            zh_report_title = f"{overview.date} {zh_market_scope_name}大盘复盘"
        workflow_hint = (
            "报告要像交易员盘后工作台：先给结论，再按数据表、主线、催化、计划展开"
            if self.profile.has_market_stats or self.profile.has_sector_rankings
            else "报告要像交易员盘后工作台：先给结论，再按指数、新闻催化和计划展开"
        )

        if review_language == "en":
            report_title = self._get_review_title(overview.date).removeprefix("## ").strip()
            return f"""You are a professional {self._get_market_scope_name('en')} analyst. Please produce a concise market recap report based on the data below.

[Requirements]
- Output pure Markdown only
- No JSON
- No code blocks
- Use emoji sparingly in headings (at most one per heading)
- The entire fixed shell, headings, guidance, and conclusion must be in {shell_language_label}
{data_boundary_requirement}{news_section_requirement}
---

# Today's Market Data

## Date
{overview.date}

## Major Indices
{indices_placeholder}

{stats_block}

{sector_block}

{data_limits_block}

## Market News
{news_placeholder}

{data_no_indices_hint}

{self._get_strategy_prompt_block()}

---

# Output Template (follow this structure)

## {report_title}

### 1. Market Summary
({market_summary_hint})

### 2. Index Commentary
({self._get_index_hint()}; name who is supporting and who is dragging the market. Reference support/resistance only from the provided prev close and 20-day range, never invent levels.)

{output_template_sections}

---

Output the report content directly, no extra commentary.
"""

        # A 股场景使用中文提示语
        return f"""你是一位专业的{self._get_market_scope_name('zh')}分析师，请根据以下数据生成一份结构化的{self._get_market_scope_name('zh')}大盘复盘报告。

【重要】输出要求：
- 必须输出纯 Markdown 文本格式
- 禁止输出 JSON 格式
- 禁止输出代码块
- emoji 仅在标题处少量使用（每个标题最多1个）
- {workflow_hint}
- 不要重复列出已由系统注入的表格数据；正文负责解释表格背后的含义
{data_boundary_requirement}{news_section_requirement}

---

# 今日市场数据

## 日期
{overview.date}

## 主要指数
{indices_placeholder}

{stats_block}

{sector_block}

{data_limits_block}

## 市场新闻
{news_placeholder}

{data_no_indices_hint}

{self._get_strategy_prompt_block()}

---

# 输出格式模板（请严格按此格式输出）

## {zh_report_title}

> 一句话给出今日市场状态、核心矛盾和明日优先观察方向。

### 一、盘面总览
（{market_summary_hint}）

### 二、指数结构
（{self._get_index_hint()}，说明谁在护盘、谁在拖累；支撑/压力只引用已提供的前收盘与20日区间，未提供时只讲相对强弱，不要编造点位）

{output_template_sections}

---

请直接输出复盘报告内容，不要输出其他说明文字。
"""
    
    def _generate_template_review(self, overview: MarketOverview, news: List) -> str:
        """使用模板生成复盘报告（无大模型时的备选方案）"""
        template_language = self._get_template_review_language()
        mood_code = self.profile.mood_index_code
        # 根据 mood_index_code 查找对应指数
        # cn: mood_code="000001"，idx.code 可能为 "sh000001"（以 mood_code 结尾）
        # us: mood_code="SPX"，idx.code 直接为 "SPX"
        mood_index = next(
            (
                idx
                for idx in overview.indices
                if idx.code == mood_code or idx.code.endswith(mood_code)
            ),
            None,
        )
        if mood_index:
            if mood_index.change_pct > 1:
                market_mood = self._get_market_mood_text("strong_up", template_language)
            elif mood_index.change_pct > 0:
                market_mood = self._get_market_mood_text("mild_up", template_language)
            elif mood_index.change_pct > -1:
                market_mood = self._get_market_mood_text("mild_down", template_language)
            else:
                market_mood = self._get_market_mood_text("strong_down", template_language)
        elif self.region == "tw":
            market_mood = "insufficient index data" if template_language == "en" else "指数数据不足"
        else:
            market_mood = self._get_market_mood_text("range", template_language)
        
        # 指数行情（简洁格式）
        indices_text = ""
        for idx in overview.indices[:4]:
            marker = self._get_index_change_arrow(idx.change_pct)
            indices_text += f"- **{idx.name}**: {idx.current:.2f} ({marker} {idx.change_pct:+.2f}%)\n"
        
        # 板块信息
        separator = ", " if template_language == "en" else "、"
        top_text = separator.join([s['name'] for s in overview.top_sectors[:3]])
        bottom_text = separator.join([s['name'] for s in overview.bottom_sectors[:3]])
        top_concept_text = separator.join([s['name'] for s in overview.top_concepts[:3]])
        bottom_concept_text = separator.join([s['name'] for s in overview.bottom_concepts[:3]])

        if template_language == "en":
            en_sections: List[str] = []
            en_section_number = 3

            def add_en_section(title: str, body: str) -> None:
                nonlocal en_section_number
                en_sections.append(f"### {en_section_number}. {title}\n{body.strip()}\n")
                en_section_number += 1

            if self._supports_market_light() or self.profile.has_market_stats:
                stats_block = self._build_stats_block(overview)
                if stats_block:
                    add_en_section("Breadth & Liquidity", stats_block)
            if self.profile.has_sector_rankings and (top_text or bottom_text or top_concept_text or bottom_concept_text):
                add_en_section(
                    "Sector / Theme Highlights",
                    "\n".join([
                        f"- **Industry Leaders**: {top_text or 'N/A'}",
                        f"- **Industry Laggards**: {bottom_text or 'N/A'}",
                        f"- **Concept Leaders**: {top_concept_text or 'N/A'}",
                        f"- **Concept Laggards**: {bottom_concept_text or 'N/A'}",
                    ]),
                )
            news_block = self._build_news_block(news) if self.profile.has_sector_rankings else ""
            if news_block:
                add_en_section("News Catalysts", news_block)
            add_en_section(
                "Risk Alerts",
                "Market conditions can change quickly. The data above is for reference only and does not constitute investment advice.",
            )
            strategy_body = "\n".join(
                self._get_strategy_markdown_block(template_language).splitlines()[1:]
            ).strip()
            add_en_section("Strategy Framework", strategy_body)
            market_names = {
                "us": "US Market Recap",
                "hk": "HK Market Recap",
                "jp": "Japan Market Recap",
                "kr": "Korea Market Recap",
                "tw": "Taiwan Market Recap",
            }
            market_name = market_names.get(self.region, "A-share Market Recap")
            report = f"""## {overview.date} {market_name}

### 1. Market Summary
Today's {self._get_market_scope_name(template_language)} showed **{market_mood}**.

### 2. Major Indices
{indices_text or "- No index data available"}
{chr(10).join(en_sections)}
---
*Review Time: {datetime.now().strftime('%H:%M')}*
"""
            return report

        market_labels = {"cn": "A股", "us": "美股", "hk": "港股", "jp": "日股", "kr": "韩股", "tw": "台股"}
        market_label = market_labels.get(self.region, "A股")
        dashboard_block = (
            self._build_stats_block(overview)
            if self._supports_market_light() or self.profile.has_market_stats
            else ""
        )
        indices_block = self._build_indices_block(overview)
        sector_block = self._build_sector_block(overview) if self.profile.has_sector_rankings else ""
        news_block = self._build_news_block(news) if self.profile.has_sector_rankings else ""
        summary_focus = (
            "指数承接、成交额变化和板块持续性"
            if self.profile.has_market_stats and self.profile.has_sector_rankings
            else "指数承接、消息催化和整体风险状态"
        )
        market_summary_block = (
            dashboard_block
            if dashboard_block
            else (
                "暂无市场宽度数据。"
                if self.profile.has_market_stats
                else "- 当前以主要指数与可用新闻线索评估整体风险状态。"
            )
        )
        if self._supports_market_light():
            snapshot = self.build_market_light_snapshot(overview)
            conclusion_line = (
                f"- 结论：{snapshot['label']}（盘面信号 {snapshot['score']}/100），"
                f"参考仓位区间 {self._build_position_range(overview)}；{snapshot['guidance']}"
            )
        else:
            conclusion_line = f"- 结论：今日整体呈现**{market_mood}**态势，优先观察{summary_focus}。"

        # 与 LLM 骨架一致：三板块主线（有榜单时）→ 四消息催化（有新闻时）→ 明日交易计划（含主要风险）
        numerals = ["三", "四", "五", "六"]
        section_index = 0

        def next_heading(title: str) -> str:
            nonlocal section_index
            heading = f"### {numerals[section_index]}、{title}"
            section_index += 1
            return heading

        sector_section = (
            f"\n{next_heading('板块主线')}\n{sector_block or '- 暂无板块涨跌榜数据。'}\n"
            if self.profile.has_sector_rankings
            else ""
        )
        news_section = f"\n{next_heading('消息催化')}\n{news_block}\n" if news_block else ""
        strategy_body = "\n".join(self._get_strategy_markdown_block(template_language).splitlines()[1:]).strip()
        plan_section = (
            f"\n{next_heading('明日交易计划')}\n"
            f"{strategy_body}\n"
            f"{conclusion_line}\n"
            "- 主要风险：市场有风险，投资需谨慎。以上数据仅供参考，不构成投资建议。\n"
        )
        return f"""{self._get_review_title(overview.date)}

> 今日{market_label}市场整体呈现**{market_mood}**态势，优先观察{summary_focus}。

### 一、盘面总览
{market_summary_block}

### 二、指数结构
{indices_block or indices_text or "暂无指数数据。"}
{sector_section}
{news_section}
{plan_section}
---
*复盘时间: {datetime.now().strftime('%H:%M')}*
"""
    
    def _run_daily_review_parts(self) -> MarketLightReviewResult:
        """Run market review once and keep report/snapshot on the same overview."""
        logger.info("========== Starting Market Review Analysis ==========")

        # 1. 获取市场概览
        overview = self.get_market_overview()

        # 2. 搜索市场新闻
        news = self.search_market_news()
        news = self._merge_persisted_market_intelligence(news)

        # 3. 生成复盘报告
        report = self.generate_market_review(overview, news)
        snapshot = self.build_market_light_snapshot(overview) if self._supports_market_light() else None
        structured_payload = self.build_market_review_payload(
            overview,
            news,
            report,
            snapshot,
        )

        logger.info("========== Market Review Analysis Complete ==========")

        return MarketLightReviewResult(
            overview=overview,
            report=report,
            market_light_snapshot=snapshot,
            structured_payload=structured_payload,
        )

    def _merge_persisted_market_intelligence(self, news: List) -> List:
        """Merge local persisted market intelligence and search news with bounded prompt/payload slot preservation."""
        search_news = list(news or [])
        merged_local = []
        seen_urls = {
            self._get_news_field(item, "url")
            for item in search_news
            if self._get_news_field(item, "url")
        }
        try:
            service = IntelligenceService(config=self.config)
            service.refresh_auto_sources()
            payload = service.list_items(
                scope_type="market",
                market=self.region,
                published_days=max(1, int(self.config.get_effective_news_window_days() or 1)),
                page=1,
                page_size=6,
            )
            for item in payload.get("items", []):
                if not isinstance(item, dict):
                    continue
                url = str(item.get("url") or "")
                if url and url in seen_urls:
                    continue
                seen_urls.add(url)
                merged_local.append({
                    "title": item.get("title") or "未命名资讯",
                    "snippet": item.get("summary") or "",
                    "source": item.get("source") or item.get("source_name") or "local-intel",
                    "published_date": item.get("published_at") or "",
                    "url": "" if url.startswith("no-url:intel:") else url,
                })
        except Exception as exc:
            logger.debug("[Market] %s action=load_local_intelligence status=failed error=%s", self._log_context(), exc)
        merged_news = []
        merged_local_index = 0
        merged_search_index = 0
        while merged_local_index < len(merged_local) or merged_search_index < len(search_news):
            if merged_local_index < len(merged_local):
                merged_news.append(merged_local[merged_local_index])
                merged_local_index += 1
            if merged_search_index < len(search_news):
                merged_news.append(search_news[merged_search_index])
                merged_search_index += 1
        return merged_news

    def run_daily_review(self) -> str:
        """
        执行每日大盘复盘流程

        Returns:
            复盘报告文本
        """
        return self.run_daily_review_with_snapshot().report

    def run_daily_review_with_snapshot(self) -> MarketLightReviewResult:
        """Run daily review and return the report plus its structured Market Light snapshot."""
        return self._run_daily_review_parts()


# 测试入口
if __name__ == "__main__":
    import sys
    sys.path.insert(0, '.')
    
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s | %(levelname)-8s | %(name)-20s | %(message)s',
    )
    
    analyzer = MarketAnalyzer()
    
    # 测试获取市场概览
    overview = analyzer.get_market_overview()
    print(f"\n=== 市场概览 ===")
    print(f"日期: {overview.date}")
    print(f"指数数量: {len(overview.indices)}")
    for idx in overview.indices:
        print(f"  {idx.name}: {idx.current:.2f} ({idx.change_pct:+.2f}%)")
    print(f"上涨: {overview.up_count} | 下跌: {overview.down_count}")
    print(f"成交额: {overview.total_amount:.0f}亿")
    
    # 测试生成模板报告
    report = analyzer._generate_template_review(overview, [])
    print(f"\n=== 复盘报告 ===")
    print(report)
