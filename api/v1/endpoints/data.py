# -*- coding: utf-8 -*-
"""Data capability and quality endpoints."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request

from api.deps import get_config_dep
from api.v1.schemas.common import ErrorResponse
from api.v1.schemas.data_capability import DataCapabilityOverviewResponse
from api.v1.schemas.data_service import (
    DataBatchRequest,
    DataBatchResponse,
    DataDescribeResponse,
    DataQueryRequest,
    DataResultModel,
)
from src.config import Config
from src.services.data_capability_service import DataCapabilityService

logger = logging.getLogger(__name__)

router = APIRouter()


def _overview_response(config: Config, *, runtime_scheduler: object = None) -> DataCapabilityOverviewResponse:
    try:
        payload = DataCapabilityService(
            config=config,
            runtime_scheduler=runtime_scheduler,
        ).get_overview()
        return DataCapabilityOverviewResponse.model_validate(payload)
    except Exception as exc:  # noqa: BLE001 - keep diagnostics fail-open at API boundary.
        logger.error("Failed to build data capability overview: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail={
                "error": "internal_error",
                "message": "Failed to build data capability overview",
            },
        )


@router.get(
    "/overview",
    response_model=DataCapabilityOverviewResponse,
    responses={500: {"model": ErrorResponse}},
    summary="Get data capability overview",
    description="Return provider capabilities, dataset quality, and source priority without exposing secrets.",
)
def get_data_overview(
    request: Request,
    config: Config = Depends(get_config_dep),
) -> DataCapabilityOverviewResponse:
    """Return the canonical read-only data overview."""
    return _overview_response(
        config,
        runtime_scheduler=getattr(request.app.state, "runtime_scheduler_service", None),
    )


@router.get(
    "/capabilities",
    response_model=DataCapabilityOverviewResponse,
    responses={500: {"model": ErrorResponse}},
    summary="Get data provider capabilities",
    description="Alias of /data/overview for clients that only need capability metadata.",
)
def get_data_capabilities(
    request: Request,
    config: Config = Depends(get_config_dep),
) -> DataCapabilityOverviewResponse:
    """Return the data overview under the capability-oriented alias."""
    return _overview_response(
        config,
        runtime_scheduler=getattr(request.app.state, "runtime_scheduler_service", None),
    )


# --------------------------------------------------------------------------
# data-service query endpoints
#
# These are called by the stock-server / stock-analyzer containers when
# DATA_SERVICE_MODE=http. They are intentionally unauthenticated: every
# participant runs on the local machine or the local Docker network, and the
# data-service container publishes no host port. See
# docs/data-service-refactor.md for the tradeoff.
# --------------------------------------------------------------------------


def _service():
    from src.data_service.service import get_data_service

    return get_data_service()


def _to_model(result) -> DataResultModel:
    from src.data_service.contracts import DataResult

    assert isinstance(result, DataResult)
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


@router.post(
    "/query",
    response_model=DataResultModel,
    responses={400: {"model": ErrorResponse}},
    summary="Resolve one dataset through the data service",
    description=(
        "Return one dataset by type and subject, honoring the cache, request "
        "coalescing and the per-dataset channel chain."
    ),
)
def query_data(payload: DataQueryRequest) -> DataResultModel:
    from src.data_service.contracts import DataKey

    try:
        key = DataKey.build(payload.data_type, payload.subject, payload.params)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": "invalid_key", "message": str(exc)})
    result = _service().get(
        key,
        ttl_seconds=payload.ttl_seconds,
        force_refresh=payload.force_refresh,
    )
    return _to_model(result)


@router.post(
    "/batch",
    response_model=DataBatchResponse,
    responses={400: {"model": ErrorResponse}},
    summary="Resolve many datasets at once",
    description=(
        "Resolve several datasets in one call. Batched dataset types such as "
        "realtime_quote issue one upstream request per channel instead of one "
        "per symbol."
    ),
)
def query_data_batch(payload: DataBatchRequest) -> DataBatchResponse:
    from src.data_service.contracts import DataKey

    if not payload.keys:
        return DataBatchResponse(results=[])
    try:
        keys = [
            DataKey.build(item.data_type, item.subject, item.params)
            for item in payload.keys
        ]
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": "invalid_key", "message": str(exc)})

    results = _service().get_many(
        keys,
        ttl_seconds=payload.ttl_seconds,
        force_refresh=payload.force_refresh,
    )
    return DataBatchResponse(results=[_to_model(item) for item in results.values()])


@router.get(
    "/describe",
    response_model=DataDescribeResponse,
    summary="Describe data service wiring",
    description="Return routes, registered datasets, cache location and runtime counters.",
)
def describe_data_service() -> DataDescribeResponse:
    return DataDescribeResponse.model_validate(_service().describe())
