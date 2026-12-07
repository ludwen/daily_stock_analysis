# -*- coding: utf-8 -*-
"""Sync the local industry snapshot into the DSA data directory.

The Shenwan tree and constituents are produced by an external data pipeline
(the ``my_stock`` project). This module copies that snapshot into
``data/industry/`` and can trigger a live refresh of the dynamic theme board.

Two entry points:

- :func:`sync_from_source` -- copy JSON files from a source directory
- :func:`sync_all` -- copy plus optionally refresh BK1717, then report status
"""

from __future__ import annotations

import json
import logging
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.services.industry import dynamic_themes as dt
from src.services.industry.sw_taxonomy import (
    CONSTITUENTS_FILENAME,
    REGISTRY_FILENAME,
    TREE_FILENAME,
    get_taxonomy,
    reset_taxonomy_cache,
    resolve_industry_dir,
)

logger = logging.getLogger(__name__)

REQUIRED_FILES = (TREE_FILENAME, CONSTITUENTS_FILENAME, REGISTRY_FILENAME)


@dataclass
class SyncResult:
    """Outcome of one sync run."""

    target_dir: str = ""
    copied: List[str] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    theme: Dict[str, Any] = field(default_factory=dict)
    taxonomy: Dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return bool(self.copied) and not self.missing and not self.errors

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "target_dir": self.target_dir,
            "copied": list(self.copied),
            "missing": list(self.missing),
            "errors": list(self.errors),
            "theme": dict(self.theme),
            "taxonomy": dict(self.taxonomy),
        }


def _validate_json(path: Path) -> Optional[str]:
    """Return an error string when ``path`` is not readable JSON."""
    try:
        json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return f"{path.name}: {exc}"
    return None


def sync_from_source(
    source_dir: str | Path,
    *,
    target_dir: Optional[str] = None,
    overwrite: bool = True,
) -> SyncResult:
    """Copy the three industry JSON files from ``source_dir``.

    ``overwrite=False`` keeps existing target files, which is useful when the
    DSA copy is newer than the external pipeline output.
    """
    source = Path(source_dir).expanduser()
    target = resolve_industry_dir(target_dir)
    result = SyncResult(target_dir=str(target))

    if not source.exists():
        result.errors.append(f"source dir not found: {source}")
        return result

    target.mkdir(parents=True, exist_ok=True)
    for filename in REQUIRED_FILES:
        src_path = source / filename
        if not src_path.exists():
            result.missing.append(filename)
            continue
        error = _validate_json(src_path)
        if error:
            result.errors.append(error)
            continue
        dst_path = target / filename
        if dst_path.exists() and not overwrite:
            logger.info("keeping existing %s", dst_path)
            continue
        try:
            shutil.copy2(src_path, dst_path)
            result.copied.append(filename)
        except OSError as exc:
            result.errors.append(f"{filename}: {exc}")

    if result.copied:
        reset_taxonomy_cache()
        result.taxonomy = get_taxonomy(str(target)).describe()
    return result


def sync_all(
    source_dir: Optional[str | Path] = None,
    *,
    target_dir: Optional[str] = None,
    refresh_theme: bool = False,
) -> SyncResult:
    """Copy the snapshot when a source is given, then optionally refresh BK1717."""
    if source_dir:
        result = sync_from_source(source_dir, target_dir=target_dir)
    else:
        target = resolve_industry_dir(target_dir)
        result = SyncResult(target_dir=str(target))
        reset_taxonomy_cache()
        result.taxonomy = get_taxonomy(str(target)).describe()

    if refresh_theme:
        result.theme = dt.refresh_dynamic_themes(target_dir)
        dt.reset_dynamic_theme_cache()
    else:
        themes = dt.get_dynamic_themes(target_dir)
        result.theme = {"ok": themes.is_loaded, **themes.describe()}

    return result


__all__ = [
    "REQUIRED_FILES",
    "SyncResult",
    "sync_all",
    "sync_from_source",
]
