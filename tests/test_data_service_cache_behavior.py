# -*- coding: utf-8 -*-
"""Cache behaviour tests for board quotes, themes, and board history.

The point of these tests is the user-reported defect: "data I already fetched
is not reused, so the next read waits again." Each test asserts *how many
times the upstream is called*, not just the return value.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from src.data_service.cache import DataCache
from src.data_service.coalescer import RequestCoalescer
from src.data_service.contracts import DataKey, DataType
from src.data_service.service import DataService, _resolve_failure_ttl, resolve_ttl


@pytest.fixture()
def service(tmp_path):
    cache = DataCache(db_path=str(tmp_path / "cache.db"))
    instance = DataService(cache=cache, coalescer=RequestCoalescer())
    yield instance
    cache.close()
    RequestCoalescer.reset_instance()


class _Counter:
    def __init__(self, result: Any = None, error: Exception | None = None) -> None:
        self.calls = 0
        self._result = result
        self._error = error

    def __call__(self, key, channels):
        self.calls += 1
        if self._error is not None:
            raise self._error
        return self._result


class TestSuccessCache:
    def test_second_read_does_not_call_upstream(self, service):
        counter = _Counter(({"boards": [{"name": "x"}]}, "eastmoney"))
        service.register_fetcher(DataType.SECTOR_QUOTE_EM, counter)
        key = DataKey.build(DataType.SECTOR_QUOTE_EM, "MARKET")

        first = service.get(key)
        second = service.get(key)

        assert first.ok and second.ok
        assert counter.calls == 1, "cache hit must not re-fetch"

    def test_force_refresh_calls_upstream_again(self, service):
        counter = _Counter(({"boards": []}, "eastmoney"))
        service.register_fetcher(DataType.SECTOR_QUOTE_EM, counter)
        key = DataKey.build(DataType.SECTOR_QUOTE_EM, "MARKET")
        service.get(key)
        service.get(key, force_refresh=True)
        assert counter.calls == 2

    def test_cache_persists_across_service_instances(self, tmp_path):
        """A second process must reuse the stored payload, not refetch."""
        db_path = str(tmp_path / "shared.db")
        first_cache = DataCache(db_path=db_path)
        first = DataService(cache=first_cache, coalescer=RequestCoalescer())
        counter = _Counter(({"boards": []}, "eastmoney"))
        first.register_fetcher(DataType.SECTOR_QUOTE_EM, counter)
        key = DataKey.build(DataType.SECTOR_QUOTE_EM, "MARKET")
        first.get(key)
        first_cache.close()

        second_cache = DataCache(db_path=db_path)
        second = DataService(cache=second_cache, coalescer=RequestCoalescer())
        counter2 = _Counter(({"boards": []}, "eastmoney"))
        second.register_fetcher(DataType.SECTOR_QUOTE_EM, counter2)
        result = second.get(key)
        second_cache.close()

        assert result.ok
        assert counter2.calls == 0, "stored payload must survive a restart"


class TestFailureCache:
    """A slow failure must not be repaid on the very next read."""

    def test_failure_is_cached(self, service):
        counter = _Counter(error=RuntimeError("upstream down"))
        service.register_fetcher(DataType.SECTOR_QUOTE_EM, counter)
        key = DataKey.build(DataType.SECTOR_QUOTE_EM, "MARKET")

        first = service.get(key)
        second = service.get(key)

        assert not first.ok and not second.ok
        assert counter.calls == 1, "a cached failure must not retry upstream"

    def test_failure_read_is_immediate(self, service):
        """The key benefit: no second multi-second wait."""

        def slow_failure(key, channels):
            time.sleep(0.25)
            raise RuntimeError("slow failure")

        service.register_fetcher(DataType.SECTOR_QUOTE_EM, slow_failure)
        key = DataKey.build(DataType.SECTOR_QUOTE_EM, "MARKET")
        service.get(key)

        started = time.monotonic()
        service.get(key)
        elapsed = time.monotonic() - started
        assert elapsed < 0.1, f"cached failure should return instantly, took {elapsed:.3f}s"

    def test_cached_failure_preserves_error_text(self, service):
        counter = _Counter(error=RuntimeError("specific upstream reason"))
        service.register_fetcher(DataType.SECTOR_QUOTE_EM, counter)
        key = DataKey.build(DataType.SECTOR_QUOTE_EM, "MARKET")
        service.get(key)
        second = service.get(key)
        assert "specific upstream reason" in second.error

    def test_force_refresh_bypasses_failure_cache(self, service):
        counter = _Counter(error=RuntimeError("down"))
        service.register_fetcher(DataType.SECTOR_QUOTE_EM, counter)
        key = DataKey.build(DataType.SECTOR_QUOTE_EM, "MARKET")
        service.get(key)
        service.get(key, force_refresh=True)
        assert counter.calls == 2, "manual retry must reach the upstream"

    def test_empty_payload_is_cached_too(self, service):
        """``None`` means the upstream returned nothing; that is also worth
        remembering briefly, otherwise every read pays the timeout again."""
        counter = _Counter(None)
        service.register_fetcher(DataType.SECTOR_QUOTE_EM, counter)
        key = DataKey.build(DataType.SECTOR_QUOTE_EM, "MARKET")
        service.get(key)
        service.get(key)
        assert counter.calls == 1

    def test_negative_ttl_can_be_disabled(self, service, monkeypatch):
        monkeypatch.setenv("DATA_CACHE_FAILURE_TTL_SEC", "0")
        counter = _Counter(error=RuntimeError("down"))
        service.register_fetcher(DataType.SECTOR_QUOTE_EM, counter)
        key = DataKey.build(DataType.SECTOR_QUOTE_EM, "MARKET")
        service.get(key)
        service.get(key)
        assert counter.calls == 2, "disabling negative cache must restore retry"


class TestTtlSettings:
    def test_board_quote_ttl_is_five_minutes(self, monkeypatch):
        monkeypatch.delenv("DATA_CACHE_TTL_REALTIME_SEC", raising=False)
        assert resolve_ttl(DataType.SECTOR_QUOTE_EM) == 300.0

    def test_board_daily_has_no_ttl(self):
        """Board history entries are keyed by trade date, not by wall clock."""
        assert resolve_ttl(DataType.BOARD_DAILY_K) is None

    def test_stock_daily_has_no_ttl(self):
        """Stock history follows the same trade-date rule as board history."""
        assert resolve_ttl(DataType.STOCK_DAILY_K) is None

    def test_failure_ttl_default(self, monkeypatch):
        monkeypatch.delenv("DATA_CACHE_FAILURE_TTL_SEC", raising=False)
        assert _resolve_failure_ttl() == 120.0

    def test_failure_ttl_override(self, monkeypatch):
        monkeypatch.setenv("DATA_CACHE_FAILURE_TTL_SEC", "30")
        assert _resolve_failure_ttl() == 30.0

    def test_failure_ttl_invalid_falls_back(self, monkeypatch):
        monkeypatch.setenv("DATA_CACHE_FAILURE_TTL_SEC", "abc")
        assert _resolve_failure_ttl() == 120.0


class TestCacheDiagnostics:
    def test_diagnostics_exposes_every_layer(self, tmp_path, monkeypatch):
        monkeypatch.setenv("DATA_CACHE_DB_PATH", str(tmp_path / "diag.db"))
        DataCache.reset_instance()
        from src.data_service.service import get_cache_diagnostics

        try:
            diagnostics = get_cache_diagnostics()
        finally:
            DataCache.reset_instance()

        assert set(diagnostics) == {"cache", "board_daily", "stock_daily"}
        assert diagnostics["cache"]["available"] is True
        assert "settled_through" in diagnostics["board_daily"]
        assert diagnostics["stock_daily"]["enabled"] is True
