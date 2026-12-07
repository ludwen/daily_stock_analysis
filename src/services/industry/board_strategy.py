# -*- coding: utf-8 -*-
"""Board-anchored screening strategies for the strategy centre.

Design rationale
----------------
A board strategy answers two independent questions, and conflating them is the
usual failure mode:

1. **Is the board worth touching?** Needs its phase (rising / igniting /
   ebbing / freezing), breadth, money activity and multi-period position.
2. **Is this stock the right exposure?** Needs the same facts at stock level
   plus an explicit entry-risk judgement: chasing a stock already up 8% with a
   6% intraday amplitude is a different trade from buying a pullback.

So every candidate carries:

- ``signals``: numeric facts (open deviation, amplitude, close position,
  turnover/amount relative to the board median).
- ``verdict``: ``chase`` / ``dip`` / ``breakout`` / ``avoid`` derived from
  those numbers by :func:`board_metrics.judge_chase_risk`, never hand-assigned.

Each strategy then accepts only the verdicts matching its own thesis, which
makes "适合追高还是低吸" an explicit, testable decision instead of a vibe.

Performance contract
--------------------
Every network call happens through an injected loader and every loader is
called **once per run**, with the full candidate code list:

- board snapshots arrive pre-fetched (``boards``),
- board daily bars arrive pre-fetched (``board_series``),
- stock quotes come from one ``quote_loader(codes)`` call,
- stock daily bars are optional (``stock_series``) and used only for the
  trend block of the returned picks.

``MAX_STOCKS`` caps the candidate universe; boards are ordered by turnover so
the budget is spent on the boards that carry the most signal.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from src.services.industry.board_metrics import (
    BEST_ENTRY_LABELS,
    CHASE_RISK_LABELS,
    PHASE_LABELS,
    compute_board_metrics,
    compute_stock_activity,
    compute_stock_trend,
    judge_chase_risk,
)

logger = logging.getLogger(__name__)

MAX_STOCKS = 400
MAX_REJECTED_SAMPLES = 5
DEFAULT_LIMIT = 6
# How many qualifying boards one run actually scans. The board gate can match
# 180+ boards, but each board costs a slice of the quote budget and the channel
# rate limiter makes every extra 50 codes cost seconds, so the scan is limited to
# the strongest boards. Ranking is per-strategy (see ``_board_priority``) so the
# cut keeps the boards the strategy actually wants; the truncation is reported.
# Boards actually scanned per run, in priority order. Each one costs a clist
# call to pull its members' quotes, so this bounds the run's latency. Twelve
# covers the boards a single strategy can realistically surface candidates from;
# a larger pool mostly adds requests without changing the pick list. Boards
# beyond the cap are reported as ``boards_truncated`` rather than silently
# dropped.
MAX_BOARDS_PER_RUN = 12
# Per-board constituent quota. One 134-name board would otherwise eat half the
# budget, so each board contributes at most this many candidates (ordered as the
# snapshot lists them, i.e. by float-cap weight on most feeds).
MAX_STOCKS_PER_BOARD = 60

STRATEGY_IDS = ("hot_board_momentum", "ignition_dip", "ebb_rebound", "capital_rotation")

# --- per-strategy thresholds ------------------------------------------------
MOMENTUM_CHANGE_MIN = 2.0
MOMENTUM_PREMIUM_MAX = 4.0
DIP_ACTIVITY_MIN = 50.0
ROTATION_BREADTH_MIN = 0.5

DEGRADED_BOARD_HISTORY = "board_history_unavailable"
DEGRADED_BUDGET = "stock_budget_trimmed"
DEGRADED_QUOTES = "quote_unavailable"
DEGRADED_QUOTE_TIMEOUT = "quote_timeout"
DEGRADED_CONSTITUENTS = "constituents_unavailable"
DEGRADED_BOARDS_TRUNCATED = "boards_truncated"
DEGRADED_BOARD_TRUNCATED = "board_constituents_trimmed"

REJECT_CHASE = "chase"
REJECT_AVOID = "avoid"
REJECT_OTHER = "other"


class StrategySpec:
    """Declarative definition of one board strategy."""

    __slots__ = (
        "id",
        "name",
        "description",
        "plain_summary",
        "board_gate",
        "stock_gate",
        "risk_note",
        "icon",
        "phases",
    )

    def __init__(
        self,
        *,
        id: str,
        name: str,
        description: str,
        plain_summary: str,
        board_gate: str,
        stock_gate: str,
        risk_note: str,
        icon: str,
        phases: Tuple[str, ...],
    ) -> None:
        self.id = id
        self.name = name
        self.description = description
        self.plain_summary = plain_summary
        self.board_gate = board_gate
        self.stock_gate = stock_gate
        self.risk_note = risk_note
        self.icon = icon
        self.phases = phases

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "plain_summary": self.plain_summary,
            "board_gate": self.board_gate,
            "stock_gate": self.stock_gate,
            "risk_note": self.risk_note,
            "icon": self.icon,
        }


STRATEGIES: Dict[str, StrategySpec] = {
    "hot_board_momentum": StrategySpec(
        id="hot_board_momentum",
        name="主升追击",
        description="板块处于主升阶段，只买放量突破且追高溢价可控的个股。",
        plain_summary=(
            "找已经连涨、今天还在涨、多数成分股一起涨的板块（主升段），"
            "再挑板块里今天涨过 2%、收在日内高位并且是放量突破的股票。"
            "如果这只股票距离开盘已经涨了几个点、现在买等于帮别人抬轿，就直接放弃。"
        ),
        board_gate="板块阶段=主升（5日涨幅>=3%、今日上涨、上涨家数占比>=55%）",
        stock_gate="个股涨幅>=2%、形态=放量突破、追高风险!=高、预估追高溢价<4%",
        risk_note=(
            "主升段随时可能结束。买入后跌破当日均价或板块转跌应立即减仓，"
            "不要因为此前涨幅大而加仓。"
        ),
        icon="flame",
        phases=("rising",),
    ),
    "ignition_dip": StrategySpec(
        id="ignition_dip",
        name="启动低吸",
        description="板块刚启动放量，回踩买入还没拉升的活跃个股。",
        plain_summary=(
            "找今天突然放量上攻、但过去几天还没怎么涨的板块（启动段），"
            "在里面挑今天涨幅不大（低吸形态）但换手和资金明显比同行活跃的股票。"
            "核心是「不等涨停、回踩买」，赚的是启动之后的第二波。"
        ),
        board_gate="板块阶段=启动（今日涨幅>=1.5%、5日涨幅<3%、上涨家数占比>=55%、成交额高于5日均额）",
        stock_gate="个股形态=低吸 且 资金活跃度评分>=50",
        risk_note="启动可能是假突破。若次日板块缩量回落，说明资金没有接力，应及时退出。",
        icon="rocket",
        phases=("igniting",),
    ),
    "ebb_rebound": StrategySpec(
        id="ebb_rebound",
        name="退潮错杀",
        description="板块退潮下跌，只做逆势抗跌且成交活跃的个股低吸。",
        plain_summary=(
            "板块前几天涨多了、今天开始回落（退潮段），"
            "这时挑板块里还能逆势上涨、成交额超过板块中位数的股票，说明有资金单独承接。"
            "只做低吸不做追高：已经大幅拉升的一律不要。"
        ),
        board_gate="板块阶段=退潮（5日涨幅>=3% 但今日下跌）",
        stock_gate="个股逆势上涨 且 成交额>=板块中位数 且 形态非追高/回避",
        risk_note="退潮中的逆势上涨常常是最后一波拉高出货。仓位要小，跌破买入价 3% 果断止损。",
        icon="life-buoy",
        phases=("ebbing",),
    ),
    "capital_rotation": StrategySpec(
        id="capital_rotation",
        name="资金轮动",
        description="板块主力资金净流入且普涨，按个股主力净流入占比排序取前列。",
        plain_summary=(
            "找今天主力资金净流入、并且多数成分股上涨的板块，"
            "再按「主力净流入占成交额比例」从高到低挑股票。"
            "这条策略不看板块处于哪个阶段，只看钱是不是真的在流进这个板块。"
        ),
        board_gate="板块主力净流入>0 且 上涨家数占比>=50%",
        stock_gate="按个股主力净流入占成交比例降序取前 N 只；无主力数据时按资金活跃度排序",
        risk_note="资金流数据来自盘口估算，尾盘可能出现反向砸盘。建议收盘前复核一次资金流向。",
        icon="repeat",
        phases=(),
    ),
}


def list_strategies() -> List[Dict[str, Any]]:
    """Metadata for the strategy centre UI (stable order)."""
    return [STRATEGIES[spec_id].to_dict() for spec_id in STRATEGY_IDS]


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------


def _num(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, str):
            value = value.strip()
            if value in ("", "-", "--"):
                return None
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return None if parsed != parsed else parsed


def _clamp(value: float, lower: float = 0.0, upper: float = 100.0) -> float:
    return max(lower, min(upper, value))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _today() -> str:
    return date.today().isoformat()


def _board_token(board: Dict[str, Any]) -> str:
    """Key used to look up constituents: BK code first, name as fallback."""
    return str(board.get("bk_code") or board.get("name") or "").strip()


def _board_amount(board: Dict[str, Any]) -> float:
    amount = _num(board.get("amount"))
    if amount is None:
        amount_yi = _num(board.get("amount_yi"))
        amount = amount_yi * 1e8 if amount_yi is not None else 0.0
    return amount or 0.0


def _median(values: Sequence[Optional[float]]) -> Optional[float]:
    usable = sorted(item for item in values if item is not None)
    if not usable:
        return None
    middle = len(usable) // 2
    if len(usable) % 2:
        return usable[middle]
    return (usable[middle - 1] + usable[middle]) / 2.0


def _stock_signals(quote: Dict[str, Any]) -> Dict[str, Any]:
    """Intraday facts behind a verdict, exposed to the UI as ``signals``."""
    price = _num(quote.get("price"))
    open_price = _num(quote.get("open_price"))
    high = _num(quote.get("high"))
    low = _num(quote.get("low"))
    open_deviation = None
    if price is not None and open_price and open_price > 0:
        open_deviation = round((price - open_price) / open_price * 100, 2)
    amplitude = _num(quote.get("amplitude"))
    if amplitude is None and high is not None and low is not None and price:
        amplitude = round((high - low) / price * 100, 2)
    close_position = None
    if high is not None and low is not None and price is not None and high > low:
        close_position = round((price - low) / (high - low), 4)
    return {
        "open_deviation": open_deviation,
        "amplitude": round(amplitude, 2) if amplitude is not None else None,
        "close_position": close_position,
    }


def _prepare_boards(
    boards: List[Dict[str, Any]],
    board_series: Optional[Dict[str, Any]],
    degraded: List[str],
) -> List[Dict[str, Any]]:
    """Attach multi-period metrics and a phase to every board snapshot row.

    ``board_series`` is the payload of ``fetch_board_daily_batch``; when it is
    missing or empty every phase collapses to ``neutral`` and history-driven
    strategies simply match no board, which is the honest failure mode.
    """
    series = dict((board_series or {}).get("series") or {})
    summaries = dict((board_series or {}).get("summaries") or {})
    if not series and not summaries:
        _append_once(degraded, DEGRADED_BOARD_HISTORY)

    prepared: List[Dict[str, Any]] = []
    for board in boards or []:
        if not isinstance(board, dict):
            continue
        bk_code = str(board.get("bk_code") or "").strip().upper()
        bars = series.get(bk_code) or []
        summary = summaries.get(bk_code)
        metrics = compute_board_metrics(board, bars, history_summary=summary)
        merged = dict(board)
        merged.update(metrics)
        # Constituents may be injected by the caller to avoid a second lookup.
        merged["_bars"] = bars
        prepared.append(merged)

    prepared.sort(key=lambda item: -_board_amount(item))
    return prepared


def _board_passes(spec_id: str, board: Dict[str, Any]) -> bool:
    spec = STRATEGIES[spec_id]
    if spec.phases:
        return str(board.get("phase") or "neutral") in spec.phases
    # capital_rotation: money actually flowing in, with broad participation.
    inflow = _num(board.get("main_net_inflow"))
    breadth = _num(board.get("breadth"))
    return inflow is not None and inflow > 0 and breadth is not None and breadth >= ROTATION_BREADTH_MIN


def _board_priority(spec_id: str, board: Dict[str, Any]) -> float:
    """Ranking score for *which matching boards to scan first*.

    Higher is better. Each strategy wants a different kind of board, so the
    ordering is per-strategy instead of one global sort:

    - momentum: today's gain, then 5-day momentum, then turnover.
    - ignition: today's gain on expanding turnover (the definition of a start).
    - ebb: the board that fell the most on the day (most likely to be
      oversold), then its 5-day gain.
    - rotation: main net inflow, then breadth.
    """
    change = _num(board.get("change_pct")) or 0.0
    chg_5d = _num(board.get("chg_5d")) or 0.0
    breadth = _num(board.get("breadth")) or 0.0
    inflow = _num(board.get("main_net_inflow")) or 0.0
    amount_ratio = _num(board.get("amount_ratio_5d")) or 1.0
    turnover = _num(board.get("amount")) or 0.0

    if spec_id == "hot_board_momentum":
        return change * 3.0 + chg_5d * 0.8 + breadth * 10.0
    if spec_id == "ignition_dip":
        return change * 4.0 + min(amount_ratio, 3.0) * 10.0 + breadth * 8.0
    if spec_id == "ebb_rebound":
        return -change * 4.0 + chg_5d * 0.5 + breadth * 4.0
    # capital_rotation
    return inflow / 1e8 * 1.5 + breadth * 10.0 + change * 2.0 + (turnover / 1e9) * 0.2


def _select_boards(
    spec_id: str,
    prepared: List[Dict[str, Any]],
    degraded: List[str],
) -> List[Dict[str, Any]]:
    """Matching boards in priority order, capped at ``MAX_BOARDS_PER_RUN``."""
    matched = [board for board in prepared if _board_passes(spec_id, board)]
    matched.sort(key=lambda board: -_board_priority(spec_id, board))
    if len(matched) > MAX_BOARDS_PER_RUN:
        _append_once(degraded, DEGRADED_BOARDS_TRUNCATED)
        return matched[:MAX_BOARDS_PER_RUN]
    return matched


def _reject_bucket(chase_risk: str, best_entry: str) -> str:
    if chase_risk == "high":
        return REJECT_CHASE
    if best_entry == "avoid":
        return REJECT_AVOID
    return REJECT_OTHER


class _Rejected:
    """Accumulates rejected samples per verdict bucket, capped per bucket."""

    def __init__(self) -> None:
        self._counts: Dict[str, int] = {}
        self._samples: Dict[str, List[Dict[str, str]]] = {}

    def add(self, bucket: str, code: str, name: str, reason: str) -> None:
        self._counts[bucket] = self._counts.get(bucket, 0) + 1
        samples = self._samples.setdefault(bucket, [])
        if len(samples) < MAX_REJECTED_SAMPLES:
            samples.append({"code": code, "name": name, "reason": reason})

    def to_dict(self) -> Dict[str, Any]:
        return {
            bucket: {"count": count, "samples": list(self._samples.get(bucket, []))}
            for bucket, count in self._counts.items()
        }


def _pick_score(
    spec_id: str,
    board: Dict[str, Any],
    quote: Dict[str, Any],
    activity: Dict[str, Any],
    chase: Dict[str, Any],
    trend: Dict[str, Any],
) -> float:
    """Composite 0-100 score used to rank inside one strategy.

    Deliberately simple and monotonic: board strength + stock activity +
    trend confirmation - chase penalty. Weights differ per strategy because a
    momentum trade cares about strength while a dip trade cares about activity.
    """
    change = _num(quote.get("change_pct")) or 0.0
    board_change = _num(board.get("change_pct")) or 0.0
    inflow_pct = _num(activity.get("main_inflow_pct")) or 0.0
    activity_score = _num(activity.get("activity_score")) or 0.0
    chase_penalty = {"low": 0.0, "medium": 12.0, "high": 30.0}.get(str(chase.get("chase_risk")), 12.0)
    chg_5d = _num(board.get("chg_5d")) or 0.0
    trend_5d = _num(trend.get("chg_5d")) or 0.0

    if spec_id == "hot_board_momentum":
        raw = 30.0 + _clamp(board_change, -5, 8) * 3.0 + _clamp(chg_5d, -10, 20) * 0.8
        raw += activity_score * 0.25 + _clamp(inflow_pct, -5, 15) * 1.2 + _clamp(trend_5d, -10, 20) * 0.3
    elif spec_id == "ignition_dip":
        raw = 35.0 + activity_score * 0.35 + _clamp(board_change, 0, 6) * 3.0
        raw += _clamp(inflow_pct, -5, 15) * 1.0 - abs(change) * 1.5
    elif spec_id == "ebb_rebound":
        raw = 30.0 + _clamp(change, 0, 8) * 4.0 + activity_score * 0.3
        raw += _clamp(inflow_pct, -5, 15) * 1.0 - abs(_clamp(chg_5d, -10, 30)) * 0.4
    else:  # capital_rotation
        raw = 30.0 + _clamp(inflow_pct, -5, 20) * 2.5 + activity_score * 0.35
        raw += _clamp(board_change, -5, 8) * 1.5
    return round(_clamp(raw - chase_penalty), 2)


def _explain(
    spec_id: str,
    board: Dict[str, Any],
    quote: Dict[str, Any],
    activity: Dict[str, Any],
    chase: Dict[str, Any],
) -> str:
    """One-sentence, plain-Chinese conclusion shown first in the UI card.

    Example: ``白酒Ⅲ 5日涨 4.2%、今日涨 2.1%、上涨家数 16/20；
    该股今日涨 0.8%、较开盘 +0.8%，属回踩可低吸形态，主力净流入占成交 6.3%。``
    """
    del spec_id
    board_name = str(board.get("name") or "")
    board_change = _num(board.get("change_pct"))
    chg_5d = _num(board.get("chg_5d"))
    breadth = _num(board.get("breadth"))
    rise = _num(board.get("rise_count"))
    fall = _num(board.get("fall_count"))
    change = _num(quote.get("change_pct"))
    price = _num(quote.get("price"))
    open_price = _num(quote.get("open_price"))
    inflow_pct = _num(activity.get("main_inflow_pct"))
    turnover_ratio = _num(activity.get("turnover_ratio_to_board"))

    board_bits: List[str] = [board_name]
    if chg_5d is not None:
        board_bits.append(f"5日涨 {chg_5d:.1f}%")
    if board_change is not None:
        board_bits.append(f"今日涨 {board_change:.1f}%")
    if rise is not None and fall is not None:
        board_bits.append(f"上涨家数 {int(rise)}/{int(rise + fall)}")
    elif breadth is not None:
        board_bits.append(f"上涨家数占比 {breadth:.0%}")

    stock_bits: List[str] = []
    if change is not None:
        stock_bits.append(f"该股今日涨 {change:.1f}%")
    if price is not None and open_price and open_price > 0:
        stock_bits.append(f"较开盘 {(price - open_price) / open_price * 100:+.1f}%")

    entry_label = BEST_ENTRY_LABELS.get(str(chase.get("best_entry")), "")
    if entry_label == "低吸":
        stock_bits.append("属回踩可低吸形态")
    elif entry_label == "突破":
        stock_bits.append("属放量突破形态")
    elif entry_label == "追高":
        stock_bits.append("已属追高，需谨慎")
    elif entry_label == "回避":
        stock_bits.append("形态风险偏高")

    if inflow_pct is not None:
        stock_bits.append(f"主力净流入占成交 {inflow_pct:.1f}%")
    elif turnover_ratio is not None:
        stock_bits.append(f"换手是板块中位数的 {turnover_ratio:.1f} 倍")

    head = "、".join(bit for bit in board_bits if bit)
    tail = "，".join(bit for bit in stock_bits if bit)
    if head and tail:
        return f"{head}；{tail}。"
    return f"{head or tail}。"


def _phase_label(board: Dict[str, Any]) -> str:
    phase = str(board.get("phase") or "neutral")
    return str(board.get("phase_label") or PHASE_LABELS.get(phase, phase))


def _append_once(items: List[str], value: str) -> None:
    if value not in items:
        items.append(value)


def _dedupe(values: Sequence[str]) -> List[str]:
    seen: Dict[str, None] = {}
    for value in values:
        seen.setdefault(value, None)
    return list(seen.keys())


def _find_board(boards: Sequence[Dict[str, Any]], bk_code: str) -> Dict[str, Any]:
    for board in boards:
        if str(board.get("bk_code") or "") == str(bk_code or ""):
            return board
    return {}


def _reject_reason(
    spec_id: str,
    chase: Dict[str, Any],
    activity: Dict[str, Any],
    verdict: str,
) -> str:
    reasons = chase.get("chase_reasons") or []
    if reasons:
        return str(reasons[0])
    if verdict == "chase":
        return "形态属于追高，与策略要求的买点不符"
    if verdict == "avoid":
        return "形态风险偏高，策略不参与"
    if spec_id == "hot_board_momentum":
        return "未满足放量突破条件"
    if spec_id == "ignition_dip":
        score = _num(activity.get("activity_score"))
        return f"资金活跃度 {score:.0f} 未达 50" if score is not None else "资金活跃度数据不足"
    if spec_id == "ebb_rebound":
        return "成交额低于板块中位数，缺乏承接"
    return "主力净流入占比不足"


def _stock_passes(
    spec_id: str,
    quote: Dict[str, Any],
    activity: Dict[str, Any],
    chase: Dict[str, Any],
    verdict: str,
    board_amount_median: Optional[float],
) -> bool:
    change = _num(quote.get("change_pct"))
    chase_risk = str(chase.get("chase_risk") or "")
    premium = _num(chase.get("estimated_premium_pct"))
    activity_score = _num(activity.get("activity_score")) or 0.0
    amount = _num(quote.get("amount")) or 0.0

    if spec_id == "hot_board_momentum":
        if change is None or change < MOMENTUM_CHANGE_MIN:
            return False
        if chase_risk == "high":
            return False
        if premium is not None and premium >= MOMENTUM_PREMIUM_MAX:
            return False
        return verdict == "breakout"

    if spec_id == "ignition_dip":
        return verdict == "dip" and activity_score >= DIP_ACTIVITY_MIN

    if spec_id == "ebb_rebound":
        if verdict not in ("dip", "breakout"):
            return False
        if change is None or change <= 0:
            return False
        if board_amount_median is not None and amount < board_amount_median:
            return False
        return chase_risk != "high"

    # capital_rotation: positive money inflow, otherwise fall back to activity.
    if chase_risk == "high":
        return False
    inflow_pct = _num(activity.get("main_inflow_pct"))
    if inflow_pct is not None:
        return inflow_pct > 0
    return activity_score >= DIP_ACTIVITY_MIN


# --------------------------------------------------------------------------
# core engine
# --------------------------------------------------------------------------


def _run_core(
    spec_id: str,
    *,
    boards: List[Dict[str, Any]],
    stock_series: Optional[Dict[str, List[Dict[str, Any]]]],
    stock_loader: Callable[[str], List[Dict[str, Any]]],
    quotes: Dict[str, Dict[str, Any]],
    limit: int,
    codes_used: Optional[Sequence[str]] = None,
    degraded: Optional[List[str]] = None,
    boards_matched: Optional[int] = None,
) -> Dict[str, Any]:
    """Score one strategy against already-prepared boards and quotes.

    ``boards`` is the list to *scan* (already filtered and capped by
    :func:`_select_boards`); ``boards_matched`` reports how many boards the gate
    accepted overall, so the UI can say "matched 180, scanned 12" instead of
    hiding the truncation.

    ``quotes`` is pre-fetched by the caller, which is what makes
    :func:`run_all_strategies` share a single quote request.
    """
    spec = STRATEGIES[spec_id]
    degraded = list(degraded or [])
    rejected = _Rejected()
    candidates: List[Dict[str, Any]] = []
    matched = 0
    scanned = 0
    seen_codes: set = set()
    allowed = set(codes_used) if codes_used is not None else None

    for board in boards:
        if not _board_passes(spec_id, board):
            continue
        matched += 1
        stocks = board.get("stocks")
        if not isinstance(stocks, list) or not stocks:
            token = _board_token(board)
            try:
                stocks = stock_loader(token) or []
            except Exception as exc:  # noqa: BLE001 - one board must not fail the run
                logger.warning("constituent load failed for %s: %s", token, exc)
                _append_once(degraded, DEGRADED_CONSTITUENTS)
                continue
        if not stocks:
            _append_once(degraded, DEGRADED_CONSTITUENTS)
            continue

        rows: List[Dict[str, Any]] = []
        for stock in stocks:
            code = str((stock or {}).get("code") or "").strip()
            if not code or (allowed is not None and code not in allowed):
                continue
            quote = quotes.get(code)
            if not quote:
                continue
            merged = dict(quote)
            merged.setdefault("name", (stock or {}).get("name"))
            rows.append({"code": code, "name": str(merged.get("name") or ""), "quote": merged})

        if not rows:
            continue
        # Count distinct stocks, not board-stock pairs: a name can sit in two
        # matching boards and must not inflate the "scanned" figure.
        for row in rows:
            if row["code"] not in seen_codes:
                seen_codes.add(row["code"])
                scanned += 1

        board_turnover_median = _median([_num(item["quote"].get("turnover_rate")) for item in rows])
        board_amount_median = _median([_num(item["quote"].get("amount")) for item in rows])

        for row in rows:
            quote = row["quote"]
            code = row["code"]
            name = row["name"]
            activity = compute_stock_activity(
                quote,
                board_turnover_median=board_turnover_median,
                board_amount_median=board_amount_median,
            )
            chase_input = dict(quote)
            chase_input["board_turnover_median"] = board_turnover_median
            chase = judge_chase_risk(chase_input)
            verdict = str(chase.get("best_entry") or "avoid")

            if not _stock_passes(spec_id, quote, activity, chase, verdict, board_amount_median):
                rejected.add(
                    _reject_bucket(str(chase.get("chase_risk")), verdict),
                    code,
                    name,
                    _reject_reason(spec_id, chase, activity, verdict),
                )
                continue

            trend = compute_stock_trend((stock_series or {}).get(code))
            signals = _stock_signals(quote)
            signals["turnover_ratio_to_board"] = activity.get("turnover_ratio_to_board")
            signals["amount_ratio_to_board"] = activity.get("amount_ratio_to_board")
            signals["chase_score"] = chase.get("chase_score")

            candidates.append(
                {
                    "code": code,
                    "name": name,
                    "board": str(board.get("name") or ""),
                    "board_bk": str(board.get("bk_code") or ""),
                    "board_phase": str(board.get("phase") or "neutral"),
                    "board_phase_label": _phase_label(board),
                    "board_change_pct": _num(board.get("change_pct")),
                    "board_breadth": _num(board.get("breadth")),
                    "board_chg_5d": _num(board.get("chg_5d")),
                    "board_main_net_inflow_yi": _num(board.get("main_net_inflow_yi")),
                    "board_activity_label": str(board.get("activity_label") or ""),
                    "price": _num(quote.get("price")),
                    "change_pct": _num(quote.get("change_pct")),
                    "turnover_rate": _num(quote.get("turnover_rate")),
                    "volume_ratio": _num(quote.get("volume_ratio")),
                    "amount_yi": round((_num(quote.get("amount")) or 0.0) / 1e8, 2),
                    "main_inflow_pct": activity.get("main_inflow_pct"),
                    "activity_score": activity.get("activity_score"),
                    "activity_label": activity.get("activity_label"),
                    "chase_risk": chase.get("chase_risk"),
                    "chase_risk_label": CHASE_RISK_LABELS.get(str(chase.get("chase_risk")), ""),
                    "estimated_premium_pct": chase.get("estimated_premium_pct"),
                    "best_entry": verdict,
                    "best_entry_label": BEST_ENTRY_LABELS.get(verdict, verdict),
                    "trend": trend,
                    "signals": signals,
                    "verdict_reasons": list(chase.get("chase_reasons") or []),
                    "explain": _explain(spec_id, board, quote, activity, chase),
                    "_board": board,
                    "_quote": quote,
                    "_activity": activity,
                    "_chase": chase,
                }
            )

    for item in candidates:
        item["score"] = _pick_score(
            spec_id,
            item["_board"],
            item["_quote"],
            item["_activity"],
            item["_chase"],
            item["trend"],
        )

    candidates.sort(
        key=lambda item: (
            -float(item.get("score") or 0.0),
            -float(_num(item.get("main_inflow_pct")) or 0.0),
            str(item.get("code") or ""),
        )
    )
    picks: List[Dict[str, Any]] = []
    for index, item in enumerate(candidates[: max(1, int(limit))], start=1):
        cleaned = {key: value for key, value in item.items() if not key.startswith("_")}
        cleaned["rank"] = index
        picks.append(cleaned)

    return {
        "ok": True,
        "strategy": spec.to_dict(),
        "boards_scanned": len(boards),
        "boards_matched": matched if boards_matched is None else boards_matched,
        "stocks_scanned": scanned,
        # Full candidate population before the ``limit`` slice. The overview
        # reports this so its count matches what opening the card shows; using
        # len(picks) made the two disagree whenever limits differed.
        "candidate_count": len(candidates),
        "picks": picks,
        "rejected": rejected.to_dict(),
        "degraded": _dedupe(degraded),
        "generated_at": _now_iso(),
    }


# --------------------------------------------------------------------------
# public entry points
# --------------------------------------------------------------------------


def _load_quotes_once(
    quote_loader: Optional[Callable[[List[str]], Dict[str, Dict[str, Any]]]],
    codes: List[str],
    degraded: List[str],
    *,
    deadline_seconds: Optional[float] = None,
    prefetched: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Resolve the quote map for one run.

    ``prefetched`` wins when supplied: the API layer can fetch each selected
    board with a single board-clist request (one call per board, ~0.5s warm),
    which is far cheaper than the symbol-batch feed whose per-channel rate
    limiter costs seconds per 50 codes. ``quote_loader`` stays as the generic
    fallback for tests and other callers.
    """
    if prefetched is not None:
        return prefetched if isinstance(prefetched, dict) else {}
    if not codes or quote_loader is None:
        return {}

    def _fetch() -> Dict[str, Dict[str, Any]]:
        return quote_loader(codes)

    try:
        if deadline_seconds is not None and deadline_seconds > 0:
            from src.services.screening.source_guard import call_with_timeout

            quotes = call_with_timeout(
                _fetch,
                timeout_sec=deadline_seconds,
                label="strategy_quotes",
            )
        else:
            quotes = _fetch()
    except Exception as exc:  # noqa: BLE001 - a quote outage degrades to no picks
        from src.services.screening.source_guard import SourceCallTimeout

        if isinstance(exc, SourceCallTimeout):
            logger.info("strategy quote batch timed out after %.1fs", deadline_seconds or 0.0)
            _append_once(degraded, DEGRADED_QUOTE_TIMEOUT)
        else:
            logger.warning("batch quote load failed for %d codes: %s", len(codes), exc)
            _append_once(degraded, DEGRADED_QUOTES)
        return {}
    if not isinstance(quotes, dict) or not quotes:
        _append_once(degraded, DEGRADED_QUOTES)
        return {}
    return quotes


def _budget_codes(
    ordered_boards: Sequence[Dict[str, Any]],
    stock_loader: Callable[[str], List[Dict[str, Any]]],
    degraded: List[str],
) -> List[str]:
    """Union of candidate codes in board-priority order, bounded twice.

    Two caps, both reported when they bite:

    - per board (``MAX_STOCKS_PER_BOARD``): a 134-name board must not crowd out
      the other boards in the same run;
    - overall (``MAX_STOCKS``): the total candidate universe a single quote
      request may cover.
    """
    ordered: List[str] = []
    seen: Dict[str, None] = {}
    for board in ordered_boards:
        stocks = board.get("stocks")
        if not isinstance(stocks, list) or not stocks:
            try:
                stocks = stock_loader(_board_token(board)) or []
            except Exception as exc:  # noqa: BLE001 - one board must not fail the run
                logger.warning("constituent load failed for %s: %s", board.get("bk_code"), exc)
                _append_once(degraded, DEGRADED_CONSTITUENTS)
                continue
        taken = 0
        for stock in stocks:
            code = str((stock or {}).get("code") or "").strip()
            if not code or code in seen:
                continue
            if taken >= MAX_STOCKS_PER_BOARD:
                _append_once(degraded, DEGRADED_BOARD_TRUNCATED)
                break
            seen.setdefault(code, None)
            ordered.append(code)
            taken += 1
    if len(ordered) > MAX_STOCKS:
        _append_once(degraded, DEGRADED_BUDGET)
        ordered = ordered[:MAX_STOCKS]
    return ordered


def run_strategy(
    spec_id: str,
    *,
    boards: List[Dict[str, Any]],
    board_series: Optional[Dict[str, Any]] = None,
    stock_loader: Callable[[str], List[Dict[str, Any]]],
    quote_loader: Optional[Callable[[List[str]], Dict[str, Dict[str, Any]]]] = None,
    limit: int = DEFAULT_LIMIT,
    stock_series: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    quote_deadline_seconds: Optional[float] = None,
    prefetched_quotes: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Run one strategy end to end with exactly one quote request.

    ``boards`` are the board snapshot rows (already cached by the caller),
    ``board_series`` the ``fetch_board_daily_batch`` payload, ``stock_loader``
    resolves a board's constituents (no network). Quotes come either from
    ``prefetched_quotes`` (the API layer's per-board clist fetch) or from one
    ``quote_loader(codes)`` call. ``stock_series`` is optional; when absent the
    ``trend`` block of every pick is ``None``-filled instead of fabricated.
    """
    if spec_id not in STRATEGIES:
        return {
            "ok": False,
            "error": f"unknown strategy: {spec_id}",
            "picks": [],
            "rejected": {},
            "degraded": [],
        }

    degraded: List[str] = []
    prepared = _prepare_boards(boards, board_series, degraded)
    matched_total = sum(1 for board in prepared if _board_passes(spec_id, board))
    selected = _select_boards(spec_id, prepared, degraded)
    codes = _budget_codes(selected, stock_loader, degraded)
    quotes = _load_quotes_once(
        quote_loader,
        codes,
        degraded,
        deadline_seconds=quote_deadline_seconds,
        prefetched=prefetched_quotes,
    )

    result = _run_core(
        spec_id,
        boards=selected,
        stock_series=stock_series,
        stock_loader=stock_loader,
        quotes=quotes,
        limit=limit,
        degraded=degraded,
        boards_matched=matched_total,
    )
    result["as_of"] = str((board_series or {}).get("as_of") or _today())
    result["boards_total"] = len(prepared)
    return result


def run_all_strategies(
    *,
    boards: List[Dict[str, Any]],
    board_series: Optional[Dict[str, Any]] = None,
    stock_loader: Callable[[str], List[Dict[str, Any]]],
    quote_loader: Optional[Callable[[List[str]], Dict[str, Dict[str, Any]]]] = None,
    limit: int = DEFAULT_LIMIT,
    stock_series: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    quote_deadline_seconds: Optional[float] = None,
    prefetched_quotes: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Run every strategy over one shared snapshot, history and quote batch.

    Quotes are resolved **once** (either ``prefetched_quotes`` or a single
    ``quote_loader`` call) and every strategy filters that dict locally. That is
    the whole point of this entry point: the overview page must not trigger four
    separate quote requests.
    """
    degraded: List[str] = []
    prepared = _prepare_boards(boards, board_series, degraded)

    # Each strategy scans only its own top boards, but the union is used once
    # for quotes so the whole overview costs a single request.
    selected_per_strategy: Dict[str, List[Dict[str, Any]]] = {}
    matched_totals: Dict[str, int] = {}
    union_boards: List[Dict[str, Any]] = []
    seen_boards: Dict[int, None] = {}
    for spec_id in STRATEGY_IDS:
        matched_totals[spec_id] = sum(1 for board in prepared if _board_passes(spec_id, board))
        selected = _select_boards(spec_id, prepared, degraded)
        selected_per_strategy[spec_id] = selected
        for board in selected:
            key = id(board)
            if key not in seen_boards:
                seen_boards.setdefault(key, None)
                union_boards.append(board)

    codes = _budget_codes(union_boards, stock_loader, degraded)
    quotes = _load_quotes_once(
        quote_loader,
        codes,
        degraded,
        deadline_seconds=quote_deadline_seconds,
        prefetched=prefetched_quotes,
    )

    results: Dict[str, Any] = {}
    for spec_id in STRATEGY_IDS:
        result = _run_core(
            spec_id,
            boards=selected_per_strategy[spec_id],
            stock_series=stock_series,
            stock_loader=stock_loader,
            quotes=quotes,
            limit=limit,
            codes_used=codes,
            degraded=degraded,
            boards_matched=matched_totals[spec_id],
        )
        result["boards_total"] = len(prepared)
        results[spec_id] = result

    return {
        "ok": True,
        "as_of": str((board_series or {}).get("as_of") or _today()),
        "boards_scanned": len(prepared),
        "degraded": _dedupe(degraded),
        "strategies": results,
        "generated_at": _now_iso(),
    }


def select_strategy_boards(
    spec_id: str,
    boards: List[Dict[str, Any]],
    board_series: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Expose board preparation + selection so a caller can prefetch quotes.

    The API layer needs the selected boards *before* running the engine: it
    fetches each board's constituents in one clist call, which is far cheaper
    than a 400-symbol batch. Returns the prepared boards, the selection, the
    candidate code list and the degradation codes accumulated so far.
    """
    degraded: List[str] = []
    prepared = _prepare_boards(boards, board_series, degraded)
    matched_total = sum(1 for board in prepared if _board_passes(spec_id, board))
    selected = _select_boards(spec_id, prepared, degraded)
    return {
        "boards": prepared,
        "selected": selected,
        "boards_matched": matched_total,
        "degraded": degraded,
    }


def select_all_strategy_boards(
    boards: List[Dict[str, Any]],
    board_series: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Union of the boards every strategy would scan, plus per-strategy detail."""
    degraded: List[str] = []
    prepared = _prepare_boards(boards, board_series, degraded)
    selected_per_strategy: Dict[str, List[Dict[str, Any]]] = {}
    matched_totals: Dict[str, int] = {}
    union_boards: List[Dict[str, Any]] = []
    seen_boards: Dict[int, None] = {}
    for spec_id in STRATEGY_IDS:
        matched_totals[spec_id] = sum(1 for board in prepared if _board_passes(spec_id, board))
        selected = _select_boards(spec_id, prepared, degraded)
        selected_per_strategy[spec_id] = selected
        for board in selected:
            key = id(board)
            if key not in seen_boards:
                seen_boards.setdefault(key, None)
                union_boards.append(board)
    return {
        "boards": prepared,
        "selected_per_strategy": selected_per_strategy,
        "union": union_boards,
        "boards_matched": matched_totals,
        "degraded": degraded,
    }


def apply_stock_trends(
    picks: List[Dict[str, Any]],
    stock_series: Optional[Dict[str, List[Dict[str, Any]]]],
) -> List[Dict[str, Any]]:
    """Backfill ``picks[*].trend`` from stock daily bars (in place, returned).

    The API layer fetches stock history for the picks it already selected —
    never for the whole 400-code universe — so this stays a small, bounded
    request while still giving the UI real MA/5-day facts.
    """
    if not stock_series:
        return picks
    for pick in picks:
        if not isinstance(pick, dict):
            continue
        code = str(pick.get("code") or "")
        bars = stock_series.get(code)
        if bars:
            pick["trend"] = compute_stock_trend(bars)
    return picks


__all__ = [
    "MAX_BOARDS_PER_RUN",
    "MAX_STOCKS",
    "MAX_STOCKS_PER_BOARD",
    "STRATEGIES",
    "STRATEGY_IDS",
    "StrategySpec",
    "apply_stock_trends",
    "list_strategies",
    "run_all_strategies",
    "run_strategy",
    "select_all_strategy_boards",
    "select_strategy_boards",
]
