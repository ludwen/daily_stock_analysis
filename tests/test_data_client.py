# -*- coding: utf-8 -*-
"""Unit tests for the data client (stage 4).

Covers mode selection, both implementations, and error degradation when the
data-service container is unreachable. No network access.
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from src.data_client import (
    MODE_HTTP,
    MODE_INPROC,
    BaseDataClient,
    DataServiceUnavailable,
    HttpDataClient,
    InProcessDataClient,
    get_data_client,
    reset_data_client,
    resolve_mode,
    resolve_service_url,
)
from src.data_service.cache import DataCache
from src.data_service.coalescer import RequestCoalescer
from src.data_service.contracts import DataKey, DataType
from src.data_service.service import DataService


@pytest.fixture(autouse=True)
def _clean_client():
    reset_data_client()
    yield
    reset_data_client()


class FakeResponse:
    def __init__(self, payload: Dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


class FakeTransport:
    """Records requests and returns canned responses."""

    def __init__(self, responses: Dict[str, Any] = None, *, raise_on=None) -> None:
        self.responses = responses or {}
        self.raise_on = raise_on
        self.calls: List[tuple] = []

    def post(self, url: str, json_body: Any, timeout: float):
        self.calls.append(("POST", url, json_body))
        if self.raise_on:
            raise self.raise_on
        path = url.split("/api/v1")[-1]
        return FakeResponse(self.responses.get(path, {}))

    def get(self, url: str, timeout: float):
        self.calls.append(("GET", url, None))
        if self.raise_on:
            raise self.raise_on
        path = url.split("/api/v1")[-1]
        return FakeResponse(self.responses.get(path, {}))


def _result_payload(data_type: str, subject: str, payload: Any, **overrides) -> Dict[str, Any]:
    base = {
        "cache_key": f"{data_type}:{subject}",
        "data_type": data_type,
        "subject": subject,
        "params": {},
        "payload": payload,
        "source": "tencent",
        "fallback_from": "",
        "fetched_at": "2026-12-05T02:00:00+00:00",
        "is_stale": False,
        "quality": "ok",
        "missing_fields": [],
        "error": "",
    }
    base.update(overrides)
    return base


# --------------------------------------------------------------------------
# mode resolution
# --------------------------------------------------------------------------


class TestModeResolution:
    def test_defaults_to_http(self, monkeypatch):
        monkeypatch.delenv("DATA_SERVICE_MODE", raising=False)
        assert resolve_mode() == MODE_HTTP

    def test_reads_inproc(self, monkeypatch):
        monkeypatch.setenv("DATA_SERVICE_MODE", "inproc")
        assert resolve_mode() == MODE_INPROC

    def test_unknown_falls_back_to_http(self, monkeypatch):
        monkeypatch.setenv("DATA_SERVICE_MODE", "bogus")
        assert resolve_mode() == MODE_HTTP

    def test_service_url_default(self, monkeypatch):
        monkeypatch.delenv("DATA_SERVICE_URL", raising=False)
        assert resolve_service_url() == "http://data-service:8100"

    def test_service_url_override_strips_trailing_slash(self, monkeypatch):
        monkeypatch.setenv("DATA_SERVICE_URL", "http://localhost:9999/")
        assert resolve_service_url() == "http://localhost:9999"

    def test_get_data_client_honors_mode(self, monkeypatch):
        monkeypatch.setenv("DATA_SERVICE_MODE", "inproc")
        assert isinstance(get_data_client(), InProcessDataClient)

    def test_get_data_client_returns_http_by_default(self, monkeypatch):
        monkeypatch.delenv("DATA_SERVICE_MODE", raising=False)
        assert isinstance(get_data_client(), HttpDataClient)


# --------------------------------------------------------------------------
# in-process client
# --------------------------------------------------------------------------


class TestInProcessClient:
    def test_get_uses_service(self, tmp_path):
        cache = DataCache(db_path=str(tmp_path / "c.db"))
        service = DataService(cache=cache, coalescer=RequestCoalescer())
        service.register_fetcher(
            DataType.CHIP,
            lambda key, channels: ({"profit_ratio": 0.8}, "eastmoney"),
        )
        client = InProcessDataClient(service=service)
        try:
            result = client.get(DataType.CHIP, "600519")
            assert result.ok is True
            assert result.payload == {"profit_ratio": 0.8}
        finally:
            cache.close()

    def test_get_many_uses_batch_path(self, tmp_path):
        cache = DataCache(db_path=str(tmp_path / "c2.db"))
        service = DataService(cache=cache, coalescer=RequestCoalescer())
        calls: List[int] = []

        class FakeBatch:
            def fetch_all(self, codes):
                calls.append(1)
                return {code: {"price": 1.0, "_source": "tencent"} for code in codes}

        service.register_batch_fetcher_factory(lambda: FakeBatch())
        client = InProcessDataClient(service=service)
        try:
            results = client.realtime_quotes(["600519", "300750"])
            assert len(results) == 2
            assert len(calls) == 1
        finally:
            cache.close()

    def test_daily_k_helper_passes_days(self, tmp_path):
        cache = DataCache(db_path=str(tmp_path / "c3.db"))
        service = DataService(cache=cache, coalescer=RequestCoalescer())
        seen: Dict[str, Any] = {}

        def fetch(key, channels):
            seen["params"] = dict(key.params)
            return ([{"close": 1.0}], "eastmoney")

        service.register_fetcher(DataType.DAILY_K, fetch)
        client = InProcessDataClient(service=service)
        try:
            client.daily_k("600519", days=45)
            assert seen["params"] == {"days": 45}
        finally:
            cache.close()

    def test_describe_reports_inproc(self, tmp_path):
        cache = DataCache(db_path=str(tmp_path / "c4.db"))
        service = DataService(cache=cache, coalescer=RequestCoalescer())
        client = InProcessDataClient(service=service)
        try:
            assert client.describe()["mode"] == MODE_INPROC
        finally:
            cache.close()


# --------------------------------------------------------------------------
# HTTP client
# --------------------------------------------------------------------------


class TestHttpClient:
    def test_get_posts_to_query_endpoint(self):
        transport = FakeTransport(
            {"/data/query": _result_payload("chip", "600519", {"v": 1})}
        )
        client = HttpDataClient(
            "http://data-service:8100",
            http_post=transport.post,
            http_get=transport.get,
        )
        result = client.get(DataType.CHIP, "600519")

        assert result.ok is True
        assert result.payload == {"v": 1}
        assert transport.calls[0][0] == "POST"
        assert transport.calls[0][1].endswith("/api/v1/data/query")
        assert transport.calls[0][2]["data_type"] == "chip"

    def test_get_many_posts_to_batch_endpoint(self):
        transport = FakeTransport(
            {
                "/data/batch": {
                    "results": [
                        _result_payload("realtime_quote", "600519", {"price": 1513.0}),
                        _result_payload("realtime_quote", "300750", {"price": 380.0}),
                    ]
                }
            }
        )
        client = HttpDataClient(
            "http://data-service:8100",
            http_post=transport.post,
            http_get=transport.get,
        )
        keys = [DataKey.build(DataType.REALTIME_QUOTE, code) for code in ("600519", "300750")]
        results = client.get_many(keys)

        assert len(results) == 2
        assert results["realtime_quote:600519"].payload == {"price": 1513.0}
        assert transport.calls[0][1].endswith("/api/v1/data/batch")
        assert len(transport.calls[0][2]["keys"]) == 2

    def test_unreachable_service_degrades(self):
        transport = FakeTransport(raise_on=ConnectionError("refused"))
        client = HttpDataClient(
            "http://data-service:8100",
            http_post=transport.post,
            http_get=transport.get,
        )
        result = client.get(DataType.CHIP, "600519")
        assert result.ok is False
        assert "refused" in result.error
        assert result.quality == "unavailable"

    def test_http_error_status_degrades(self):
        class BadTransport(FakeTransport):
            def post(self, url, json_body, timeout):
                self.calls.append(("POST", url, json_body))
                return FakeResponse({}, status_code=503)

        transport = BadTransport()
        client = HttpDataClient(
            "http://data-service:8100",
            http_post=transport.post,
            http_get=transport.get,
        )
        result = client.get(DataType.CHIP, "600519")
        assert result.ok is False
        assert "503" in result.error

    def test_get_many_degrades_every_key(self):
        transport = FakeTransport(raise_on=ConnectionError("down"))
        client = HttpDataClient(
            "http://data-service:8100",
            http_post=transport.post,
            http_get=transport.get,
        )
        keys = [DataKey.build(DataType.REALTIME_QUOTE, code) for code in ("600519", "300750")]
        results = client.get_many(keys)
        assert len(results) == 2
        assert all(item.ok is False for item in results.values())

    def test_empty_batch_makes_no_request(self):
        transport = FakeTransport()
        client = HttpDataClient(
            "http://data-service:8100",
            http_post=transport.post,
            http_get=transport.get,
        )
        assert client.get_many([]) == {}
        assert transport.calls == []

    def test_describe_calls_describe_endpoint(self):
        transport = FakeTransport(
            {"/data/describe": {"stats": {}, "cache": {}, "coalescer": {}, "routes": {}, "registered": []}}
        )
        client = HttpDataClient(
            "http://data-service:8100",
            http_post=transport.post,
            http_get=transport.get,
        )
        described = client.describe()
        assert described["mode"] == MODE_HTTP
        assert transport.calls[0][0] == "GET"

    def test_describe_reports_unavailable(self):
        transport = FakeTransport(raise_on=ConnectionError("down"))
        client = HttpDataClient(
            "http://data-service:8100",
            http_post=transport.post,
            http_get=transport.get,
        )
        described = client.describe()
        assert described["available"] is False

    def test_result_preserves_quality_and_source(self):
        transport = FakeTransport(
            {
                "/data/query": _result_payload(
                    "chip", "600519", {"v": 1}, source="tushare", quality="partial"
                )
            }
        )
        client = HttpDataClient(
            "http://data-service:8100",
            http_post=transport.post,
            http_get=transport.get,
        )
        result = client.get(DataType.CHIP, "600519")
        assert result.source == "tushare"
        assert result.quality == "partial"


class TestClientInterface:
    def test_both_implementations_share_interface(self):
        assert issubclass(HttpDataClient, BaseDataClient)
        assert issubclass(InProcessDataClient, BaseDataClient)

    def test_realtime_quotes_helper_builds_keys(self):
        transport = FakeTransport({"/data/batch": {"results": []}})
        client = HttpDataClient(
            "http://data-service:8100",
            http_post=transport.post,
            http_get=transport.get,
        )
        client.realtime_quotes(["600519"])
        sent = transport.calls[0][2]
        assert sent["keys"][0]["data_type"] == "realtime_quote"
        assert sent["keys"][0]["subject"] == "600519"
