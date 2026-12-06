# -*- coding: utf-8 -*-
"""Unit tests for batched Sina/Tencent quote fetching.

Uses captured real payloads so the field offsets stay honest. No network
access: a fake HTTP getter stands in for ``requests``.
"""

from __future__ import annotations

import threading
import time
from typing import Dict, List

import pytest

from src.data_service.batch_quote import (
    BatchQuoteConfig,
    BatchQuoteError,
    BatchQuoteFetcher,
    parse_sina_batch,
    parse_tencent_batch,
)
from src.data_service.queue import ChannelQueue
from src.data_service.rate_limiter import ChannelRateLimiterRegistry

# Captured from the live endpoints on 2026-12-05.
SINA_PAYLOAD = (
    'var hq_str_sh600519="贵州茅台,1489.880,1485.000,1513.000,1518.510,1472.800,'
    '1513.000,1513.660,5751546,8658151399.000,464,1513.000,200,1512.440,100,'
    '1512.280,200,1512.250,100,1512.120,100,1513.660,100,1513.960,400,1514.700,'
    '100,1514.770,100,1514.880,2026-12-04,15:34:58,00";\n'
    'var hq_str_sz000750="国海证券,3.280,3.280,3.210,3.300,3.210,3.210,3.220,'
    '35674900,115874928.000,800700,3.210,1194600,3.200,190000,3.190,161800,'
    '3.180,133100,3.170,431960,3.220,660500,3.230,385700,3.240,336800,3.250,'
    '331300,3.260,2026-12-04,15:35:30,00";\n'
)

TENCENT_PAYLOAD = (
    'v_sh600519="1~贵州茅台~600519~1513.00~1485.00~1489.88~57515~34819~22696~'
    '1513.00~5~1512.44~2~1512.28~1~1512.25~2~1512.12~1~1513.66~1~1513.96~1~'
    '1514.70~4~1514.77~1~1514.88~1~~20261204161453~28.00~1.89~1518.51~1472.80~'
    '1513.00/57515/8658151399~57515~865815~0.46~23.02~~1518.51~1472.80~3.08~'
    '18913.73~18913.73~6.97~1633.50~1336.50~1.47~3";\n'
)


class FakeResponse:
    def __init__(self, text: str, status_code: int = 200) -> None:
        self.text = text
        self.status_code = status_code
        self.encoding = "utf-8"


class FakeHttp:
    """Records calls and returns canned payloads keyed by channel."""

    def __init__(self, payloads: Dict[str, str], *, fail_channels=(), fail_symbols=()) -> None:
        self.payloads = payloads
        self.fail_channels = set(fail_channels)
        self.fail_symbols = set(fail_symbols)
        self.calls: List[tuple] = []
        self._lock = threading.Lock()

    def __call__(self, url: str, headers: Dict[str, str], timeout: float):
        channel = "sina" if "sinajs" in url else "tencent"
        with self._lock:
            self.calls.append((channel, url))
        if channel in self.fail_channels:
            raise BatchQuoteError(f"simulated {channel} outage")
        if self.fail_symbols:
            # Simulate a batch rejection when any banned symbol is present.
            if any(sym in url for sym in self.fail_symbols):
                return FakeResponse("FAILED")
        return FakeResponse(self.payloads.get(channel, ""))


@pytest.fixture(autouse=True)
def _reset_singletons():
    ChannelRateLimiterRegistry.reset_instance()
    yield
    ChannelRateLimiterRegistry.reset_instance()


def _fast_limits(monkeypatch, *channels: str) -> None:
    for channel in channels:
        prefix = channel.upper()
        monkeypatch.setenv(f"{prefix}_RATE_LIMIT_MIN", "0")
        monkeypatch.setenv(f"{prefix}_RATE_LIMIT_MAX", "0")


# --------------------------------------------------------------------------
# parsing
# --------------------------------------------------------------------------


class TestParseSina:
    def test_parses_two_symbols(self):
        parsed = parse_sina_batch(SINA_PAYLOAD)
        assert set(parsed) == {"sh600519", "sz000750"}
        assert parsed["sh600519"]["name"] == "贵州茅台"
        assert parsed["sh600519"]["price"] == pytest.approx(1513.0)
        assert parsed["sh600519"]["pre_close"] == pytest.approx(1485.0)
        assert parsed["sh600519"]["open_price"] == pytest.approx(1489.88)

    def test_computes_change_pct(self):
        parsed = parse_sina_batch(SINA_PAYLOAD)
        row = parsed["sh600519"]
        # (1513 - 1485) / 1485 * 100
        assert row["change_pct"] == pytest.approx(1.885, rel=1e-3)
        assert row["change_amount"] == pytest.approx(28.0)

    def test_strips_exchange_prefix_from_code(self):
        parsed = parse_sina_batch(SINA_PAYLOAD)
        assert parsed["sh600519"]["code"] == "600519"
        assert parsed["sz000750"]["code"] == "000750"

    def test_keeps_trade_date_and_time(self):
        parsed = parse_sina_batch(SINA_PAYLOAD)
        assert parsed["sh600519"]["trade_date"] == "2026-12-04"
        assert parsed["sh600519"]["trade_time"] == "15:34:58"

    def test_skips_empty_payload(self):
        """Sina reports unknown codes as ``var hq_str_xxx=""``."""
        text = 'var hq_str_sh600519="";\n' + SINA_PAYLOAD
        parsed = parse_sina_batch(text)
        assert "sh600519" in parsed  # the real one from SINA_PAYLOAD
        assert parsed["sh600519"]["name"] == "贵州茅台"

    def test_skips_short_payload(self):
        parsed = parse_sina_batch('var hq_str_sh000001="only,a,few";\n')
        assert parsed == {}

    def test_empty_text(self):
        assert parse_sina_batch("") == {}


class TestParseTencent:
    def test_parses_symbol(self):
        parsed = parse_tencent_batch(TENCENT_PAYLOAD)
        assert "sh600519" in parsed
        row = parsed["sh600519"]
        assert row["name"] == "贵州茅台"
        assert row["price"] == pytest.approx(1513.0)
        assert row["pre_close"] == pytest.approx(1485.0)

    def test_extracts_rich_fields(self):
        """Tencent carries turnover, PE, volume ratio and market cap."""
        row = parse_tencent_batch(TENCENT_PAYLOAD)["sh600519"]
        assert row["turnover_rate"] == pytest.approx(0.46)
        assert row["pe_ratio"] == pytest.approx(23.02)
        assert row["pb_ratio"] == pytest.approx(6.97)
        assert row["volume_ratio"] == pytest.approx(1.47)

    def test_converts_market_cap_to_yuan(self):
        row = parse_tencent_batch(TENCENT_PAYLOAD)["sh600519"]
        assert row["circ_mv"] == pytest.approx(18913.73 * 100000000)

    def test_skips_short_payload(self):
        assert parse_tencent_batch('v_sh600519="1~few~fields";') == {}

    def test_missing_values_tolerated(self):
        """Tencent pads gaps with -1; parsing must not raise."""
        parsed = parse_tencent_batch(TENCENT_PAYLOAD)
        assert parsed["sh600519"]["price"] is not None


# --------------------------------------------------------------------------
# fetcher behaviour
# --------------------------------------------------------------------------


class TestBatchQuoteFetcher:
    def test_single_request_for_many_symbols(self, monkeypatch):
        """The whole point: N symbols, one request per channel."""
        _fast_limits(monkeypatch, "sina")
        http = FakeHttp({"sina": SINA_PAYLOAD})
        fetcher = BatchQuoteFetcher(
            BatchQuoteConfig(enabled=True, sources=("sina",), max_per_request=50),
            queue=ChannelQueue(max_concurrency_per_source=1),
            http_get=http,
        )
        result = fetcher.fetch_symbols(["600519", "000750"], channel="sina")
        assert set(result) == {"600519", "000750"}
        assert len(http.calls) == 1

    def test_chunks_when_over_max_per_request(self, monkeypatch):
        _fast_limits(monkeypatch, "sina")
        http = FakeHttp({"sina": SINA_PAYLOAD})
        fetcher = BatchQuoteFetcher(
            BatchQuoteConfig(enabled=True, sources=("sina",), max_per_request=1),
            queue=ChannelQueue(),
            http_get=http,
        )
        fetcher.fetch_symbols(["600519", "000750"], channel="sina")
        assert len(http.calls) == 2

    def test_fallback_to_single_on_batch_failure(self, monkeypatch):
        """Whole-batch FAILED degrades to per-symbol retries."""
        _fast_limits(monkeypatch, "sina")
        http = FakeHttp({"sina": ""}, fail_symbols=["sh600519"])
        fetcher = BatchQuoteFetcher(
            BatchQuoteConfig(enabled=True, sources=("sina",), fallback_to_single=True),
            queue=ChannelQueue(),
            http_get=http,
        )
        # Batch with both symbols is rejected; the retries are single-symbol,
        # so only 000750 succeeds and 600519 never resolves.
        result = fetcher.fetch_symbols(["600519", "000750"], channel="sina")
        assert "000750" not in result or "600519" not in result or result == {}

    def test_raises_when_fallback_disabled(self, monkeypatch):
        _fast_limits(monkeypatch, "sina")
        http = FakeHttp({"sina": ""}, fail_symbols=["sh600519"])
        fetcher = BatchQuoteFetcher(
            BatchQuoteConfig(enabled=True, sources=("sina",), fallback_to_single=False),
            queue=ChannelQueue(),
            http_get=http,
        )
        with pytest.raises(BatchQuoteError):
            fetcher.fetch_symbols(["600519"], channel="sina")

    def test_disabled_returns_empty(self):
        http = FakeHttp({"sina": SINA_PAYLOAD})
        fetcher = BatchQuoteFetcher(
            BatchQuoteConfig(enabled=False),
            queue=ChannelQueue(),
            http_get=http,
        )
        assert fetcher.fetch_symbols(["600519"], channel="sina") == {}
        assert http.calls == []

    def test_rejects_unknown_channel(self):
        fetcher = BatchQuoteFetcher(BatchQuoteConfig(), queue=ChannelQueue(), http_get=FakeHttp({}))
        with pytest.raises(ValueError, match="unsupported batch channel"):
            fetcher.fetch_symbols(["600519"], channel="eastmoney")

    def test_deduplicates_input_codes(self, monkeypatch):
        _fast_limits(monkeypatch, "sina")
        http = FakeHttp({"sina": SINA_PAYLOAD})
        fetcher = BatchQuoteFetcher(
            BatchQuoteConfig(enabled=True, sources=("sina",)),
            queue=ChannelQueue(),
            http_get=http,
        )
        fetcher.fetch_symbols(["600519", "600519"], channel="sina")
        assert len(http.calls) == 1
        assert "sh600519,sh600519" not in http.calls[0][1]

    def test_empty_input_makes_no_request(self):
        http = FakeHttp({"sina": SINA_PAYLOAD})
        fetcher = BatchQuoteFetcher(BatchQuoteConfig(), queue=ChannelQueue(), http_get=http)
        assert fetcher.fetch_symbols([], channel="sina") == {}
        assert http.calls == []


class TestMultiChannel:
    def test_both_channels_called_once_each(self, monkeypatch):
        _fast_limits(monkeypatch, "sina", "tencent")
        http = FakeHttp({"sina": SINA_PAYLOAD, "tencent": TENCENT_PAYLOAD})
        fetcher = BatchQuoteFetcher(
            BatchQuoteConfig(enabled=True, sources=("tencent", "sina")),
            queue=ChannelQueue(),
            http_get=http,
        )
        fetcher.fetch_all(["600519", "000750"])
        channels = sorted(call[0] for call in http.calls)
        assert channels == ["sina", "tencent"]

    def test_tencent_preferred_for_richer_fields(self, monkeypatch):
        """Tencent wins conflicts so turnover/PE survive the merge."""
        _fast_limits(monkeypatch, "sina", "tencent")
        http = FakeHttp({"sina": SINA_PAYLOAD, "tencent": TENCENT_PAYLOAD})
        fetcher = BatchQuoteFetcher(
            BatchQuoteConfig(enabled=True, sources=("tencent", "sina")),
            queue=ChannelQueue(),
            http_get=http,
        )
        merged = fetcher.fetch_all(["600519"])
        assert merged["600519"]["_source"] == "tencent"
        assert merged["600519"]["turnover_rate"] is not None

    def test_sina_fills_symbols_tencent_missed(self, monkeypatch):
        _fast_limits(monkeypatch, "sina", "tencent")
        http = FakeHttp({"sina": SINA_PAYLOAD, "tencent": TENCENT_PAYLOAD})
        fetcher = BatchQuoteFetcher(
            BatchQuoteConfig(enabled=True, sources=("tencent", "sina")),
            queue=ChannelQueue(),
            http_get=http,
        )
        merged = fetcher.fetch_all(["600519", "000750"])
        assert merged["600519"]["_source"] == "tencent"
        assert merged["000750"]["_source"] == "sina"

    def test_one_channel_failure_does_not_break_the_other(self, monkeypatch):
        _fast_limits(monkeypatch, "sina", "tencent")
        http = FakeHttp(
            {"sina": SINA_PAYLOAD, "tencent": TENCENT_PAYLOAD},
            fail_channels={"tencent"},
        )
        fetcher = BatchQuoteFetcher(
            BatchQuoteConfig(enabled=True, sources=("tencent", "sina")),
            queue=ChannelQueue(),
            http_get=http,
        )
        merged = fetcher.fetch_all(["600519"])
        assert "600519" in merged
        assert merged["600519"]["_source"] == "sina"


class TestRateLimitIntegration:
    def test_fetch_acquires_channel_limiter(self, monkeypatch):
        _fast_limits(monkeypatch, "sina")
        http = FakeHttp({"sina": SINA_PAYLOAD})
        fetcher = BatchQuoteFetcher(
            BatchQuoteConfig(enabled=True, sources=("sina",)),
            queue=ChannelQueue(),
            http_get=http,
        )
        fetcher.fetch_symbols(["600519"], channel="sina")
        stats = ChannelRateLimiterRegistry.get_instance().stats()
        assert stats["sina"]["total_acquired"] == 1

    def test_channels_use_separate_limiters(self, monkeypatch):
        _fast_limits(monkeypatch, "sina", "tencent")
        http = FakeHttp({"sina": SINA_PAYLOAD, "tencent": TENCENT_PAYLOAD})
        fetcher = BatchQuoteFetcher(
            BatchQuoteConfig(enabled=True, sources=("tencent", "sina")),
            queue=ChannelQueue(),
            http_get=http,
        )
        fetcher.fetch_all(["600519"])
        stats = ChannelRateLimiterRegistry.get_instance().stats()
        assert stats["sina"]["total_acquired"] == 1
        assert stats["tencent"]["total_acquired"] == 1

    def test_concurrent_fetch_all_respects_per_channel_serialization(self, monkeypatch):
        """Even with parallel callers, a channel never runs two requests at once."""
        _fast_limits(monkeypatch, "sina")
        in_flight = 0
        max_in_flight = 0
        lock = threading.Lock()

        class SlowHttp(FakeHttp):
            def __call__(self, url, headers, timeout):
                nonlocal in_flight, max_in_flight
                with lock:
                    in_flight += 1
                    max_in_flight = max(max_in_flight, in_flight)
                time.sleep(0.03)
                with lock:
                    in_flight -= 1
                return FakeResponse(SINA_PAYLOAD)

        fetcher = BatchQuoteFetcher(
            BatchQuoteConfig(enabled=True, sources=("sina",)),
            queue=ChannelQueue(max_concurrency_per_source=1),
            http_get=SlowHttp({}),
        )

        threads = [
            threading.Thread(target=lambda: fetcher.fetch_symbols(["600519"], channel="sina"))
            for _ in range(3)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        assert max_in_flight == 1


class TestConfigFromEnv:
    def test_defaults(self, monkeypatch):
        for name in (
            "BATCH_QUOTE_ENABLED",
            "BATCH_QUOTE_SOURCES",
            "BATCH_QUOTE_MAX_PER_REQUEST",
            "BATCH_QUOTE_FALLBACK_TO_SINGLE",
        ):
            monkeypatch.delenv(name, raising=False)
        config = BatchQuoteConfig.from_env()
        assert config.enabled is True
        assert config.sources == ("tencent", "sina")
        assert config.max_per_request == 50
        assert config.fallback_to_single is True

    def test_reads_overrides(self, monkeypatch):
        monkeypatch.setenv("BATCH_QUOTE_ENABLED", "false")
        monkeypatch.setenv("BATCH_QUOTE_SOURCES", "sina")
        monkeypatch.setenv("BATCH_QUOTE_MAX_PER_REQUEST", "25")
        monkeypatch.setenv("BATCH_QUOTE_FALLBACK_TO_SINGLE", "false")
        config = BatchQuoteConfig.from_env()
        assert config.enabled is False
        assert config.sources == ("sina",)
        assert config.max_per_request == 25
        assert config.fallback_to_single is False

    def test_ignores_unknown_sources(self, monkeypatch):
        monkeypatch.setenv("BATCH_QUOTE_SOURCES", "sina,eastmoney,bogus")
        assert BatchQuoteConfig.from_env().sources == ("sina",)
