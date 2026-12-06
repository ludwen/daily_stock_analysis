# -*- coding: utf-8 -*-
"""Unit tests for the data service orchestrator (stage 2c).

Covers routing rules, manifest resolution, and the cache -> coalesce ->
fetch pipeline. No network access.
"""

from __future__ import annotations

import threading
import time
from typing import Dict, List

import pytest

from src.data_service.cache import DataCache
from src.data_service.coalescer import RequestCoalescer
from src.data_service.contracts import (
    MARKET_SUBJECT,
    DataKey,
    DataType,
)
from src.data_service.manifest import ManifestRegistry, get_manifest_registry
from src.data_service.router import (
    EASTMONEY,
    SINA,
    TENCENT,
    DataRouter,
    get_router,
)
from src.data_service.service import DataService, resolve_ttl


@pytest.fixture()
def service(tmp_path):
    cache = DataCache(db_path=str(tmp_path / "svc.db"))
    coalescer = RequestCoalescer()
    instance = DataService(cache=cache, coalescer=coalescer)
    yield instance
    cache.close()
    RequestCoalescer.reset_instance()


# --------------------------------------------------------------------------
# router
# --------------------------------------------------------------------------


class TestRouter:
    def test_realtime_quote_is_batchable_and_tencent_first(self):
        route = get_router().route_for(DataType.REALTIME_QUOTE)
        assert route.batchable is True
        assert route.channels[0] == TENCENT
        assert SINA in route.channels

    def test_boards_are_pinned_to_eastmoney(self):
        router = get_router()
        for data_type in (DataType.SECTOR_RANK, DataType.CONCEPT_RANK, DataType.MARKET_STATS):
            route = router.route_for(data_type)
            assert route.channels[0] == EASTMONEY, f"{data_type} must prefer eastmoney"

    def test_whole_market_datasets_are_flagged(self):
        """Whole-market sources must never be sharded across channels."""
        router = get_router()
        for data_type in (
            DataType.SECTOR_RANK,
            DataType.CONCEPT_RANK,
            DataType.MARKET_STATS,
            DataType.LIMIT_UP_POOL,
        ):
            assert router.is_whole_market(data_type) is True

    def test_daily_k_is_not_whole_market(self):
        assert get_router().is_whole_market(DataType.DAILY_K) is False

    def test_realtime_quote_is_not_whole_market(self):
        """Individual quotes take an explicit code list, so batching is safe."""
        assert get_router().is_whole_market(DataType.REALTIME_QUOTE) is False

    def test_unknown_type_falls_back_to_eastmoney(self):
        route = DataRouter().route_for(DataType.CHIP)
        assert route.channels[0] == EASTMONEY

    def test_describe_lists_every_route(self):
        described = get_router().describe()
        assert "realtime_quote" in described
        assert described["realtime_quote"]["batchable"] is True


# --------------------------------------------------------------------------
# manifest
# --------------------------------------------------------------------------


class TestManifest:
    def test_analysis_task_includes_core_datasets(self):
        requirements = get_manifest_registry().for_subject("analysis", "600519")
        types = [req.key.data_type for req in requirements]
        assert DataType.DAILY_K in types
        assert DataType.REALTIME_QUOTE in types
        assert DataType.CHIP in types
        assert all(req.key.subject == "600519" for req in requirements)

    def test_daily_k_is_required_chip_is_optional(self):
        requirements = get_manifest_registry().for_subject("analysis", "600519")
        by_type = {req.key.data_type: req for req in requirements}
        assert by_type[DataType.DAILY_K].required is True
        assert by_type[DataType.CHIP].required is False

    def test_market_review_uses_market_subject(self):
        requirements = get_manifest_registry().for_subject("market_review", "ignored")
        subjects = {req.key.subject for req in requirements}
        assert subjects == {MARKET_SUBJECT}

    def test_market_review_needs_boards_and_indices(self):
        requirements = get_manifest_registry().for_subject("market_review", "x")
        types = {req.key.data_type for req in requirements}
        assert DataType.MAIN_INDICES in types
        assert DataType.MARKET_STATS in types
        assert DataType.SECTOR_RANK in types

    def test_unknown_task_raises(self):
        with pytest.raises(ValueError, match="unknown task"):
            get_manifest_registry().for_subject("nope", "600519")

    def test_all_task_names_are_resolvable(self):
        registry = ManifestRegistry()
        for task in registry.task_names():
            assert registry.for_subject(task, "600519")


# --------------------------------------------------------------------------
# service pipeline
# --------------------------------------------------------------------------


class TestDataServiceCache:
    def test_second_get_hits_cache(self, service):
        calls: List[str] = []

        def fetch(key, channels):
            calls.append(key.cache_key)
            return {"price": 100.0}, "tencent"

        service.register_fetcher(DataType.REALTIME_QUOTE, fetch)
        key = DataKey.build(DataType.REALTIME_QUOTE, "600519")

        first = service.get(key)
        second = service.get(key)

        assert first.ok and second.ok
        assert first.payload == {"price": 100.0}
        assert len(calls) == 1, "second read must be served from cache"
        assert service.stats.cache_hits == 1

    def test_force_refresh_bypasses_cache(self, service):
        calls: List[int] = []

        def fetch(key, channels):
            calls.append(1)
            return {"n": len(calls)}, "sina"

        service.register_fetcher(DataType.CHIP, fetch)
        key = DataKey.build(DataType.CHIP, "600519")
        service.get(key)
        service.get(key, force_refresh=True)
        assert len(calls) == 2

    def test_cache_persists_to_dedicated_file(self, service, tmp_path):
        def fetch(key, channels):
            return {"v": 1}, "sina"

        service.register_fetcher(DataType.CHIP, fetch)
        service.get(DataKey.build(DataType.CHIP, "600519"))
        assert (tmp_path / "svc.db").exists()

    def test_missing_fetcher_reports_unavailable(self, service):
        result = service.get(DataKey.build(DataType.LIMIT_UP_POOL, MARKET_SUBJECT))
        assert result.ok is False
        assert "no fetcher registered" in result.error

    def test_fetch_failure_is_reported_not_raised(self, service):
        def boom(key, channels):
            raise RuntimeError("upstream down")

        service.register_fetcher(DataType.CHIP, boom)
        result = service.get(DataKey.build(DataType.CHIP, "600519"))
        assert result.ok is False
        assert "upstream down" in result.error
        assert service.stats.failures == 1

    def test_none_payload_reports_empty(self, service):
        service.register_fetcher(DataType.CHIP, lambda key, channels: None)
        result = service.get(DataKey.build(DataType.CHIP, "600519"))
        assert result.ok is False


class TestDataServiceCoalescing:
    def test_concurrent_gets_trigger_one_fetch(self, service):
        """The core fix: two callers on one key must not both hit the network."""
        call_count = 0
        started = threading.Event()
        release = threading.Event()

        def slow_fetch(key, channels):
            nonlocal call_count
            call_count += 1
            started.set()
            release.wait(5)
            return {"price": 1.0}, "tencent"

        service.register_fetcher(DataType.REALTIME_QUOTE, slow_fetch)
        key = DataKey.build(DataType.REALTIME_QUOTE, "600519")
        results = []

        def work():
            results.append(service.get(key))

        thread_a = threading.Thread(target=work)
        thread_a.start()
        assert started.wait(3)
        thread_b = threading.Thread(target=work)
        thread_b.start()
        time.sleep(0.05)
        release.set()
        thread_a.join(timeout=5)
        thread_b.join(timeout=5)

        assert call_count == 1, "identical keys must coalesce into one fetch"
        assert all(item.ok for item in results)

    def test_different_days_do_not_coalesce(self, service):
        calls: List[str] = []

        def fetch(key, channels):
            calls.append(key.cache_key)
            return {"rows": []}, "eastmoney"

        service.register_fetcher(DataType.DAILY_K, fetch)
        service.get(DataKey.build(DataType.DAILY_K, "600519", {"days": 30}))
        service.get(DataKey.build(DataType.DAILY_K, "600519", {"days": 60}))
        assert len(calls) == 2


class TestDataServiceBatch:
    def test_get_many_uses_batch_for_quotes(self, service):
        class FakeBatch:
            def __init__(self):
                self.calls = []

            def fetch_all(self, codes):
                self.calls.append(list(codes))
                return {
                    code: {"name": f"n{code}", "price": 10.0, "_source": "tencent"}
                    for code in codes
                }

        batch = FakeBatch()
        service.register_batch_fetcher_factory(lambda: batch)

        keys = [DataKey.build(DataType.REALTIME_QUOTE, code) for code in ("600519", "300750")]
        results = service.get_many(keys)

        assert len(results) == 2
        assert len(batch.calls) == 1, "batch dataset must issue one call"
        assert results[keys[0].cache_key].payload["name"] == "n600519"

    def test_get_many_serves_cached_without_fetch(self, service):
        service.cache.set(
            DataKey.build(DataType.REALTIME_QUOTE, "600519"),
            {"price": 9.0},
            source="tencent",
        )
        calls: List[int] = []
        service.register_batch_fetcher_factory(lambda: type("B", (), {
            "fetch_all": lambda self, codes: calls.append(1) or {}
        })())

        key = DataKey.build(DataType.REALTIME_QUOTE, "600519")
        results = service.get_many([key])
        assert results[key.cache_key].payload == {"price": 9.0}
        assert calls == []

    def test_batch_writes_each_symbol_to_cache(self, service):
        class FakeBatch:
            def fetch_all(self, codes):
                return {code: {"price": 5.0, "_source": "sina"} for code in codes}

        service.register_batch_fetcher_factory(lambda: FakeBatch())
        keys = [DataKey.build(DataType.REALTIME_QUOTE, code) for code in ("600519", "000750")]
        service.get_many(keys)

        for key in keys:
            assert service.cache.get(key) is not None


class TestDataServiceManifest:
    def test_run_manifest_collects_results(self, service):
        def make_fetcher(_name):
            def fetch(key, channels):
                return {"ok": True}, "eastmoney"

            return fetch

        for data_type in (
            DataType.DAILY_K,
            DataType.REALTIME_QUOTE,
            DataType.CHIP,
        ):
            service.register_fetcher(data_type, make_fetcher(data_type))

        requirements = get_manifest_registry().for_subject("analysis", "600519")
        results = service.run_manifest(requirements)
        assert len(results) == len(requirements)

        # Registered datasets succeed; unregistered optional ones degrade.
        registered = {DataType.DAILY_K, DataType.REALTIME_QUOTE, DataType.CHIP}
        for requirement in requirements:
            result = results[requirement.key.cache_key]
            if requirement.key.data_type in registered:
                assert result.ok, f"{requirement.key.cache_key} should succeed"
            else:
                assert result.ok is False, "unregistered dataset must degrade, not crash"


class TestResolveTtl:
    def test_realtime_default(self, monkeypatch):
        monkeypatch.delenv("DATA_CACHE_TTL_REALTIME_SEC", raising=False)
        assert resolve_ttl(DataType.REALTIME_QUOTE) == 60.0

    def test_daily_k_has_no_ttl(self, monkeypatch):
        monkeypatch.delenv("DATA_CACHE_TTL_DAILY_K_SEC", raising=False)
        assert resolve_ttl(DataType.DAILY_K) is None

    def test_env_override(self, monkeypatch):
        monkeypatch.setenv("DATA_CACHE_TTL_REALTIME_SEC", "15")
        assert resolve_ttl(DataType.REALTIME_QUOTE) == 15.0

    def test_zero_disables_ttl(self, monkeypatch):
        monkeypatch.setenv("DATA_CACHE_TTL_REALTIME_SEC", "0")
        assert resolve_ttl(DataType.REALTIME_QUOTE) is None

    def test_ranking_shares_one_env(self, monkeypatch):
        monkeypatch.setenv("DATA_CACHE_TTL_RANKING_SEC", "45")
        assert resolve_ttl(DataType.SECTOR_RANK) == 45.0
        assert resolve_ttl(DataType.CONCEPT_RANK) == 45.0


class TestDescribe:
    def test_describe_exposes_routes_and_stats(self, service):
        described = service.describe()
        assert "routes" in described
        assert "realtime_quote" in described["routes"]
        assert "stats" in described
