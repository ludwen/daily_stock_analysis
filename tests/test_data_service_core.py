# -*- coding: utf-8 -*-
"""Unit tests for the data_service building blocks (stage 1).

Covers contracts, the independent SQLite cache, request coalescing, the
per-channel queue, and the per-channel rate limiter. No network access.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from src.data_service.cache import DataCache
from src.data_service.coalescer import CoalesceTimeout, RequestCoalescer
from src.data_service.contracts import (
    MARKET_SUBJECT,
    DataKey,
    DataRequirement,
    DataResult,
    DataType,
    normalize_params,
    render_cache_key,
)
from src.data_service.queue import ChannelQueue, QueueTimeout
from src.data_service.rate_limiter import (
    ChannelRateLimiter,
    ChannelRateLimiterRegistry,
    get_channel_limiter,
)


# --------------------------------------------------------------------------
# contracts
# --------------------------------------------------------------------------


class TestDataKey:
    def test_build_normalizes_type_and_subject(self):
        key = DataKey.build("realtime_quote", " 600519 ")
        assert key.data_type is DataType.REALTIME_QUOTE
        assert key.subject == "600519"
        assert key.params == ()

    def test_accepts_enum_name_and_value(self):
        assert DataKey.build("DAILY_K", "600519").data_type is DataType.DAILY_K
        assert DataKey.build(DataType.CHIP, "600519").data_type is DataType.CHIP

    def test_rejects_unknown_type(self):
        with pytest.raises(ValueError, match="unknown data type"):
            DataKey.build("not_a_type", "600519")

    def test_rejects_empty_subject(self):
        with pytest.raises(ValueError, match="subject is required"):
            DataKey.build("chip", "   ")

    def test_params_are_order_insensitive(self):
        left = DataKey.build("daily_k", "600519", {"days": 30, "region": "cn"})
        right = DataKey.build("daily_k", "600519", [("region", "cn"), ("days", 30)])
        assert left == right
        assert left.cache_key == right.cache_key

    def test_different_params_do_not_merge(self):
        """days=30 and days=60 must never share a cache or coalesce slot."""
        k30 = DataKey.build("daily_k", "600519", {"days": 30})
        k60 = DataKey.build("daily_k", "600519", {"days": 60})
        assert k30 != k60
        assert k30.cache_key != k60.cache_key

    def test_cache_key_format(self):
        key = DataKey.build("daily_k", "600519", {"days": 30})
        assert key.cache_key == "daily_k:600519?days=30"

    def test_key_is_hashable(self):
        key = DataKey.build("chip", "600519")
        assert {key: "value"}[key] == "value"

    def test_market_subject_constant(self):
        assert MARKET_SUBJECT == "MARKET"
        key = DataKey.build("market_stats", MARKET_SUBJECT)
        assert key.subject == "MARKET"


class TestRenderCacheKey:
    def test_without_params(self):
        assert render_cache_key(DataType.CHIP, "600519") == "chip:600519"

    def test_multiple_params_sorted(self):
        params = normalize_params({"b": 2, "a": 1})
        assert render_cache_key(DataType.DAILY_K, "600519", params) == "daily_k:600519?a=1&b=2"


class TestDataRequirement:
    def test_default_is_required(self):
        req = DataRequirement.build("chip", "600519")
        assert req.required is True
        assert req.ttl_seconds is None

    def test_optional_requirement(self):
        req = DataRequirement.build("chip", "600519", required=False, ttl_seconds=60)
        assert req.required is False
        assert req.ttl_seconds == 60


class TestDataResult:
    def test_ok_requires_payload_and_no_error(self):
        key = DataKey.build("chip", "600519")
        assert DataResult(key=key, payload={"a": 1}).ok is True
        assert DataResult(key=key, payload=None).ok is False
        assert DataResult(key=key, payload={"a": 1}, error="boom").ok is False

    def test_to_dict_roundtrip_fields(self):
        key = DataKey.build("daily_k", "600519", {"days": 30})
        result = DataResult(key=key, payload=[{"close": 1.0}], source="sina")
        payload = result.to_dict()
        assert payload["data_type"] == "daily_k"
        assert payload["subject"] == "600519"
        assert payload["params"] == {"days": 30}
        assert payload["source"] == "sina"
        assert payload["is_stale"] is False


# --------------------------------------------------------------------------
# cache
# --------------------------------------------------------------------------


@pytest.fixture()
def cache(tmp_path):
    instance = DataCache(db_path=str(tmp_path / "test_cache.db"))
    yield instance
    instance.close()


class TestDataCache:
    def test_separate_db_file_from_main(self, cache, tmp_path):
        """The cache must live in its own file, never the main analysis DB."""
        cache.set(DataKey.build("chip", "600519"), {"profit_ratio": 0.5})
        assert (tmp_path / "test_cache.db").exists()
        assert not (tmp_path / "stock_analysis.db").exists()

    def test_set_and_get_roundtrip(self, cache):
        key = DataKey.build("realtime_quote", "600519")
        cache.set(key, {"price": 1513.0}, source="tencent", ttl_seconds=60)
        entry = cache.get(key)
        assert entry is not None
        assert entry.payload == {"price": 1513.0}
        assert entry.source == "tencent"

    def test_get_without_ttl_means_no_expiry(self, cache):
        key = DataKey.build("chip", "600519")
        cache.set(key, {"v": 1})
        assert cache.get(key) is not None

    def test_expired_entry_is_a_miss(self, cache):
        key = DataKey.build("realtime_quote", "600519")
        cache.set(key, {"price": 1.0}, ttl_seconds=0.05)
        time.sleep(0.12)
        assert cache.get(key) is None

    def test_persists_across_instances(self, tmp_path):
        db_path = str(tmp_path / "shared.db")
        first = DataCache(db_path=db_path)
        first.set(DataKey.build("chip", "600519"), {"v": 42})
        first.close()

        second = DataCache(db_path=db_path)
        try:
            entry = second.get(DataKey.build("chip", "600519"))
            assert entry is not None
            assert entry.payload == {"v": 42}
        finally:
            second.close()

    def test_dataclass_payload_uses_to_dict(self, cache):
        class Payload:
            def to_dict(self):
                return {"kind": "dataclass"}

        key = DataKey.build("chip", "600519")
        cache.set(key, Payload())
        assert cache.get(key).payload == {"kind": "dataclass"}

    def test_delete(self, cache):
        key = DataKey.build("chip", "600519")
        cache.set(key, {"v": 1})
        cache.delete(key)
        assert cache.get(key) is None

    def test_stats_report_rows(self, cache):
        cache.set(DataKey.build("chip", "600519"), {"v": 1})
        cache.set(DataKey.build("chip", "300750"), {"v": 2})
        stats = cache.stats()
        assert stats["rows"] == 2
        assert stats["available"] is True

    def test_disabled_by_env(self, tmp_path, monkeypatch):
        monkeypatch.setenv("DATA_CACHE_ENABLED", "false")
        instance = DataCache(db_path=str(tmp_path / "off.db"))
        try:
            key = DataKey.build("chip", "600519")
            instance.set(key, {"v": 1})
            assert instance.get(key) is None
        finally:
            instance.close()

    def test_busy_timeout_env_override(self, tmp_path, monkeypatch):
        monkeypatch.setenv("DATA_CACHE_BUSY_TIMEOUT_MS", "1234")
        instance = DataCache(db_path=str(tmp_path / "timeout.db"))
        try:
            instance.set(DataKey.build("chip", "600519"), {"v": 1})
            row = instance._ensure_connection().execute("PRAGMA busy_timeout").fetchone()
            assert row[0] == 1234
        finally:
            instance.close()


# --------------------------------------------------------------------------
# coalescer
# --------------------------------------------------------------------------


class TestRequestCoalescer:
    def test_owner_runs_fetch_and_resolves(self):
        coalescer = RequestCoalescer()
        key = DataKey.build("chip", "600519")
        calls = []

        with coalescer.claim(key) as claim:
            assert claim.owner is True
            value = claim.run(lambda: calls.append(1) or "value")
        assert value == "value"
        assert calls == [1]

    def test_concurrent_callers_share_one_fetch(self):
        """Two callers on the same key trigger exactly one fetch."""
        coalescer = RequestCoalescer()
        key = DataKey.build("chip", "600519")
        call_count = 0
        started = threading.Event()
        release = threading.Event()
        results = []

        def work():
            with coalescer.claim(key) as claim:
                if not claim.owner:
                    return claim.result(timeout=5)

                def fetch():
                    nonlocal call_count
                    call_count += 1
                    started.set()
                    release.wait(5)
                    return "shared"

                return claim.run(fetch)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(work)
            assert started.wait(2)
            second = pool.submit(work)
            time.sleep(0.05)
            release.set()
            results.append(first.result(timeout=5))
            results.append(second.result(timeout=5))

        assert call_count == 1, "fetch must run once for identical keys"
        assert results == ["shared", "shared"]

    def test_different_params_do_not_merge(self):
        coalescer = RequestCoalescer()
        key_a = DataKey.build("daily_k", "600519", {"days": 30})
        key_b = DataKey.build("daily_k", "600519", {"days": 60})
        assert key_a.cache_key != key_b.cache_key

        with coalescer.claim(key_a) as claim_a:
            with coalescer.claim(key_b) as claim_b:
                assert claim_a.owner is True
                assert claim_b.owner is True

    def test_owner_failure_propagates_to_waiter(self):
        coalescer = RequestCoalescer()
        key = DataKey.build("chip", "600519")
        started = threading.Event()
        release = threading.Event()
        waiter_error = []

        def failing_work():
            with coalescer.claim(key) as claim:
                if not claim.owner:
                    try:
                        claim.result(timeout=5)
                    except RuntimeError as exc:
                        waiter_error.append(str(exc))
                    return
                started.set()
                release.wait(5)
                with pytest.raises(RuntimeError):
                    claim.run(lambda: (_ for _ in ()).throw(RuntimeError("upstream down")))

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(failing_work)
            assert started.wait(2)
            second = pool.submit(failing_work)
            time.sleep(0.05)
            release.set()
            first.result(timeout=5)
            second.result(timeout=5)

        assert waiter_error == ["upstream down"]

    def test_slot_is_released_after_completion(self):
        coalescer = RequestCoalescer()
        key = DataKey.build("chip", "600519")
        for _ in range(3):
            with coalescer.claim(key) as claim:
                assert claim.owner is True
                claim.run(lambda: "v")
        assert coalescer.stats["inflight"] == 0

    def test_wait_timeout_raises(self):
        coalescer = RequestCoalescer(wait_timeout_seconds=0.05)
        key = DataKey.build("chip", "600519")
        started = threading.Event()
        release = threading.Event()

        def slow_owner():
            with coalescer.claim(key) as claim:
                started.set()
                release.wait(5)
                claim.run(lambda: "late")

        with ThreadPoolExecutor(max_workers=2):
            threading.Thread(target=slow_owner, daemon=True).start()
            assert started.wait(2)

            def waiter():
                with coalescer.claim(key) as claim:
                    return claim.result()

            with pytest.raises(CoalesceTimeout):
                waiter()
            release.set()

    def test_stats_count_merges(self):
        coalescer = RequestCoalescer()
        key = DataKey.build("chip", "600519")
        started = threading.Event()
        release = threading.Event()

        def owner():
            with coalescer.claim(key) as claim:
                started.set()
                release.wait(5)
                claim.run(lambda: "v")

        thread = threading.Thread(target=owner, daemon=True)
        thread.start()
        assert started.wait(2)
        with coalescer.claim(key) as claim:
            assert claim.owner is False
        release.set()
        thread.join(timeout=5)
        assert coalescer.stats["started"] == 1
        assert coalescer.stats["merged"] == 1


# --------------------------------------------------------------------------
# queue
# --------------------------------------------------------------------------


class TestChannelQueue:
    def test_default_concurrency_is_one(self):
        queue = ChannelQueue()
        assert queue.max_concurrency == 1

    def test_same_channel_serializes(self):
        """Only one holder of a channel slot at a time."""
        queue = ChannelQueue(max_concurrency_per_source=1)
        active = 0
        max_active = 0
        lock = threading.Lock()

        def work():
            nonlocal active, max_active
            with queue.slot("sina", timeout=5):
                with lock:
                    active += 1
                    max_active = max(max_active, active)
                time.sleep(0.03)
                with lock:
                    active -= 1

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: work(), range(4)))
        assert max_active == 1

    def test_different_channels_do_not_block(self):
        queue = ChannelQueue(max_concurrency_per_source=1)
        order = []

        def work(channel, delay):
            with queue.slot(channel, timeout=5):
                order.append(f"start-{channel}")
                time.sleep(delay)
                order.append(f"end-{channel}")

        with ThreadPoolExecutor(max_workers=2) as pool:
            pool.submit(work, "sina", 0.15)
            time.sleep(0.02)
            pool.submit(work, "tencent", 0.01)

        # tencent must finish while sina is still holding its own slot.
        assert order.index("end-tencent") < order.index("end-sina")

    def test_timeout_when_slot_is_held(self):
        queue = ChannelQueue(max_concurrency_per_source=1, timeout_seconds=0.05)
        with queue.slot("sina"):
            with pytest.raises(QueueTimeout):
                with queue.slot("sina"):
                    pass

    def test_stats_track_acquisitions(self):
        queue = ChannelQueue()
        with queue.slot("tencent"):
            pass
        stats = queue.stats()
        assert stats["tencent"]["total_acquired"] == 1
        assert stats["tencent"]["in_flight"] == 0

    def test_empty_channel_rejected(self):
        queue = ChannelQueue()
        with pytest.raises(ValueError, match="channel is required"):
            with queue.slot(""):
                pass

    def test_max_concurrency_env_override(self, monkeypatch):
        monkeypatch.setenv("DATA_SERVICE_MAX_CONCURRENCY_PER_SOURCE", "2")
        assert ChannelQueue().max_concurrency == 2


# --------------------------------------------------------------------------
# rate limiter
# --------------------------------------------------------------------------


class TestChannelRateLimiter:
    def test_reads_defaults(self, monkeypatch):
        monkeypatch.delenv("SINA_RATE_LIMIT_MIN", raising=False)
        monkeypatch.delenv("SINA_RATE_LIMIT_MAX", raising=False)
        limiter = ChannelRateLimiter("sina", sleep_func=lambda _: None, clock=lambda: 0.0)
        assert limiter.min_interval == 2.0
        assert limiter.max_interval == 5.0

    def test_env_overrides_bounds(self, monkeypatch):
        monkeypatch.setenv("SINA_RATE_LIMIT_MIN", "0.5")
        monkeypatch.setenv("SINA_RATE_LIMIT_MAX", "1.5")
        limiter = ChannelRateLimiter("sina", sleep_func=lambda _: None, clock=lambda: 0.0)
        assert limiter.min_interval == 0.5
        assert limiter.max_interval == 1.5

    def test_channels_have_independent_bounds(self, monkeypatch):
        monkeypatch.setenv("SINA_RATE_LIMIT_MIN", "3.0")
        monkeypatch.setenv("SINA_RATE_LIMIT_MAX", "4.0")
        monkeypatch.setenv("TENCENT_RATE_LIMIT_MIN", "0.1")
        monkeypatch.setenv("TENCENT_RATE_LIMIT_MAX", "0.2")
        sina = ChannelRateLimiter("sina", sleep_func=lambda _: None, clock=lambda: 0.0)
        tencent = ChannelRateLimiter("tencent", sleep_func=lambda _: None, clock=lambda: 0.0)
        assert (sina.min_interval, sina.max_interval) == (3.0, 4.0)
        assert (tencent.min_interval, tencent.max_interval) == (0.1, 0.2)

    def test_acquire_sleeps_within_bounds(self):
        slept = []
        limiter = ChannelRateLimiter(
            "sina",
            min_interval_seconds=2.0,
            max_interval_seconds=5.0,
            sleep_func=slept.append,
            clock=lambda: 0.0,
        )
        limiter.acquire()
        assert len(slept) == 1
        assert 2.0 <= slept[0] <= 5.0

    def test_serializes_concurrent_callers(self):
        """Two threads must never be inside acquire() at the same time."""
        active = 0
        max_active = 0
        lock = threading.Lock()

        def slow_sleep(_seconds):
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.02)
            with lock:
                active -= 1

        limiter = ChannelRateLimiter(
            "sina",
            min_interval_seconds=0.0,
            max_interval_seconds=0.001,
            sleep_func=slow_sleep,
            clock=time.monotonic,
        )

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: limiter.acquire(), range(4)))
        assert max_active == 1, "same channel must be strictly serialized"

    def test_different_channels_are_not_serialized(self):
        registry = ChannelRateLimiterRegistry()
        sina = registry.get("sina")
        tencent = registry.get("tencent")
        assert sina is not tencent
        assert sina._state.lock is not tencent._state.lock

    def test_registry_returns_same_instance(self):
        ChannelRateLimiterRegistry.reset_instance()
        first = get_channel_limiter("tencent")
        second = get_channel_limiter("tencent")
        assert first is second

    def test_registry_keeps_channels_separate(self):
        ChannelRateLimiterRegistry.reset_instance()
        assert get_channel_limiter("sina") is not get_channel_limiter("tencent")
        assert get_channel_limiter("eastmoney") is not get_channel_limiter("tushare")

    def test_snapshot_reports_acquired(self):
        limiter = ChannelRateLimiter(
            "sina",
            min_interval_seconds=0.0,
            max_interval_seconds=0.0,
            sleep_func=lambda _: None,
            clock=lambda: 0.0,
        )
        limiter.acquire()
        limiter.acquire()
        assert limiter.snapshot()["total_acquired"] == 2

    def test_tushare_has_tighter_default_bounds(self, monkeypatch):
        for name in ("TUSHARE_RATE_LIMIT_MIN", "TUSHARE_RATE_LIMIT_MAX"):
            monkeypatch.delenv(name, raising=False)
        limiter = ChannelRateLimiter("tushare", sleep_func=lambda _: None, clock=lambda: 0.0)
        assert (limiter.min_interval, limiter.max_interval) == (1.0, 2.0)

    def test_invalid_env_falls_back_to_default(self, monkeypatch):
        monkeypatch.setenv("SINA_RATE_LIMIT_MIN", "not-a-number")
        limiter = ChannelRateLimiter("sina", sleep_func=lambda _: None, clock=lambda: 0.0)
        assert limiter.min_interval == 2.0
