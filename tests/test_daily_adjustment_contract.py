# -*- coding: utf-8 -*-
"""Adjustment-basis contract for cached daily series.

The defect these tests pin down: Sina's lightweight K-line endpoint serves
*unadjusted* prices while every other daily source returns *forward-adjusted*
ones, so a fallback switch mid-history silently changed the price system.
Measured on a 200-day window: 五粮液 -4.1%, 平安银行 -5.85%. Every derived
indicator (MA, 5-day change, drawdown) was wrong with no error raised.

The fix routes Sina through its vendor-adjusted series so every source in the
``auto`` chain agrees. The contract is now:
- every source yields forward-adjusted bars, Sina included;
- a cached series records which upstream served it and the resulting basis;
- if the adjusted Sina path is unavailable, the unadjusted fallback must label
  itself so a basis switch is never silent.
"""

from __future__ import annotations

import time

import pytest

from src.data_service import stock_history


class _LiveFrame:
    """Stand-in for the 3-day live frame used by the rebase check."""

    def __init__(self, last_close):
        import pandas as pd

        self._frame = pd.DataFrame({"close": [float(last_close)]})

    def __len__(self):
        return len(self._frame)

    def __getitem__(self, key):
        return self._frame[key]


class _Frame:
    """Minimal stand-in for a daily-history DataFrame."""

    def __init__(self, rows, source="", sina_adjusted=None):
        self._rows = list(rows)
        self.attrs = {}
        if source:
            self.attrs["daily_source"] = source
        if sina_adjusted is not None:
            self.attrs["sina_adjusted"] = sina_adjusted
        self.empty = not self._rows

    def to_dict(self, orient="records"):
        assert orient == "records"
        return list(self._rows)


def _rows(count=25):
    return [
        {"date": f"2026-11-{day:02d}", "open": 10.0, "close": 10.0 + day, "high": 11.0, "low": 9.0}
        for day in range(1, count + 1)
    ]


class TestAdjustmentRecording:
    def test_tencent_is_forward_adjusted(self, monkeypatch):
        monkeypatch.setenv("STOCK_DAILY_CACHE_ENABLED", "false")
        monkeypatch.setattr(
            "src.services.screening.daily.fetch_daily_history",
            lambda *a, **k: _Frame(_rows(), source="tencent"),
        )
        result = stock_history.fetch_stock_daily("600519", days=20, force_refresh=True)
        assert result["ok"] is True
        assert result["source"] == "tencent"
        assert result["adjustment"] == stock_history.ADJUSTMENT_QFQ

    def test_sina_adjusted_path_is_forward_adjusted(self, monkeypatch):
        """Sina's vendor series is adjusted, so it must not be labelled 'none'."""
        monkeypatch.setenv("STOCK_DAILY_CACHE_ENABLED", "false")
        monkeypatch.setattr(
            "src.services.screening.daily.fetch_daily_history",
            lambda *a, **k: _Frame(_rows(), source="sina", sina_adjusted=True),
        )
        result = stock_history.fetch_stock_daily("600519", days=20, force_refresh=True)
        assert result["source"] == "sina"
        assert result["adjustment"] == stock_history.ADJUSTMENT_QFQ

    def test_sina_unadjusted_fallback_labels_itself(self, monkeypatch):
        """The last-resort unadjusted feed must never claim to be adjusted."""
        monkeypatch.setenv("STOCK_DAILY_CACHE_ENABLED", "false")
        monkeypatch.setattr(
            "src.services.screening.daily.fetch_daily_history",
            lambda *a, **k: _Frame(_rows(), source="sina", sina_adjusted=False),
        )
        result = stock_history.fetch_stock_daily("600519", days=20, force_refresh=True)
        assert result["adjustment"] == stock_history.ADJUSTMENT_NONE

    def test_unknown_source_is_not_assumed_adjusted(self):
        assert stock_history._adjustment_of("") == stock_history.ADJUSTMENT_UNKNOWN
        assert stock_history._adjustment_of("akshare") == stock_history.ADJUSTMENT_QFQ


class TestSinaAdjustedSource:
    def test_sina_prefers_adjusted_series(self, monkeypatch):
        """The adjusted path must be tried before the unadjusted endpoint."""
        from src.services.screening import daily as screening_daily

        calls = []

        def fake_adjusted(code, count):
            calls.append("adjusted")
            return _Frame(_rows())

        def fake_unadjusted(code, count):
            calls.append("unadjusted")
            return _Frame(_rows())

        monkeypatch.setattr(screening_daily, "_fetch_daily_sina_adjusted", fake_adjusted)
        monkeypatch.setattr(screening_daily, "_fetch_daily_sina_unadjusted", fake_unadjusted)
        frame = screening_daily._fetch_daily_sina("000858", lookback_days=20)
        assert calls == ["adjusted"]
        assert frame.attrs.get("sina_adjusted") is True

    def test_sina_falls_back_and_marks_basis(self, monkeypatch):
        from src.services.screening import daily as screening_daily

        monkeypatch.setattr(
            screening_daily, "_fetch_daily_sina_adjusted", lambda code, count: None
        )
        monkeypatch.setattr(
            screening_daily, "_fetch_daily_sina_unadjusted", lambda code, count: _Frame(_rows())
        )
        frame = screening_daily._fetch_daily_sina("000858", lookback_days=20)
        assert frame.attrs.get("sina_adjusted") is False


class TestExDividendRebase:
    """A forward-adjusted series is recomputed at every ex-dividend.

    The cache key includes the settle date, so a new trade date naturally
    misses. The gap is a rebase that takes effect on a trade date whose session
    has not closed: the key still points at the previous settle date, so cached
    bars would keep the pre-adjustment basis. These tests pin the invalidation.
    """

    def _entry(self, bars, *, adjustment="qfq", built_at=None):
        return {
            "bars": bars,
            "through": bars[-1]["date"],
            "adjustment": adjustment,
            "built_at": time.time() if built_at is None else built_at,
        }

    def test_stale_basis_is_detected(self, monkeypatch):
        """A >2% gap between cached last close and live price means a rescale."""
        bars = _rows()
        payload = self._entry(bars)
        monkeypatch.setattr(
            "src.services.screening.daily._fetch_daily_tencent",
            lambda code, lookback_days=3: _LiveFrame(bars[-1]["close"] * 1.05),
        )
        assert stock_history._may_have_rebased("600519", payload, bars) is True

    def test_matching_close_is_kept(self, monkeypatch):
        bars = _rows()
        payload = self._entry(bars)
        monkeypatch.setattr(
            "src.services.screening.daily._fetch_daily_tencent",
            lambda code, lookback_days=3: _LiveFrame(bars[-1]["close"]),
        )
        assert stock_history._may_have_rebased("600519", payload, bars) is False

    def test_old_entry_skips_the_check(self, monkeypatch):
        """Entries outside the freshness window are rebuilt by key rollover."""
        from src.services.screening import daily as screening_daily

        bars = _rows()
        payload = self._entry(bars, built_at=time.time() - 72 * 3600)
        called = []
        monkeypatch.setattr(
            screening_daily,
            "_fetch_daily_tencent",
            lambda *a, **k: called.append(1) or _LiveFrame(bars[-1]["close"] * 1.5),
        )
        assert stock_history._may_have_rebased("600519", payload, bars) is False
        assert called == [], "an old entry must not trigger a quote"

    def test_unadjusted_entry_is_never_checked(self, monkeypatch):
        """Unadjusted prices never move, so there is nothing to compare."""
        from src.services.screening import daily as screening_daily

        bars = _rows()
        payload = self._entry(bars, adjustment="none")
        called = []
        monkeypatch.setattr(
            screening_daily,
            "_fetch_daily_tencent",
            lambda *a, **k: called.append(1) or _LiveFrame(bars[-1]["close"] * 2),
        )
        assert stock_history._may_have_rebased("600519", payload, bars) is False
        assert called == []

    def test_quote_failure_fails_open(self, monkeypatch):
        """A quote hiccup must not turn into a full history refetch."""

        def boom(*a, **k):
            raise RuntimeError("quote down")

        bars = _rows()
        monkeypatch.setattr("src.services.screening.daily._fetch_daily_tencent", boom)
        assert stock_history._may_have_rebased("600519", self._entry(bars), bars) is False

    def test_cached_entry_actually_invalidates(self, monkeypatch):
        """End to end: ``_cached_entry`` must return None on a detected rebase.

        This is the assertion that matters. An earlier revision had two
        ``_cached_entry`` definitions, and the later one silently shadowed the
        version containing the rebase check, so every unit test above passed
        while the production path never invalidated anything.
        """
        from datetime import date

        bars = _rows()
        payload = self._entry(bars)
        through = date.fromisoformat(bars[-1]["date"])

        monkeypatch.setattr(
            stock_history.DataCache,
            "get_instance",
            classmethod(lambda cls, *a, **k: _StubCache(payload)),
        )
        monkeypatch.setattr(
            "src.services.screening.daily._fetch_daily_tencent",
            lambda code, lookback_days=3: _LiveFrame(bars[-1]["close"] * 1.05),
        )
        assert stock_history._cached_entry("600519", 20, through) is None

    def test_cached_entry_returns_bars_when_basis_matches(self, monkeypatch):
        from datetime import date

        bars = _rows()
        payload = self._entry(bars)
        through = date.fromisoformat(bars[-1]["date"])

        monkeypatch.setattr(
            stock_history.DataCache,
            "get_instance",
            classmethod(lambda cls, *a, **k: _StubCache(payload)),
        )
        monkeypatch.setattr(
            "src.services.screening.daily._fetch_daily_tencent",
            lambda code, lookback_days=3: _LiveFrame(bars[-1]["close"]),
        )
        assert stock_history._cached_entry("600519", 20, through) == bars


class _StubCache:
    """Cache stand-in returning one fixed entry."""

    def __init__(self, payload):
        self._payload = payload

    def get(self, key, **kwargs):
        class _Entry:
            pass

        entry = _Entry()
        entry.payload = self._payload
        return entry


class TestBoardAdjustment:
    def test_eastmoney_board_bars_are_forward_adjusted(self):
        from src.data_service import board_history

        assert board_history.SOURCE_ADJUSTMENT[board_history.SOURCE_EASTMONEY] == "qfq"

    def test_aggregate_inherits_member_basis(self):
        from src.data_service import board_history

        # The aggregate is folded from member daily bars, which are themselves
        # forward adjusted, so it must not claim to be unadjusted.
        assert (
            board_history.SOURCE_ADJUSTMENT[board_history.SOURCE_CONSTITUENT_AGGREGATE] == "qfq"
        )

