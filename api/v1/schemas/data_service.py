# -*- coding: utf-8 -*-
"""Schemas for the data-service query endpoints."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class DataKeyModel(BaseModel):
    """One dataset identity."""

    data_type: str = Field(..., description="Dataset type, e.g. realtime_quote or daily_k.")
    subject: str = Field(..., description="Stock code, index canonical id, or MARKET.")
    params: Dict[str, Any] = Field(default_factory=dict, description="Extra selectors such as days.")


class DataQueryRequest(BaseModel):
    """Single dataset query."""

    data_type: str
    subject: str
    params: Dict[str, Any] = Field(default_factory=dict)
    ttl_seconds: Optional[float] = Field(default=None, description="Override the default TTL.")
    force_refresh: bool = Field(default=False, description="Bypass the cache.")


class DataBatchRequest(BaseModel):
    """Batch query, allowing the service to pick the batched path."""

    keys: List[DataKeyModel] = Field(default_factory=list)
    ttl_seconds: Optional[float] = None
    force_refresh: bool = False


class DataResultModel(BaseModel):
    """One resolved dataset."""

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
    """Service diagnostics: routes, registered datasets, cache and cache stats."""

    stats: Dict[str, Any] = Field(default_factory=dict)
    cache: Dict[str, Any] = Field(default_factory=dict)
    coalescer: Dict[str, Any] = Field(default_factory=dict)
    routes: Dict[str, Any] = Field(default_factory=dict)
    registered: List[str] = Field(default_factory=list)


__all__ = [
    "DataBatchRequest",
    "DataBatchResponse",
    "DataDescribeResponse",
    "DataKeyModel",
    "DataQueryRequest",
    "DataResultModel",
]
