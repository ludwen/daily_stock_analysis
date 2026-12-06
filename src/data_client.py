# -*- coding: utf-8 -*-
"""Client used by every consumer to read data.

Two implementations share one interface:

- :class:`HttpDataClient` talks to the standalone ``data-service`` container.
  This is the default for real deployments.
- :class:`InProcessDataClient` calls :class:`DataService` directly. Used by
  unit tests and local debugging where no container is running.

Consumers import :func:`get_data_client` and never decide the mode
themselves, so moving between in-process and HTTP needs no business change.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from src.data_service.contracts import DataKey, DataRequirement, DataResult, DataType

logger = logging.getLogger(__name__)

MODE_HTTP = "http"
MODE_INPROC = "inproc"
DEFAULT_SERVICE_URL = "http://data-service:8100"
DEFAULT_REQUEST_TIMEOUT_SECONDS = 60.0


class DataServiceUnavailable(RuntimeError):
    """Raised when the data-service container cannot be reached."""


def resolve_mode() -> str:
    """Return the configured mode, defaulting to ``http``."""
    raw = (os.getenv("DATA_SERVICE_MODE") or MODE_HTTP).strip().lower()
    if raw in (MODE_HTTP, MODE_INPROC):
        return raw
    logger.warning("unknown DATA_SERVICE_MODE=%r, defaulting to %s", raw, MODE_HTTP)
    return MODE_HTTP


def resolve_service_url() -> str:
    return (os.getenv("DATA_SERVICE_URL") or DEFAULT_SERVICE_URL).strip().rstrip("/")


def _to_result(payload: Mapping[str, Any]) -> DataResult:
    """Rebuild a :class:`DataResult` from an API payload."""
    from datetime import datetime

    params = payload.get("params") or {}
    key = DataKey.build(
        payload.get("data_type") or "",
        payload.get("subject") or "",
        params,
    )
    fetched_at_raw = payload.get("fetched_at")
    fetched_at = None
    if fetched_at_raw:
        try:
            fetched_at = datetime.fromisoformat(str(fetched_at_raw))
        except ValueError:
            fetched_at = None
    return DataResult(
        key=key,
        payload=payload.get("payload"),
        source=str(payload.get("source") or ""),
        fallback_from=str(payload.get("fallback_from") or ""),
        fetched_at=fetched_at,
        is_stale=bool(payload.get("is_stale")),
        quality=str(payload.get("quality") or "ok"),
        missing_fields=tuple(payload.get("missing_fields") or ()),
        error=str(payload.get("error") or ""),
    )


class BaseDataClient:
    """Shared interface."""

    def get(
        self,
        data_type: DataType | str,
        subject: str,
        params: Optional[Mapping[str, Any]] = None,
        *,
        ttl_seconds: Optional[float] = None,
        force_refresh: bool = False,
    ) -> DataResult:
        key = DataKey.build(data_type, subject, params)
        return self.get_key(key, ttl_seconds=ttl_seconds, force_refresh=force_refresh)

    def get_key(
        self,
        key: DataKey,
        *,
        ttl_seconds: Optional[float] = None,
        force_refresh: bool = False,
    ) -> DataResult:
        raise NotImplementedError

    def get_many(
        self,
        keys: Iterable[DataKey],
        *,
        ttl_seconds: Optional[float] = None,
        force_refresh: bool = False,
    ) -> Dict[str, DataResult]:
        raise NotImplementedError

    def run_manifest(
        self,
        requirements: Sequence[DataRequirement],
        *,
        ttl_seconds: Optional[float] = None,
    ) -> Dict[str, DataResult]:
        raise NotImplementedError

    # Convenience wrappers used by pipeline / market analyzer / screening.

    def realtime_quotes(self, stock_codes: Sequence[str]) -> Dict[str, DataResult]:
        keys = [DataKey.build(DataType.REALTIME_QUOTE, code) for code in stock_codes]
        return self.get_many(keys)

    def daily_k(self, stock_code: str, *, days: int = 30) -> DataResult:
        return self.get(DataType.DAILY_K, stock_code, {"days": days})

    def describe(self) -> Dict[str, Any]:
        raise NotImplementedError


class InProcessDataClient(BaseDataClient):
    """Calls :class:`DataService` in the same process."""

    def __init__(self, service: Any = None) -> None:
        self._service = service

    @property
    def service(self):
        if self._service is None:
            from src.data_service.service import get_data_service

            self._service = get_data_service()
        return self._service

    def get_key(self, key, *, ttl_seconds=None, force_refresh=False):
        return self.service.get(key, ttl_seconds=ttl_seconds, force_refresh=force_refresh)

    def get_many(self, keys, *, ttl_seconds=None, force_refresh=False):
        return self.service.get_many(list(keys), ttl_seconds=ttl_seconds, force_refresh=force_refresh)

    def run_manifest(self, requirements, *, ttl_seconds=None):
        return self.service.run_manifest(requirements, ttl_seconds=ttl_seconds)

    def describe(self):
        return {"mode": MODE_INPROC, **self.service.describe()}


class HttpDataClient(BaseDataClient):
    """Calls the standalone data-service container over HTTP."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        *,
        timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
        http_post=None,
        http_get=None,
    ) -> None:
        self._base_url = (base_url or resolve_service_url()).rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._http_post = http_post or self._default_post
        self._http_get = http_get or self._default_get

    @property
    def base_url(self) -> str:
        return self._base_url

    @staticmethod
    def _default_post(url: str, json_body: Any, timeout: float):
        import requests

        return requests.post(url, json=json_body, timeout=timeout)

    @staticmethod
    def _default_get(url: str, timeout: float):
        import requests

        return requests.get(url, timeout=timeout)

    def _request(self, method: str, path: str, payload: Any = None) -> Any:
        url = f"{self._base_url}{path}"
        try:
            if method == "POST":
                response = self._http_post(url, payload, self._timeout_seconds)
            else:
                response = self._http_get(url, self._timeout_seconds)
        except Exception as exc:
            logger.warning("data-service request failed: %s %s (%s)", method, url, exc)
            raise DataServiceUnavailable(str(exc)) from exc

        status = getattr(response, "status_code", 200)
        if status != 200:
            raise DataServiceUnavailable(f"data-service returned HTTP {status} for {path}")
        try:
            return response.json()
        except Exception as exc:
            raise DataServiceUnavailable(f"data-service returned invalid JSON for {path}") from exc

    def get_key(self, key, *, ttl_seconds=None, force_refresh=False):
        body = {
            "data_type": key.data_type.value,
            "subject": key.subject,
            "params": dict(key.params),
            "ttl_seconds": ttl_seconds,
            "force_refresh": force_refresh,
        }
        try:
            payload = self._request("POST", "/api/v1/data/query", body)
        except DataServiceUnavailable as exc:
            return DataResult(key=key, payload=None, error=str(exc), quality="unavailable")
        return _to_result(payload)

    def get_many(self, keys, *, ttl_seconds=None, force_refresh=False):
        key_list: List[DataKey] = list(keys)
        if not key_list:
            return {}
        body = {
            "keys": [
                {
                    "data_type": key.data_type.value,
                    "subject": key.subject,
                    "params": dict(key.params),
                }
                for key in key_list
            ],
            "ttl_seconds": ttl_seconds,
            "force_refresh": force_refresh,
        }
        try:
            payload = self._request("POST", "/api/v1/data/batch", body)
        except DataServiceUnavailable as exc:
            return {
                key.cache_key: DataResult(key=key, payload=None, error=str(exc), quality="unavailable")
                for key in key_list
            }
        items = payload.get("results") or []
        return {item["cache_key"]: _to_result(item) for item in items}

    def run_manifest(self, requirements, *, ttl_seconds=None):
        return self.get_many([req.key for req in requirements], ttl_seconds=ttl_seconds)

    def describe(self):
        try:
            payload = self._request("GET", "/api/v1/data/describe")
            return {"mode": MODE_HTTP, "base_url": self._base_url, **payload}
        except DataServiceUnavailable as exc:
            return {"mode": MODE_HTTP, "base_url": self._base_url, "available": False, "error": str(exc)}


_default_client: Optional[BaseDataClient] = None


def get_data_client() -> BaseDataClient:
    """Return the configured client (HTTP by default)."""
    global _default_client
    if _default_client is None:
        mode = resolve_mode()
        _default_client = HttpDataClient() if mode == MODE_HTTP else InProcessDataClient()
        logger.info("data client ready mode=%s", mode)
    return _default_client


def reset_data_client() -> None:
    """Drop the cached client; used by tests and config reloads."""
    global _default_client
    _default_client = None


__all__ = [
    "BaseDataClient",
    "DataServiceUnavailable",
    "HttpDataClient",
    "InProcessDataClient",
    "get_data_client",
    "reset_data_client",
    "resolve_mode",
    "resolve_service_url",
    "MODE_HTTP",
    "MODE_INPROC",
]
