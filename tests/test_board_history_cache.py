# -*- coding: utf-8 -*-
"""Trade-date cache behaviour for board and stock daily K-lines.

Every test asserts *how many times the upstream is called* (and what lands in
the cache), because the product requirement is precisely: "a settled trade date
is fetched once and never again, an intraday bar is never persisted".
"""

from __future__ import annotations

import time
from datetime import date, datetime
from typing import Any, Dict, List, Optional

import pandas as pd
import pytest

from src.core.trading_calendar import MarketPhase, MarketPhaseContext
from src.data_service import board_history, stock_history
from src.data_service.cache import DataCache
from src.data_service.contracts import DataKey, DataType

SETTLED = date(2026, 12, 4)
SESSION = date(2026, 12, 7)


def _context(effective: date = SETTLED, session: date = SESSION) -> MarketPhaseContext:
    return MarketPhaseContext(
        market="cn",
        phase=MarketPhase.INTRADAY,
        market_local_time=datetime.combine(session, datetime.min.time()),
        session_date=session,
        effective_daily_bar_date=effective,
        is_trading_day=True,
        is_market_open_now=True,
        is_partial_bar=True,
    )


def _kline_payload(rows: List[Dict[str, Any]], name: str = "白酒Ⅲ") -> Dict[str, Any]:
    """Build an Eastmoney-shaped kline payload from bar dicts."""
    klines = []
    for row in rows:
        klines.append(
            ",".join(
                str(row.get(key, ""))
                for key in (
                    "date",
                    "open",
                    "close",
                    "high",
                    "low",
                    "volume",
                    "amount",
                    "amplitude_pct",
                    "change_pct",
                    "change",
                    "turnover_pct",
                )
            )
        )
    return {"data": {"name": name, "klines": klines}}


def _bars(end: str = "2026-12-04", count: int = 12) -> List[Dict[str, Any]]:
    """Ascending daily bars ending on ``end`` (weekday-agnostic fixture)."""
    dates = pd.bdate_range(end=end, periods=count)
    rows: List[Dict[str, Any]] = []
    for index, stamp in enumerate(dates):
        close = 100.0 + index
        rows.append(
            {
                "date": stamp.strftime("%Y-%m-%d"),
                "open": close - 1,
                "close": close,
                "high": close + 1,
                "low": close - 2,
                "volume": 1000 + index,
                "amount": 1.0e8 + index * 1.0e7,
                "amplitude_pct": 1.5,
                "change_pct": 1.0 if index % 2 == 0 else -0.5,
                "change": 1.0,
                "turnover_pct": 1.2 + index * 0.1,
            }
        )
    return rows


@pytest.fixture()
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_CACHE_DB_PATH", str(tmp_path / "cache.db"))
    monkeypatch.delenv("BOARD_DAILY_CACHE_ENABLED", raising=False)
    monkeypatch.delenv("STOCK_DAILY_CACHE_ENABLED", raising=False)
    DataCache.reset_instance()
    instance = DataCache.get_instance()
    yield instance
    DataCache.reset_instance()


@pytest.fixture()
def fixed_calendar(monkeypatch):
    """Pin the trading calendar so the tests never depend on the wall clock."""
    monkeypatch.setattr(board_history, "build_market_phase_context", lambda **_: _context())


@pytest.fixture(autouse=True)
def _reset_breaker():
    """Both breakers are process state; every test starts with them closed."""
    board_history.reset_health()
    yield
    board_history.reset_health()


class _Counter:
    def __init__(self, payload: Optional[Dict[str, Any]] = None) -> None:
        self.calls: List[str] = []
        self._payload = payload

    def __call__(
        self,
        bk_code: str,
        end_date: str,
        limit: int,
        timeout_cap: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        self.calls.append(bk_code)
        return self._payload


class TestSettledCache:
    def test_second_call_reuses_cache(self, cache, fixed_calendar, monkeypatch):
        counter = _Counter(_kline_payload(_bars()))
        monkeypatch.setattr(board_history, "_request_kline", counter)

        first = board_history.fetch_board_daily("BK1575", as_of="2026-12-04")
        second = board_history.fetch_board_daily("BK1575", as_of="2026-12-04")

        assert first["ok"] and second["ok"]
        assert first["cached"] is False
        assert second["cached"] is True
        assert counter.calls == ["BK1575"], "a settled date must be fetched once"

    def test_force_refresh_bypasses_cache(self, cache, fixed_calendar, monkeypatch):
        counter = _Counter(_kline_payload(_bars()))
        monkeypatch.setattr(board_history, "_request_kline", counter)

        board_history.fetch_board_daily("BK1575", as_of="2026-12-04")
        board_history.fetch_board_daily("BK1575", as_of="2026-12-04", force_refresh=True)

        assert len(counter.calls) == 2

    def test_cache_payload_is_permanent(self, cache, fixed_calendar, monkeypatch):
        counter = _Counter(_kline_payload(_bars()))
        monkeypatch.setattr(board_history, "_request_kline", counter)

        board_history.fetch_board_daily("BK0428", as_of="2026-12-04")

        key = DataKey.build(
            DataType.BOARD_DAILY_K, "BK0428", {"as_of": "2026-12-04", "limit": 120}
        )
        entry = cache.get(key)
        assert entry is not None
        assert entry.expires_at is None, "settled history must never expire"
        assert entry.payload["bars"][-1]["date"] == "2026-12-04"


class TestIntradayIsNotCached:
    def test_current_session_is_never_persisted(self, cache, fixed_calendar, monkeypatch):
        counter = _Counter(_kline_payload(_bars(end="2026-12-07")))
        monkeypatch.setattr(board_history, "_request_kline", counter)

        result = board_history.fetch_board_daily("BK1575", as_of="2026-12-07")

        assert result["ok"] and result["settled"] is False
        assert result["cached"] is False
        key = DataKey.build(
            DataType.BOARD_DAILY_K, "BK1575", {"as_of": "2026-12-07", "limit": 120}
        )
        assert cache.get(key) is None, "an intraday bar must never enter the cache"

        board_history.fetch_board_daily("BK1575", as_of="2026-12-07")
        assert len(counter.calls) == 2, "the session date must always refetch"

    def test_is_settled_uses_effective_bar_date(self, fixed_calendar):
        assert board_history.is_settled("2026-12-04") is True
        assert board_history.is_settled("2026-12-07") is False
        assert board_history.is_settled("2026-12-03") is True


class TestSettledDateResolution:
    def test_monday_premarket_returns_friday(self):
        """2026-12-07 08:30 (Monday, premarket) -> previous session 2026-12-04."""
        assert board_history.last_settled_trade_date("cn", date(2026, 12, 7)) == date(2026, 12, 4)

    def test_explicit_today_is_passed_to_the_calendar(self, monkeypatch):
        seen: Dict[str, Any] = {}

        def _fake_context(**kwargs):
            seen.update(kwargs)
            return _context(effective=date(2026, 12, 4))

        monkeypatch.setattr(board_history, "build_market_phase_context", _fake_context)

        assert board_history.last_settled_trade_date("cn", date(2026, 12, 7)) == date(2026, 12, 4)
        assert seen["current_time"] == datetime(2026, 12, 7, 0, 0)
        assert seen["market"] == "cn"

    def test_unknown_calendar_falls_back_to_previous_weekday(self, monkeypatch):
        monkeypatch.setattr(
            board_history,
            "build_market_phase_context",
            lambda **_: MarketPhaseContext(
                market="cn",
                phase=MarketPhase.UNKNOWN,
                market_local_time=datetime(2026, 12, 7, 8, 30),
                session_date=SESSION,
                effective_daily_bar_date=SESSION,
                is_trading_day=None,
                is_market_open_now=None,
                is_partial_bar=None,
            ),
        )
        assert board_history.last_settled_trade_date("cn", date(2026, 12, 7)) == date(2026, 12, 4)


class TestSummarizeBars:
    def test_window_metrics(self):
        bars = [
            {"date": "2026-11-30", "close": 100.0, "amount": 1.0e8, "turnover_pct": 1.0, "change_pct": 1.0},
            {"date": "2026-12-01", "close": 102.0, "amount": 2.0e8, "turnover_pct": 2.0, "change_pct": 2.0},
            {"date": "2026-12-02", "close": 101.0, "amount": 3.0e8, "turnover_pct": 3.0, "change_pct": -0.98},
            {"date": "2026-12-03", "close": 103.0, "amount": 4.0e8, "turnover_pct": 4.0, "change_pct": 1.98},
            {"date": "2026-12-04", "close": 110.0, "amount": 5.0e8, "turnover_pct": 5.0, "change_pct": 6.8},
        ]
        summary = board_history.summarize_bars(bars)

        # First-to-last close of the five-bar window: 110 / 100 - 1 = 10.0%.
        assert summary["chg_5d"] == 10.0
        assert summary["chg_10d"] is None, "not enough bars for a 10-day window"
        assert summary["rise_days_5d"] == 4
        assert summary["amount_ma5"] == 3.0e8
        assert summary["turnover_ma5"] == 3.0
        assert summary["volatility_5d"] == 2.86
        assert summary["bars_count"] == 5
        assert summary["last_date"] == "2026-12-04"

    def test_missing_fields_are_none_safe(self):
        summary = board_history.summarize_bars([{"date": "2026-12-04"}, {"date": ""}])
        assert summary["bars_count"] == 1
        assert summary["chg_5d"] is None
        assert summary["amount_ma5"] is None
        assert summary["turnover_ma5"] is None
        assert board_history.summarize_bars([])["bars_count"] == 0


class TestBatch:
    def test_only_misses_hit_the_upstream(self, cache, fixed_calendar, monkeypatch):
        counter = _Counter(_kline_payload(_bars()))
        monkeypatch.setattr(board_history, "_request_kline", counter)

        board_history.fetch_board_daily("BK1575", limit=60, as_of="2026-12-04")
        counter.calls.clear()

        result = board_history.fetch_board_daily_batch(
            ["BK1575", "BK0428", "BK0428"], limit=60, as_of="2026-12-04"
        )

        assert result["ok"] is True
        assert result["cached_count"] == 1
        assert result["fetched_count"] == 1
        assert result["degraded"] is False
        assert result["elapsed_ms"] >= 0
        assert counter.calls == ["BK0428"], "cached boards must not be re-requested"
        assert set(result["series"]) == {"BK1575", "BK0428"}
        assert result["summaries"]["BK0428"]["bars_count"] == 12

    def test_upstream_failure_is_reported_not_raised(self, cache, fixed_calendar, monkeypatch):
        monkeypatch.setattr(board_history, "_request_kline", lambda *args, **kwargs: None)

        result = board_history.fetch_board_daily_batch(["BK0001"], as_of="2026-12-04")

        assert result["ok"] is False
        assert result["degraded"] is True
        assert result["errors"] == {"BK0001": "eastmoney_unreachable"}

    def test_batch_returns_within_budget_when_upstream_hangs(self, cache, fixed_calendar, monkeypatch):
        """A hanging kline endpoint must not stretch the call past its budget."""

        def _slow(*args, **kwargs):
            time.sleep(2.0)
            return None

        monkeypatch.setattr(board_history, "_request_kline", _slow)
        codes = [f"BK{index:04d}" for index in range(1, 25)]

        started = time.monotonic()
        result = board_history.fetch_board_daily_batch(
            codes, as_of="2026-12-04", max_workers=4, total_budget_seconds=0.3
        )
        elapsed = time.monotonic() - started

        assert elapsed < 0.3 + 1.0, f"batch must respect its budget, took {elapsed:.2f}s"
        assert result["degraded"] is True
        assert result["ok"] is False
        assert set(result["errors"]) == set(codes)
        assert set(result["errors"].values()) == {"eastmoney_unreachable"}
        assert result["elapsed_ms"] < 1500

    def test_single_board_error_code_is_stable(self, cache, fixed_calendar, monkeypatch):
        monkeypatch.setattr(board_history, "_request_kline", lambda *args, **kwargs: None)

        result = board_history.fetch_board_daily("BK1575", as_of="2026-12-04")

        assert result["ok"] is False
        assert result["error"] == "eastmoney_unreachable"


class TestCacheSwitch:
    def test_disabled_switch_skips_cache_entirely(self, cache, fixed_calendar, monkeypatch):
        monkeypatch.setenv("BOARD_DAILY_CACHE_ENABLED", "false")
        counter = _Counter(_kline_payload(_bars()))
        monkeypatch.setattr(board_history, "_request_kline", counter)

        board_history.fetch_board_daily("BK1575", as_of="2026-12-04")
        board_history.fetch_board_daily("BK1575", as_of="2026-12-04")

        assert len(counter.calls) == 2, "disabled cache must always refetch"
        key = DataKey.build(
            DataType.BOARD_DAILY_K, "BK1575", {"as_of": "2026-12-04", "limit": 120}
        )
        assert cache.get(key) is None, "disabled cache must not write"

    def test_enabled_by_default(self, cache):
        assert board_history.board_daily_cache_enabled() is True
        assert stock_history.stock_daily_cache_enabled() is True

    def test_timeouts_are_hard_capped(self):
        """Every hop stays short, and the budget still bounds a whole batch.

        A long per-request timeout is worse than useless here: Eastmoney's
        kline host accepts the connection and then returns nothing, so waiting
        longer only delays the THS fallback.
        """
        assert board_history.DIRECT_TIMEOUT_SECONDS == 8.0
        assert board_history.PROXY_TIMEOUT_SECONDS == 12.0
        assert board_history.DEFAULT_BATCH_TIMEOUT_SECONDS == 25.0
        # A single board attempt must fit inside the budget, otherwise the
        # deadline clamp would be the only thing keeping the batch alive.
        assert (
            board_history.DIRECT_TIMEOUT_SECONDS + board_history.PROXY_TIMEOUT_SECONDS
            <= board_history.DEFAULT_BATCH_TIMEOUT_SECONDS
        )

    def test_request_timeout_shrinks_to_the_batch_budget(self, monkeypatch):
        """Work started near the deadline must not hold a socket past it."""
        captured: List[Optional[float]] = []

        def _fake_get(url, params=None, headers=None, timeout=None):
            captured.append(timeout)
            raise RuntimeError("hop down")

        import requests

        monkeypatch.setattr(requests, "get", _fake_get)
        monkeypatch.setenv("DYNAMIC_THEME_PROXY", "http://127.0.0.1:1")

        board_history._request_kline("BK1575", "20261204", 60, 2.0)

        assert captured == [2.0, 2.0], "both hops must clamp to the remaining budget"

    def test_request_timeout_uses_default_without_budget(self, monkeypatch):
        captured: List[Optional[float]] = []

        def _fake_get(url, params=None, headers=None, timeout=None):
            captured.append(timeout)
            raise RuntimeError("unreachable")

        import requests

        monkeypatch.setattr(requests, "get", _fake_get)
        monkeypatch.delenv("DYNAMIC_THEME_PROXY", raising=False)

        board_history._request_kline("BK1575", "20261204", 60)

        assert captured == [board_history.DIRECT_TIMEOUT_SECONDS]

    def test_stock_daily_prefers_direct_sources(self, cache, monkeypatch):
        monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
        monkeypatch.delenv("TUSHARE_API_TOKEN", raising=False)
        assert stock_history.STOCK_DAILY_PREFER_DIRECT_SOURCES is True
        assert stock_history._resolve_source() == "auto"

    def test_tushare_token_never_wins_the_source_chain(self, cache, monkeypatch):
        """``auto`` tries Tushare first when a token exists; never let it."""
        monkeypatch.setenv("TUSHARE_TOKEN", "dummy-token")
        assert stock_history._resolve_source() == "tencent"


def _daily_frame(bars: List[Dict[str, Any]]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "date": bar["date"],
                "open": bar["open"],
                "close": bar["close"],
                "high": bar["high"],
                "low": bar["low"],
                "volume": bar["volume"],
                "amount": bar["amount"],
            }
            for bar in bars
        ]
    )


def _patch_daily_fetch(monkeypatch, frame: pd.DataFrame) -> List[str]:
    calls: List[str] = []

    def _fake_fetch(code, *, lookback_days=120, source="auto", **kwargs):
        calls.append(code)
        return frame.copy()

    import src.services.screening.daily as daily_module

    monkeypatch.setattr(daily_module, "fetch_daily_history", _fake_fetch)
    return calls


class TestStockDaily:
    def test_intraday_bar_is_dropped_before_caching(self, cache, fixed_calendar, monkeypatch):
        bars = _bars(end="2026-12-07")
        frame = _daily_frame(bars)
        calls = _patch_daily_fetch(monkeypatch, frame)

        result = stock_history.fetch_stock_daily("600519", days=60)

        assert result["ok"] is True
        assert result["settled"] is False
        assert result["bars"][-1]["date"] == "2026-12-07", "caller still sees the live bar"
        assert result["count"] == len(bars)

        key = DataKey.build(
            DataType.STOCK_DAILY_K,
            "600519",
            {"days": 60, "through": "2026-12-04"},
        )
        entry = cache.get(key)
        assert entry is not None, "settled prefix must be cached"
        assert entry.expires_at is None
        assert entry.payload["through"] == "2026-12-04"
        assert entry.payload["bars"][-1]["date"] == "2026-12-04", "the 12-07 bar must not be stored"

        # A settlement already covering 12-04 is reused without a new fetch.
        stock_history.fetch_stock_daily("600519", days=60)
        assert calls == ["600519"]

    def test_cache_hit_returns_settled_series(self, cache, fixed_calendar, monkeypatch):
        frame = _daily_frame(_bars(end="2026-12-04"))
        calls = _patch_daily_fetch(monkeypatch, frame)

        first = stock_history.fetch_stock_daily("600519", days=60)
        second = stock_history.fetch_stock_daily("600519", days=60)

        assert first["cached"] is False
        assert second["cached"] is True
        assert second["summary"]["bars_count"] == 12
        assert calls == ["600519"]

    def test_disabled_switch_skips_cache(self, cache, fixed_calendar, monkeypatch):
        monkeypatch.setenv("STOCK_DAILY_CACHE_ENABLED", "false")
        frame = _daily_frame(_bars(end="2026-12-04"))
        calls = _patch_daily_fetch(monkeypatch, frame)

        stock_history.fetch_stock_daily("600519", days=60)
        stock_history.fetch_stock_daily("600519", days=60)

        assert calls == ["600519", "600519"]
        key = DataKey.build(
            DataType.STOCK_DAILY_K, "600519", {"days": 60, "through": "2026-12-04"}
        )
        assert cache.get(key) is None

    def test_batch_uses_cache_for_hits(self, cache, fixed_calendar, monkeypatch):
        frame = _daily_frame(_bars(end="2026-12-04"))
        calls = _patch_daily_fetch(monkeypatch, frame)

        stock_history.fetch_stock_daily("600519", days=60)
        calls.clear()

        result = stock_history.fetch_stock_daily_batch(["600519", "000858"], days=60)

        assert result["ok"] is True
        assert result["cached_count"] == 1
        assert result["fetched_count"] == 1
        assert calls == ["000858"]

    def test_fetch_failure_returns_error_payload(self, cache, fixed_calendar, monkeypatch):
        import src.services.screening.daily as daily_module

        def _boom(*args, **kwargs):
            raise RuntimeError("all daily sources failed")

        monkeypatch.setattr(daily_module, "fetch_daily_history", _boom)

        result = stock_history.fetch_stock_daily("600519", days=60)

        assert result["ok"] is False
        assert "all daily sources failed" in result["error"]
        assert result["bars"] == []


def _ths_frame() -> pd.DataFrame:
    """Three THS bars: close 100 -> 110 (+10%) -> 99 (-10%)."""
    return pd.DataFrame(
        {
            "日期": [date(2026, 12, 2), date(2026, 12, 3), date(2026, 12, 4)],
            "开盘价": [100.0, 108.0, 108.0],
            "最高价": [101.0, 112.0, 109.0],
            "最低价": [99.0, 107.0, 98.0],
            "收盘价": [100.0, 110.0, 99.0],
            "成交量": [1_000.0, 2_000.0, 3_000.0],
            "成交额": [1.0e8, 2.0e8, 3.0e8],
        }
    )


class TestThsFallback:
    def test_eastmoney_down_falls_back_to_ths(self, cache, fixed_calendar, monkeypatch):
        monkeypatch.setattr(board_history, "_request_kline", lambda *args, **kwargs: None)
        monkeypatch.setattr(
            board_history,
            "_request_kline_ths",
            lambda name, limit, **kwargs: board_history._ths_frame_to_bars(_ths_frame_long()),
        )

        result = board_history.fetch_board_daily(
            "BK1575", as_of="2026-12-04", board_name="白酒"
        )

        assert result["ok"] is True
        assert result["source"] == "ths"
        assert result["source_chain"] == ["eastmoney", "ths"]
        assert result["summary"]["chg_5d"] is not None
        assert result["summary"]["last_date"] == "2026-12-04"

    def test_ths_change_pct_uses_adjacent_closes(self, cache, fixed_calendar):
        bars = board_history._ths_frame_to_bars(_ths_frame())

        assert [bar["date"] for bar in bars] == ["2026-12-02", "2026-12-03", "2026-12-04"]
        assert bars[0]["change_pct"] is None, "the first bar has no previous close"
        assert bars[1]["change_pct"] == 10.0
        assert bars[2]["change_pct"] == -10.0
        assert bars[1]["change"] == 10.0
        assert bars[1]["amplitude_pct"] == 5.0
        assert bars[0]["turnover_pct"] is None, "THS exposes no turnover ratio"
        assert bars[2]["amount"] == 3.0e8

    def test_both_sources_down_reports_all_sources_unreachable(
        self, cache, fixed_calendar, monkeypatch
    ):
        monkeypatch.setattr(board_history, "_request_kline", lambda *args, **kwargs: None)
        monkeypatch.setattr(board_history, "_request_kline_ths", lambda *args, **kwargs: None)

        result = board_history.fetch_board_daily(
            "BK1575", as_of="2026-12-04", board_name="白酒"
        )

        assert result["ok"] is False
        assert result["error"] == "all_sources_unreachable"
        assert result["source_chain"] == ["eastmoney", "ths"]

        batch = board_history.fetch_board_daily_batch(
            ["BK1575"], as_of="2026-12-04", board_names={"BK1575": "白酒"}
        )
        assert batch["ok"] is False
        assert batch["degraded"] is True
        assert batch["errors"] == {"BK1575": "all_sources_unreachable"}

    def test_breaker_skips_eastmoney_after_two_failures(
        self, cache, fixed_calendar, monkeypatch
    ):
        calls: List[str] = []

        def _down(bk_code, *args, **kwargs):
            calls.append(bk_code)
            return None

        monkeypatch.setattr(board_history, "_request_kline", _down)

        assert board_history.eastmoney_available() is True
        board_history.fetch_board_daily("BK0001", as_of="2026-12-04")
        board_history.fetch_board_daily("BK0002", as_of="2026-12-04")
        assert len(calls) == 2

        # The breaker is open: the third call must not touch Eastmoney at all.
        board_history.fetch_board_daily("BK0003", as_of="2026-12-04")
        assert len(calls) == 2
        assert board_history.eastmoney_available() is False

    def test_breaker_uses_ths_and_reports_eastmoney_skipped(
        self, cache, fixed_calendar, monkeypatch
    ):
        calls: List[str] = []

        def _down(bk_code, *args, **kwargs):
            calls.append(bk_code)
            return None

        monkeypatch.setattr(board_history, "_request_kline", _down)
        monkeypatch.setattr(
            board_history,
            "_request_kline_ths",
            lambda name, limit, **kwargs: board_history._ths_frame_to_bars(_ths_frame_long()),
        )

        board_history.fetch_board_daily("BK0001", as_of="2026-12-04")
        board_history.fetch_board_daily("BK0002", as_of="2026-12-04")
        calls.clear()

        batch = board_history.fetch_board_daily_batch(
            ["BK1575", "BK0428"],
            as_of="2026-12-04",
            board_names={"BK1575": "白酒", "BK0428": "半导体"},
        )

        assert calls == [], "an open breaker must skip Eastmoney entirely"
        assert batch["eastmoney_skipped"] is True
        assert batch["source_counts"] == {"ths": 2}
        assert batch["mixed_sources"] is False
        assert batch["summaries"]["BK1575"]["chg_5d"] is not None

    def test_mixed_sources_are_flagged(self, cache, fixed_calendar, monkeypatch):
        def _partial(bk_code, *args, **kwargs):
            if bk_code == "BK1575":
                return _kline_payload(_bars())
            return None

        monkeypatch.setattr(board_history, "_request_kline", _partial)
        monkeypatch.setattr(
            board_history,
            "_request_kline_ths",
            lambda name, limit, **kwargs: board_history._ths_frame_to_bars(_ths_frame()),
        )

        batch = board_history.fetch_board_daily_batch(
            ["BK1575", "BK0428"],
            as_of="2026-12-04",
            board_names={"BK0428": "半导体"},
        )

        assert batch["source_counts"] == {"eastmoney": 1, "ths": 1}
        assert batch["mixed_sources"] is True

    def test_cached_series_keeps_its_source(self, cache, fixed_calendar, monkeypatch):
        monkeypatch.setattr(board_history, "_request_kline", lambda *args, **kwargs: None)
        monkeypatch.setattr(
            board_history,
            "_request_kline_ths",
            lambda name, limit, **kwargs: board_history._ths_frame_to_bars(_ths_frame()),
        )

        board_history.fetch_board_daily("BK1575", as_of="2026-12-04", board_name="白酒")
        cached = board_history.fetch_board_daily("BK1575", as_of="2026-12-04", board_name="白酒")

        assert cached["cached"] is True
        assert cached["source"] == "ths"
        assert cached["source_chain"] == ["eastmoney", "ths"]


def _ths_frame_long() -> pd.DataFrame:
    """Six THS bars so 5-day windows can be computed."""
    closes = [100.0, 101.0, 102.0, 103.0, 104.0, 109.2]
    dates = pd.bdate_range(end="2026-12-04", periods=len(closes))
    return pd.DataFrame(
        {
            "日期": [stamp.date() for stamp in dates],
            "开盘价": closes,
            "最高价": [value + 1 for value in closes],
            "最低价": [value - 1 for value in closes],
            "收盘价": closes,
            "成交量": [1_000.0] * len(closes),
            "成交额": [1.0e8] * len(closes),
        }
    )


# --------------------------------------------------------------------------
# third fallback level: equal-weight constituent aggregate
# --------------------------------------------------------------------------


def _member_bars(
    closes: List[float],
    *,
    amount: float = 1.0e8,
    turnover: float = 2.0,
    skip_dates: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """Synthetic daily bars for one fake member stock."""
    dates = [stamp.strftime("%Y-%m-%d") for stamp in pd.bdate_range(end="2026-12-04", periods=len(closes))]
    skipped = set(skip_dates or [])
    bars: List[Dict[str, Any]] = []
    for index, (bar_date, close) in enumerate(zip(dates, closes)):
        if bar_date in skipped:
            continue
        bars.append(
            {
                "date": bar_date,
                "open": close - 0.5,
                "high": close + 1.0,
                "low": close - 1.0,
                "close": close,
                "volume": 1000.0 + index,
                "amount": amount,
                "change_pct": None,
                "turnover_pct": turnover,
            }
        )
    return bars


def _patch_member_series(monkeypatch, series: Dict[str, List[Dict[str, Any]]], fetched: int = 0) -> List[List[str]]:
    """Replace ``fetch_stock_daily_batch`` and record the code batches it saw."""
    calls: List[List[str]] = []

    def _fake(codes, *, days=120, as_of=None, market=None, max_workers=4):
        calls.append(list(codes))
        available = {code: series[code] for code in codes if code in series}
        return {
            "ok": bool(available),
            "as_of": as_of or "",
            "settled": True,
            "cached_count": max(len(available) - fetched, 0),
            "fetched_count": fetched,
            "series": available,
            "summaries": {},
            "errors": {},
        }

    monkeypatch.setattr(stock_history, "fetch_stock_daily_batch", _fake)
    return calls


class TestAggregateBoardHistory:
    def test_equal_weight_change_and_normalized_close(self, monkeypatch):
        dates = [stamp.strftime("%Y-%m-%d") for stamp in pd.bdate_range(end="2026-12-04", periods=5)]
        series = {
            "600001": _member_bars([100.0, 110.0, 121.0, 133.1, 146.41], amount=1.0e8),
            "600002": _member_bars([50.0, 50.0, 50.0, 50.0, 50.0], amount=2.0e8),
            "600003": _member_bars([10.0, 9.0, 8.1, 7.29, 6.561], amount=3.0e8),
        }
        calls = _patch_member_series(monkeypatch, series, fetched=1)

        result = stock_history.aggregate_board_history("白酒Ⅲ", list(series), limit=10)

        assert result is not None
        assert calls == [["600001", "600002", "600003"]], "one batch call, never per stock"
        assert result["source"] == "constituent_aggregate"
        assert result["constituent_requests"] == 1
        bars = result["bars"]
        assert len(bars) == 5
        assert [bar["date"] for bar in bars] == dates

        # Day one is the normalization base, so the mean level is exactly 1000.
        assert bars[0]["close"] == 1000.0
        assert bars[0]["coverage"] == 3

        # +10% / 0% / -10% -> equal-weight mean 0.0 on day two.
        assert bars[1]["change_pct"] == 0.0
        # Amounts are summed across members: 1e8 + 2e8 + 3e8.
        assert bars[1]["amount"] == pytest.approx(6.0e8)
        # Volumes are summed too: each member's second bar carries 1000 + index.
        assert bars[1]["volume"] == pytest.approx(3003.0)
        assert bars[1]["turnover_pct"] == 2.0
        assert result["coverage"] == 3

    def test_day_with_two_members_is_skipped(self, monkeypatch):
        dates = [stamp.strftime("%Y-%m-%d") for stamp in pd.bdate_range(end="2026-12-04", periods=6)]
        hole = dates[2]
        series = {
            "600001": _member_bars([100.0] * 6),
            "600002": _member_bars([100.0] * 6, skip_dates=[hole]),
            "600003": _member_bars([100.0] * 6, skip_dates=[hole]),
            "600004": _member_bars([100.0] * 6),
            "600005": _member_bars([100.0] * 6, skip_dates=[hole]),
        }
        _patch_member_series(monkeypatch, series)

        result = stock_history.aggregate_board_history("测试板块", list(series), limit=10)

        assert result is not None
        # Only two members survived that day, which is a suspension gap.
        assert hole not in [bar["date"] for bar in result["bars"]]

    def test_too_few_valid_bars_returns_none(self, monkeypatch):
        series = {"600001": _member_bars([100.0] * 4)}
        _patch_member_series(monkeypatch, series)

        assert stock_history.aggregate_board_history("测试板块", ["600001"]) is None

    def test_no_members_returns_none(self):
        assert stock_history.aggregate_board_history("测试板块", []) is None


class TestThreeLevelFallback:
    def test_falls_back_to_constituent_aggregate(self, cache, fixed_calendar, monkeypatch):
        monkeypatch.setattr(board_history, "_request_kline", lambda *args, **kwargs: None)
        monkeypatch.setattr(board_history, "_request_kline_ths", lambda *args, **kwargs: None)
        series = {
            "600001": _member_bars([100.0, 101.0, 102.0, 103.0, 104.0, 105.0]),
            "600002": _member_bars([50.0, 50.5, 51.0, 51.5, 52.0, 52.5]),
            "600003": _member_bars([10.0, 10.1, 10.2, 10.3, 10.4, 10.5]),
            "600004": _member_bars([20.0, 20.2, 20.4, 20.6, 20.8, 21.0]),
            "600005": _member_bars([30.0, 30.3, 30.6, 30.9, 31.2, 31.5]),
        }
        _patch_member_series(monkeypatch, series)

        result = board_history.fetch_board_daily(
            "BK1575",
            as_of="2026-12-04",
            board_name="白酒",
            constituents=list(series),
        )

        assert result["ok"] is True
        assert result["source"] == "constituent_aggregate"
        assert result["source_chain"] == ["eastmoney", "ths", "constituent_aggregate"]
        assert "成分股等权聚合" in result["source_note"]
        assert result["count"] == 6
        assert result["coverage"] == 5

    def test_all_three_sources_failing_reports_all_sources_unreachable(
        self, cache, fixed_calendar, monkeypatch
    ):
        monkeypatch.setattr(board_history, "_request_kline", lambda *args, **kwargs: None)
        monkeypatch.setattr(board_history, "_request_kline_ths", lambda *args, **kwargs: None)
        monkeypatch.setattr(
            stock_history, "aggregate_board_history", lambda *args, **kwargs: None
        )

        result = board_history.fetch_board_daily(
            "BK1575",
            as_of="2026-12-04",
            board_name="白酒",
            constituents=["600001", "600002"],
        )

        assert result["ok"] is False
        assert result["error"] == "all_sources_unreachable"
        assert result["source_chain"] == ["eastmoney", "ths", "constituent_aggregate"]

    def test_ths_breaker_stops_after_three_failures(self, cache, fixed_calendar, monkeypatch):
        monkeypatch.setattr(board_history, "_request_kline", lambda *args, **kwargs: None)
        ths_calls: List[str] = []
        monkeypatch.setattr(
            board_history,
            "_request_kline_ths",
            lambda name, *args, **kwargs: ths_calls.append(str(name)) or None,
        )
        monkeypatch.setattr(
            stock_history, "aggregate_board_history", lambda *args, **kwargs: None
        )

        for _ in range(4):
            board_history.fetch_board_daily("BK1575", as_of="2026-12-04", board_name="白酒")

        assert len(ths_calls) == board_history.THS_FAILURE_STREAK, "breaker must stop THS retries"
        assert board_history.ths_available() is False

    def test_batch_reports_constituent_requests_and_source_note(
        self, cache, fixed_calendar, monkeypatch
    ):
        monkeypatch.setattr(board_history, "_request_kline", lambda *args, **kwargs: None)
        monkeypatch.setattr(board_history, "_request_kline_ths", lambda *args, **kwargs: None)
        series = {
            "600001": _member_bars([100.0, 101.0, 102.0, 103.0, 104.0, 105.0]),
            "600002": _member_bars([50.0, 50.5, 51.0, 51.5, 52.0, 52.5]),
            "600003": _member_bars([10.0, 10.1, 10.2, 10.3, 10.4, 10.5]),
            "600004": _member_bars([20.0, 20.2, 20.4, 20.6, 20.8, 21.0]),
            "600005": _member_bars([30.0, 30.3, 30.6, 30.9, 31.2, 31.5]),
        }
        _patch_member_series(monkeypatch, series, fetched=2)

        batch = board_history.fetch_board_daily_batch(
            ["BK1575"],
            as_of="2026-12-04",
            board_names={"BK1575": "白酒"},
            board_constituents={"BK1575": list(series)},
        )

        assert batch["ok"] is True
        assert batch["source_counts"] == {"constituent_aggregate": 1}
        assert batch["constituent_requests"] == 2
        assert "成分股等权聚合" in batch["source_note"]
        assert batch["mixed_sources"] is False
