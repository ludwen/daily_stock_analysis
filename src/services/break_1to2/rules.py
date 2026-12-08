# -*- coding: utf-8 -*-
"""Access the 断板一进二 profile rule packs shipped under ``src/data/break_1to2``.

One JSON file per float-cap tier (``profile_rules_60yi.json`` /
``profile_rules_80yi.json``), each holding two independent cohorts:

- ``d0_first`` -- first board printed on the break day, promotes the next day
- ``d1_first`` -- first board printed one day later, promotes the day after

The JSON is treated as read-only reference data: it is produced by an offline
statistics job, not edited at runtime.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

CAP_OPTIONS: tuple[int, ...] = (60, 80)
CAP_LABELS: dict[int, str] = {60: "60亿版", 80: "80亿版"}

COHORTS: tuple[str, ...] = ("d0_first", "d1_first")
DEFAULT_COHORT = "d0_first"
COHORT_LABELS: dict[str, str] = {
    "d0_first": "断板日首板（D0）",
    "d1_first": "断板次日首板（D1）",
}

RULES_DIR = Path(__file__).resolve().parents[2] / "data" / "break_1to2"


def _normalize_cap(cap_yi: Any) -> int:
    """Coerce *cap_yi* to a positive int, raising ``ValueError`` otherwise."""
    try:
        cap = int(cap_yi)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid cap_yi: {cap_yi!r} (expected int, options={CAP_OPTIONS})") from exc
    if cap <= 0:
        raise ValueError(f"invalid cap_yi: {cap} (expected positive int, options={CAP_OPTIONS})")
    return cap


def rules_path(cap_yi: int = 60) -> Path:
    """Path of the rule pack for *cap_yi*, whether or not it exists."""
    cap = _normalize_cap(cap_yi)
    return RULES_DIR / f"profile_rules_{cap}yi.json"


@lru_cache(maxsize=4)
def load_rules(cap_yi: int = 60) -> dict[str, Any]:
    """Load one rule pack; the returned dict is shared and must be read-only.

    Raises ``FileNotFoundError`` with the resolved path when the pack is
    missing: silently returning empty rules would make every candidate fail
    with a misleading "below min_score" reason.
    """
    path = rules_path(cap_yi)
    if not path.is_file():
        raise FileNotFoundError(f"break_1to2 profile rules not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def cohort_block(rules: dict[str, Any], cohort: str = DEFAULT_COHORT) -> dict[str, Any]:
    """Return the rules of one cohort, falling back to ``d0_first``."""
    block = rules.get(cohort)
    if isinstance(block, dict) and block:
        return block
    fallback = rules.get(DEFAULT_COHORT)
    return fallback if isinstance(fallback, dict) else {}


def clear_rules_cache() -> None:
    """Drop the cached packs (for tests that swap the data directory)."""
    load_rules.cache_clear()


def list_cap_variants() -> list[dict[str, Any]]:
    """Describe every available cap tier, using the ``d0_first`` block as headline."""
    variants: list[dict[str, Any]] = []
    for cap in CAP_OPTIONS:
        block = cohort_block(load_rules(cap), DEFAULT_COHORT)
        variants.append(
            {
                "cap_yi": cap,
                "label": CAP_LABELS.get(cap, f"{cap}亿版"),
                "baseline_dragon_rate": block.get("baseline_dragon_rate"),
                "min_score": block.get("min_score"),
            }
        )
    return variants


__all__ = [
    "CAP_LABELS",
    "CAP_OPTIONS",
    "COHORTS",
    "COHORT_LABELS",
    "DEFAULT_COHORT",
    "RULES_DIR",
    "clear_rules_cache",
    "cohort_block",
    "list_cap_variants",
    "load_rules",
    "rules_path",
]
