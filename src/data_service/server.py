# -*- coding: utf-8 -*-
"""Standalone data-service FastAPI application.

Runs as its own container so it is the *only* process issuing upstream
requests. That makes the per-channel rate limiters and the request
coalescer system-wide guarantees instead of per-process ones.

Start with::

    uvicorn src.data_service.server:app --host 0.0.0.0 --port 8100

The container publishes no host port; only the Docker network reaches it.

Routes are declared here rather than reusing ``api.v1.endpoints.data`` on
purpose: that module imports the whole API surface (alerts, portfolio,
screening, ...) which the data service does not need and which couples it to
unrelated dependencies.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional

from src.config import setup_env

# Match ``main.py``: persist ``ENV_FILE`` (runtime.env) before cache paths resolve.
setup_env()

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from src.data_service.contracts import DataKey, DataResult
from src.data_service.service import get_data_service

logger = logging.getLogger(__name__)

DEFAULT_PORT = 8100


# --------------------------------------------------------------------------
# request / response models
# --------------------------------------------------------------------------


class DataKeyModel(BaseModel):
    data_type: str = Field(..., description="Dataset type, e.g. realtime_quote or daily_k.")
    subject: str = Field(..., description="Stock code, index canonical id, or MARKET.")
    params: Dict[str, Any] = Field(default_factory=dict)


class DataQueryRequest(BaseModel):
    data_type: str
    subject: str
    params: Dict[str, Any] = Field(default_factory=dict)
    ttl_seconds: Optional[float] = None
    force_refresh: bool = False


class DataBatchRequest(BaseModel):
    keys: List[DataKeyModel] = Field(default_factory=list)
    ttl_seconds: Optional[float] = None
    force_refresh: bool = False


class DataResultModel(BaseModel):
    cache_key: str
    data_type: str
    subject: str
    params: Dict[str, Any] = Field(default_factory=dict)
    payload: Any = None
    source: str = ""
    fallback_from: str = ""
    fetched_at: Optional[str] = None
    is_stale: bool = False
    quality: str = "ok"
    missing_fields: List[str] = Field(default_factory=list)
    error: str = ""


class DataBatchResponse(BaseModel):
    results: List[DataResultModel] = Field(default_factory=list)


class DataDescribeResponse(BaseModel):
    stats: Dict[str, Any] = Field(default_factory=dict)
    cache: Dict[str, Any] = Field(default_factory=dict)
    coalescer: Dict[str, Any] = Field(default_factory=dict)
    routes: Dict[str, Any] = Field(default_factory=dict)
    registered: List[str] = Field(default_factory=list)


def _to_model(result: DataResult) -> DataResultModel:
    return DataResultModel(
        cache_key=result.key.cache_key,
        data_type=result.key.data_type.value,
        subject=result.key.subject,
        params=dict(result.key.params),
        payload=result.payload,
        source=result.source,
        fallback_from=result.fallback_from,
        fetched_at=result.fetched_at.isoformat() if result.fetched_at else None,
        is_stale=result.is_stale,
        quality=result.quality,
        missing_fields=list(result.missing_fields),
        error=result.error,
    )


def create_data_service_app() -> FastAPI:
    """Build the standalone FastAPI app with only data-service routes."""
    app = FastAPI(
        title="DSA Data Service",
        description=(
            "Unified data access for DSA. Single outbound process: every "
            "upstream request goes through the per-channel rate limiters and "
            "the request coalescer here."
        ),
        version="1.0.0",
    )

    @app.post("/api/v1/data/query", response_model=DataResultModel)
    def query_data(payload: DataQueryRequest) -> DataResultModel:
        try:
            key = DataKey.build(payload.data_type, payload.subject, payload.params)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail={"error": "invalid_key", "message": str(exc)})
        result = get_data_service().get(
            key,
            ttl_seconds=payload.ttl_seconds,
            force_refresh=payload.force_refresh,
        )
        return _to_model(result)

    @app.post("/api/v1/data/batch", response_model=DataBatchResponse)
    def query_data_batch(payload: DataBatchRequest) -> DataBatchResponse:
        if not payload.keys:
            return DataBatchResponse(results=[])
        try:
            keys = [DataKey.build(item.data_type, item.subject, item.params) for item in payload.keys]
        except ValueError as exc:
            raise HTTPException(status_code=400, detail={"error": "invalid_key", "message": str(exc)})
        results = get_data_service().get_many(
            keys,
            ttl_seconds=payload.ttl_seconds,
            force_refresh=payload.force_refresh,
        )
        return DataBatchResponse(results=[_to_model(item) for item in results.values()])

    @app.get("/api/v1/data/describe", response_model=DataDescribeResponse)
    def describe_data_service() -> DataDescribeResponse:
        return DataDescribeResponse.model_validate(get_data_service().describe())

    @app.get("/api/health")
    def health():
        described = get_data_service().describe()
        return {
            "status": "ok",
            "service": "data-service",
            "registered": described.get("registered", []),
            "cache": described.get("cache", {}),
        }

    @app.get("/health")
    def health_alias():
        return health()

    return app


app = create_data_service_app()


def main() -> None:
    import uvicorn

    port = int(os.getenv("DATA_SERVICE_PORT", str(DEFAULT_PORT)))
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper())
    logger.info("starting data-service on 0.0.0.0:%d", port)
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")


if __name__ == "__main__":
    main()


__all__ = ["app", "create_data_service_app", "main", "DEFAULT_PORT"]
