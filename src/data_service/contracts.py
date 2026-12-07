# -*- coding: utf-8 -*-
"""Data service contracts: keys, requirements, results, and type enum.

This module defines the vocabulary shared by the cache, coalescer, queue,
router, and the client. It must stay dependency-free so that it can be
imported from both the data-service process and any consumer.

Design notes:
- ``DataKey`` is the unit of caching and request coalescing. Two requests
  merge only when their keys are equal, so ``days=30`` and ``days=60`` never
  share a slot.
- ``subject`` is a normalized stock code (``600519``), an index canonical id
  (``sh000016``), or the literal ``MARKET`` for region-wide datasets.
- ``params`` is a frozen tuple of ``(name, value)`` pairs so the key stays
  hashable and its repr is stable in logs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

MARKET_SUBJECT = "MARKET"


class DataType(str, Enum):
    """Supported dataset kinds.

    Values are stable strings because they appear in ``DataKey`` reprs,
    cache rows, and API payloads.
    """

    DAILY_K = "daily_k"
    REALTIME_QUOTE = "realtime_quote"
    CHIP = "chip"
    FUNDAMENTAL = "fundamental"
    SECTOR_RANK = "sector_rank"
    CONCEPT_RANK = "concept_rank"
    MARKET_STATS = "market_stats"
    MAIN_INDICES = "main_indices"
    LIMIT_UP_POOL = "limit_up_pool"
    STOCK_NAME = "stock_name"
    BELONG_BOARDS = "belong_boards"
    # Board quotes in two distinct payload shapes. Kept separate on purpose:
    # the Eastmoney feed carries BK code / amount / rise-fall counts while the
    # push feed (Sina sector spot) only has a name and change percent. Merging
    # them into one DataType would fork the cached payload schema.
    SECTOR_QUOTE_EM = "sector_quote_em"
    SECTOR_QUOTE_PUSH = "sector_quote_push"
    # Level-3 industry constituents from the local Shenwan snapshot.
    INDUSTRY_CONSTITUENTS = "industry_constituents"
    # Historical daily K-line for one board. Payload is a list of daily bars.
    # Settled (past) trade dates are cached indefinitely; the current session
    # must always be refetched so an intraday bar is never persisted.
    BOARD_DAILY_K = "board_daily_k"
    # Per-symbol daily K-line archived by trade date. Same rule as the board
    # series: settled dates are cached forever, the current session's partial
    # bar is returned but never persisted.
    STOCK_DAILY_K = "stock_daily_k"

    @classmethod
    def coerce(cls, value: Any) -> "DataType":
        """Accept a ``DataType``, its string value, or its upper-case name."""
        if isinstance(value, cls):
            return value
        raw = str(value or "").strip()
        if not raw:
            raise ValueError("data type is required")
        try:
            return cls(raw)
        except ValueError:
            pass
        try:
            return cls[raw.upper()]
        except KeyError as exc:
            allowed = ", ".join(item.value for item in cls)
            raise ValueError(f"unknown data type {raw!r}; allowed: {allowed}") from exc


def normalize_params(params: Optional[Mapping[str, Any] | Iterable[Tuple[str, Any]]] = None) -> Tuple[Tuple[str, Any], ...]:
    """Return a hashable, stably ordered params tuple.

    ``None`` yields an empty tuple so that callers can omit params entirely.
    Mapping keys are sorted to keep the repr deterministic across calls.
    """
    if not params:
        return ()
    items = params.items() if isinstance(params, Mapping) else params
    normalized: list[Tuple[str, Any]] = []
    for raw_name, raw_value in items:
        name = str(raw_name).strip()
        if not name:
            raise ValueError("param name must not be empty")
        value = raw_value
        if isinstance(value, list):
            value = tuple(value)
        normalized.append((name, value))
    normalized.sort(key=lambda item: item[0])
    return tuple(normalized)


@dataclass(frozen=True)
class DataKey:
    """Identity of one unit of data.

    Frozen and hashable so it can key dicts, ``Future`` registries, and
    cache rows.
    """

    data_type: DataType
    subject: str
    params: Tuple[Tuple[str, Any], ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.data_type, DataType):
            object.__setattr__(self, "data_type", DataType.coerce(self.data_type))
        subject = str(self.subject or "").strip()
        if not subject:
            raise ValueError("subject is required")
        object.__setattr__(self, "subject", subject)
        object.__setattr__(self, "params", normalize_params(self.params))

    @classmethod
    def build(
        cls,
        data_type: DataType | str,
        subject: str,
        params: Optional[Mapping[str, Any] | Iterable[Tuple[str, Any]]] = None,
    ) -> "DataKey":
        return cls(data_type=DataType.coerce(data_type), subject=subject, params=normalize_params(params))

    @property
    def cache_key(self) -> str:
        """Stable string form used as the SQLite primary key."""
        return render_cache_key(self.data_type, self.subject, self.params)

    def __str__(self) -> str:  # pragma: no cover - convenience only
        return self.cache_key


def render_cache_key(
    data_type: DataType,
    subject: str,
    params: Tuple[Tuple[str, Any], ...] = (),
) -> str:
    """Render ``type:subject?k=v&k=v`` -- stable and log friendly."""
    base = f"{DataType.coerce(data_type).value}:{subject}"
    if not params:
        return base
    rendered = "&".join(f"{name}={value}" for name, value in params)
    return f"{base}?{rendered}"


@dataclass(frozen=True)
class DataRequirement:
    """One dataset a task needs.

    ``required=False`` marks a dataset whose failure should degrade the
    result instead of failing the whole task.
    """

    key: DataKey
    required: bool = True
    ttl_seconds: Optional[float] = None

    @classmethod
    def build(
        cls,
        data_type: DataType | str,
        subject: str,
        params: Optional[Mapping[str, Any] | Iterable[Tuple[str, Any]]] = None,
        *,
        required: bool = True,
        ttl_seconds: Optional[float] = None,
    ) -> "DataRequirement":
        return cls(
            key=DataKey.build(data_type, subject, params),
            required=required,
            ttl_seconds=ttl_seconds,
        )


@dataclass
class DataResult:
    """Value returned for one :class:`DataKey`.

    ``payload`` is source specific: a dict, a list of dicts, or a dataclass
    serialized via ``to_dict()``. Consumers must tolerate ``None``.
    """

    key: DataKey
    payload: Any = None
    source: str = ""
    fallback_from: str = ""
    fetched_at: Optional[datetime] = None
    is_stale: bool = False
    quality: str = "ok"
    missing_fields: Tuple[str, ...] = field(default_factory=tuple)
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.error == "" and self.payload is not None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "data_type": self.key.data_type.value,
            "subject": self.key.subject,
            "params": dict(self.key.params),
            "payload": self.payload,
            "source": self.source,
            "fallback_from": self.fallback_from,
            "fetched_at": self.fetched_at.isoformat() if self.fetched_at else None,
            "is_stale": self.is_stale,
            "quality": self.quality,
            "missing_fields": list(self.missing_fields),
            "error": self.error,
        }


__all__ = [
    "MARKET_SUBJECT",
    "DataType",
    "DataKey",
    "DataRequirement",
    "DataResult",
    "normalize_params",
    "render_cache_key",
]
