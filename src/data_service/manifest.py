# -*- coding: utf-8 -*-
"""Declarative data requirements per task type.

Replaces the hard-coded fetch order in ``src/core/pipeline.py`` with a
declaration of what each task needs. The service then resolves the list and
applies local-first caching.

Deliberately separate from ``src/services/screening/strategy.py``'s
``data_requirements`` field, which only drives UI facet filtering and does
not fetch anything.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List, Sequence, Tuple

from src.data_service.contracts import (
    MARKET_SUBJECT,
    DataRequirement,
    DataType,
)


@dataclass(frozen=True)
class TaskManifest:
    """Datasets one task type needs, in execution order."""

    task: str
    requirements: Tuple[DataRequirement, ...]

    def keys(self) -> Tuple[str, ...]:
        return tuple(req.key.cache_key for req in self.requirements)


def _requirements(items: Iterable[Tuple[DataType, bool]]) -> Tuple[DataRequirement, ...]:
    return tuple(DataRequirement.build(data_type, "{subject}", required=required) for data_type, required in items)


class ManifestRegistry:
    """Task type to requirement list, resolved per subject.

    Requirement subjects are templated with ``{subject}`` and filled in when
    :meth:`for_subject` is called, so one manifest serves every stock.
    """

    def __init__(self) -> None:
        self._manifests: Dict[str, TaskManifest] = {
            "analysis": TaskManifest(
                task="analysis",
                requirements=_requirements(
                    (
                        (DataType.DAILY_K, True),
                        (DataType.STOCK_NAME, False),
                        (DataType.REALTIME_QUOTE, False),
                        (DataType.CHIP, False),
                        (DataType.FUNDAMENTAL, False),
                        (DataType.BELONG_BOARDS, False),
                        (DataType.CONCEPT_RANK, False),
                    )
                ),
            ),
            "backtest": TaskManifest(
                task="backtest",
                requirements=_requirements(
                    (
                        (DataType.DAILY_K, True),
                        (DataType.STOCK_NAME, False),
                    )
                ),
            ),
            "market_review": TaskManifest(
                task="market_review",
                requirements=(
                    DataRequirement.build(DataType.MAIN_INDICES, MARKET_SUBJECT, required=True),
                    DataRequirement.build(DataType.MARKET_STATS, MARKET_SUBJECT, required=True),
                    DataRequirement.build(DataType.SECTOR_RANK, MARKET_SUBJECT, required=False),
                    DataRequirement.build(DataType.CONCEPT_RANK, MARKET_SUBJECT, required=False),
                ),
            ),
            "screening": TaskManifest(
                task="screening",
                requirements=(
                    DataRequirement.build(DataType.DAILY_K, "{subject}", required=True),
                    DataRequirement.build(DataType.SECTOR_RANK, MARKET_SUBJECT, required=False),
                    DataRequirement.build(DataType.REALTIME_QUOTE, "{subject}", required=False),
                ),
            ),
            "portfolio": TaskManifest(
                task="portfolio",
                requirements=_requirements(
                    (
                        (DataType.REALTIME_QUOTE, True),
                        (DataType.STOCK_NAME, False),
                    )
                ),
            ),
        }

    def task_names(self) -> Sequence[str]:
        return tuple(self._manifests.keys())

    def get(self, task: str) -> TaskManifest:
        normalized = str(task or "").strip().lower()
        manifest = self._manifests.get(normalized)
        if manifest is None:
            allowed = ", ".join(self.task_names())
            raise ValueError(f"unknown task {task!r}; allowed: {allowed}")
        return manifest

    def for_subject(self, task: str, subject: str) -> List[DataRequirement]:
        """Resolve templated requirements for one concrete subject."""
        manifest = self.get(task)
        resolved: List[DataRequirement] = []
        for requirement in manifest.requirements:
            raw_subject = requirement.key.subject
            concrete = subject if raw_subject == "{subject}" else raw_subject
            resolved.append(
                DataRequirement.build(
                    requirement.key.data_type,
                    concrete,
                    requirement.key.params,
                    required=requirement.required,
                    ttl_seconds=requirement.ttl_seconds,
                )
            )
        return resolved


_default_registry: ManifestRegistry | None = None


def get_manifest_registry() -> ManifestRegistry:
    global _default_registry
    if _default_registry is None:
        _default_registry = ManifestRegistry()
    return _default_registry


__all__ = [
    "ManifestRegistry",
    "TaskManifest",
    "get_manifest_registry",
]
