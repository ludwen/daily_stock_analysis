# -*- coding: utf-8 -*-
"""Shenwan (SW) industry taxonomy loader.

DSA previously had no Shenwan classification at all: every "industry" concept
came from Eastmoney BK boards, which are flat (no L1/L2/L3) and only expose
"industry" vs "concept" as a type. This module adds the SW tree from local
JSON produced by the my_stock data pipeline.

Data sources (all local, no network):

- ``申万行业分类2021完整版.json`` -- L1 31 / L2 134 / L3 346 tree
- ``申万三级行业成分股.json`` -- level-3 code -> constituent stocks
- ``申万成分拉取登记.json`` -- level-3 code <-> Eastmoney BK code

Why local files instead of ``akshare.sw_index_*``: those hit ``legulegu.com``,
which returned ``SSLEOFError`` on both direct and proxied requests in testing.
The local snapshot is complete (5637 stocks) and free of that dependency.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional

logger = logging.getLogger(__name__)

DEFAULT_INDUSTRY_DIR = "./data/industry"

TREE_FILENAME = "申万行业分类2021完整版.json"
CONSTITUENTS_FILENAME = "申万三级行业成分股.json"
REGISTRY_FILENAME = "申万成分拉取登记.json"

# The three levels carry different key names in the source JSON.
_L3_LEVELS_KEY = ("一级", "二级", "三级")


@dataclass(frozen=True)
class SwIndustry:
    """One level-3 industry with its full ancestry."""

    l1: str
    l2: str
    l3: str
    l3_code: str
    index_code: str = ""
    bk_code: str = ""
    constituent_count: int = 0
    # Ancestor codes, needed to aggregate constituents by level-1/level-2.
    l1_code: str = ""
    l2_code: str = ""

    def as_flags(self) -> Dict[str, str]:
        """Flatten to the field names the screening pipeline carries."""
        return {
            "sw_l1": self.l1,
            "sw_l2": self.l2,
            "sw_l3": self.l3,
            "sw_l3_code": self.l3_code,
        }


@dataclass
class SwTaxonomy:
    """In-memory Shenwan tree plus reverse indices.

    Built once per directory and cached; ``code_to_industry`` is a flat dict
    lookup so per-stock enrichment stays cheap.
    """

    industries: Dict[str, SwIndustry] = field(default_factory=dict)
    by_bk: Dict[str, SwIndustry] = field(default_factory=dict)
    by_l3_name: Dict[str, SwIndustry] = field(default_factory=dict)
    constituents: Dict[str, List[Dict[str, str]]] = field(default_factory=dict)
    stock_to_l3: Dict[str, str] = field(default_factory=dict)
    l1_names: List[str] = field(default_factory=list)
    l2_names: List[str] = field(default_factory=list)
    # Level-1/level-2 aggregate constituents, derived by merging every
    # level-3 descendant. Kept separate from ``constituents`` (which is keyed
    # by level-3 code) so a name collision between levels cannot shadow data.
    l2_constituents: Dict[str, List[Dict[str, str]]] = field(default_factory=dict)
    l2_codes: Dict[str, str] = field(default_factory=dict)
    l1_constituents: Dict[str, List[Dict[str, str]]] = field(default_factory=dict)
    l1_codes: Dict[str, str] = field(default_factory=dict)
    # Path keys are ``l1`` for level-1 and ``l1/l2`` for level-2; the display
    # names live here so lookups can stay keyed by the unambiguous path.
    l2_bucket_names: Dict[str, str] = field(default_factory=dict)
    l1_bucket_names: Dict[str, str] = field(default_factory=dict)
    source_dir: str = ""
    loaded_at: str = ""

    # -- lookups -----------------------------------------------------------

    @property
    def is_loaded(self) -> bool:
        return bool(self.industries)

    def industry_of(self, stock_code: str) -> Optional[SwIndustry]:
        """Return the level-3 industry a stock belongs to, if known."""
        code = _normalize_code(stock_code)
        if not code:
            return None
        l3_code = self.stock_to_l3.get(code)
        if not l3_code:
            return None
        return self.industries.get(l3_code)

    def flags_of(self, stock_code: str) -> Dict[str, str]:
        """Return ``{sw_l1, sw_l2, sw_l3, sw_l3_code}`` or empty dict.

        Empty dict (not ``None``) keeps DataFrame mapping simple: callers
        merge it into a row and missing fields stay absent.
        """
        industry = self.industry_of(stock_code)
        return industry.as_flags() if industry else {}

    def constituents_of(self, l3_code_or_name: str) -> List[Dict[str, str]]:
        """Return constituent stocks for an industry at any level.

        Accepts a level-3 code (``110101``), a level-3 name (``种子``), a
        level-2 path (``银行/股份制银行``) or a level-1 name (``银行``).
        """
        resolved = self.resolve_constituents(l3_code_or_name)
        return resolved[3] if resolved else []

    def resolve_constituents(self, token: str) -> Optional[tuple]:
        """Resolve any industry token to ``(level, name, code, stocks)``.

        ``level`` is ``l1``/``l2``/``l3``. Level-1 and level-2 return the
        merged constituent list of every level-3 descendant, which is what the
        industry page needs when a user picks a parent node.
        """
        key = str(token or "").strip()
        if not key:
            return None

        # Level-3 first: an exact code is unambiguous and cheapest to resolve.
        if key in self.constituents:
            industry = self.industries.get(key)
            name = industry.l3 if industry else key
            return ("l3", name, key, list(self.constituents[key]))

        industry = self.by_l3_name.get(key)
        if industry is not None:
            return ("l3", industry.l3, industry.l3_code, list(self.constituents.get(industry.l3_code, [])))

        industry = self.industry_by_bk(key)
        if industry is not None:
            return ("l3", industry.l3, industry.l3_code, list(self.constituents.get(industry.l3_code, [])))

        # Level-2: match by path (``l1/l2``) first, then by exact level-2 name.
        # Order matters: a bare token that is also a level-1 name ("银行") must
        # resolve to level-1, so level-1 exact-name matching runs below only
        # after a level-2 exact-name match fails.
        l2_key = key if key in self.l2_constituents else ""
        if not l2_key:
            for candidate, display in self.l2_bucket_names.items():
                if display != key:
                    continue
                # Skip when this name is also a level-1 branch name; the
                # level-1 meaning wins to keep "银行" = the whole sector.
                if key in self.l1_bucket_names.values():
                    l2_key = ""
                    break
                l2_key = candidate
                break
        if l2_key:
            return ("l2", self.l2_bucket_names.get(l2_key, key), l2_key, list(self.l2_constituents[l2_key]))

        # Level-1: match by exact branch name.
        l1_key = key if key in self.l1_constituents else ""
        if not l1_key:
            for candidate, display in self.l1_bucket_names.items():
                if display == key:
                    l1_key = candidate
                    break
        if l1_key:
            return ("l1", self.l1_bucket_names.get(l1_key, key), l1_key, list(self.l1_constituents[l1_key]))

        return None

    def industry_by_bk(self, bk_code: str) -> Optional[SwIndustry]:
        return self.by_bk.get(str(bk_code or "").strip().upper())

    def resolve_industry(self, value: str) -> Optional[SwIndustry]:
        """Resolve a user-supplied industry token.

        Accepts a level-3 code, a level-3 name, an Eastmoney BK code, or a
        level-1/level-2 name (returns the first matching level-3 entry so
        ``industry_whitelist: ["化学制药"]`` can name a whole level-2 branch).
        """
        token = str(value or "").strip()
        if not token:
            return None
        if token in self.industries:
            return self.industries[token]
        industry = self.by_l3_name.get(token)
        if industry is not None:
            return industry
        industry = self.industry_by_bk(token)
        if industry is not None:
            return industry
        for candidate in self.industries.values():
            if token in (candidate.l1, candidate.l2):
                return candidate
        return None

    def expand_whitelist(self, tokens: Optional[Iterable[str]]) -> List[str]:
        """Expand level-1/level-2 names into their level-3 names.

        ``industry_whitelist: ["化学制药"]`` must match every level-3 industry
        underneath that level-2 branch, because the filter compares against
        ``sw_l3`` by default.
        """
        expanded: List[str] = []
        seen: set[str] = set()
        for token in tokens or []:
            raw = str(token or "").strip()
            if not raw:
                continue
            matched = [
                item
                for item in self.industries.values()
                if raw in (item.l1, item.l2, item.l3, item.l3_code, item.bk_code)
            ]
            if not matched:
                # Unknown token: keep it verbatim so the filter yields no rows
                # instead of silently widening the universe.
                if raw not in seen:
                    seen.add(raw)
                    expanded.append(raw)
                continue
            for item in matched:
                if item.l3 not in seen:
                    seen.add(item.l3)
                    expanded.append(item.l3)
        return expanded

    def describe(self) -> Dict[str, Any]:
        return {
            "loaded": self.is_loaded,
            "source_dir": self.source_dir,
            "loaded_at": self.loaded_at,
            "level1_count": len(self.l1_names),
            "level2_count": len(self.l2_names),
            "level3_count": len(self.industries),
            "stock_count": len(self.stock_to_l3),
            "bk_mapped": len(self.by_bk),
            "l1_buckets": len(self.l1_constituents),
            "l2_buckets": len(self.l2_constituents),
        }


def _normalize_code(value: Any) -> str:
    """Strip exchange prefixes/suffixes; keep 6-digit codes as-is."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    lower = raw.lower()
    for prefix in ("sh", "sz", "bj"):
        if lower.startswith(prefix):
            raw = raw[len(prefix) :]
            break
    if "." in raw:
        raw = raw.split(".")[0]
    return raw.strip()


def resolve_industry_dir(override: Optional[str] = None) -> Path:
    value = (override or os.getenv("SW_INDUSTRY_DIR") or DEFAULT_INDUSTRY_DIR).strip()
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    return path


def _read_json(path: Path) -> Optional[dict]:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("failed to read industry file %s: %s", path, exc)
        return None


def _build_from_tree(tree_payload: Optional[dict], taxonomy: SwTaxonomy) -> None:
    if not tree_payload:
        return
    for level1 in tree_payload.get("tree") or []:
        l1_name = str(level1.get("name") or "").strip()
        l1_code = str(level1.get("code") or "").strip()
        if l1_name and l1_name not in taxonomy.l1_names:
            taxonomy.l1_names.append(l1_name)
        if l1_name and l1_code:
            taxonomy.l1_codes[l1_name] = l1_code
        for level2 in level1.get("children") or []:
            l2_name = str(level2.get("name") or "").strip()
            l2_code = str(level2.get("code") or "").strip()
            if l2_name and l2_name not in taxonomy.l2_names:
                taxonomy.l2_names.append(l2_name)
            if l2_name and l2_code:
                taxonomy.l2_codes[l2_name] = l2_code
            for level3 in level2.get("children") or []:
                l3_name = str(level3.get("name") or "").strip()
                l3_code = str(level3.get("code") or "").strip()
                if not l3_code or not l3_name:
                    continue
                taxonomy.industries[l3_code] = SwIndustry(
                    l1=l1_name,
                    l2=l2_name,
                    l3=l3_name,
                    l3_code=l3_code,
                    index_code=str(level3.get("index") or ""),
                    constituent_count=int(level3.get("constituents") or 0),
                    l1_code=l1_code,
                    l2_code=l2_code,
                )
                taxonomy.by_l3_name.setdefault(l3_name, taxonomy.industries[l3_code])


def _attach_constituents(payload: Optional[dict], taxonomy: SwTaxonomy) -> None:
    if not payload:
        return
    for l3_code, record in (payload.get("行业") or {}).items():
        stocks: List[Dict[str, str]] = []
        for row in record.get("成分股") or []:
            code = _normalize_code(row.get("代码"))
            if not code:
                continue
            stocks.append(
                {
                    "code": code,
                    "name": str(row.get("简称") or "").strip(),
                    "market": str(row.get("市场") or "").strip(),
                }
            )
            taxonomy.stock_to_l3.setdefault(code, l3_code)
        taxonomy.constituents[l3_code] = stocks
        industry = taxonomy.industries.get(l3_code)
        if industry is not None and not industry.constituent_count:
            taxonomy.industries[l3_code] = SwIndustry(
                l1=industry.l1,
                l2=industry.l2,
                l3=industry.l3,
                l3_code=industry.l3_code,
                index_code=industry.index_code,
                bk_code=industry.bk_code,
                constituent_count=len(stocks),
            )


def _attach_registry(payload: Optional[dict], taxonomy: SwTaxonomy) -> None:
    if not payload:
        return
    for l3_code, record in (payload.get("summary") or {}).items():
        bk = str(record.get("bk") or "").strip().upper()
        if not bk:
            continue
        industry = taxonomy.industries.get(l3_code)
        if industry is None:
            industry = SwIndustry(
                l1=str(record.get("l1") or ""),
                l2=str(record.get("l2") or ""),
                l3=str(record.get("l3") or ""),
                l3_code=l3_code,
                index_code=str(record.get("index") or ""),
                constituent_count=int(record.get("constituents") or 0),
            )
        else:
            industry = SwIndustry(
                l1=industry.l1,
                l2=industry.l2,
                l3=industry.l3,
                l3_code=industry.l3_code,
                index_code=industry.index_code or str(record.get("index") or ""),
                bk_code=bk,
                constituent_count=industry.constituent_count or int(record.get("constituents") or 0),
            )
        taxonomy.industries[l3_code] = industry
        taxonomy.by_bk[bk] = industry
        taxonomy.by_l3_name.setdefault(industry.l3, industry)


def build_taxonomy(data_dir: Optional[str] = None) -> SwTaxonomy:
    """Load the SW taxonomy from ``data_dir`` (no network access)."""
    from datetime import datetime, timezone

    directory = resolve_industry_dir(data_dir)
    taxonomy = SwTaxonomy(
        source_dir=str(directory),
        loaded_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
    if not directory.exists():
        logger.info("industry data dir missing: %s", directory)
        return taxonomy

    _build_from_tree(_read_json(directory / TREE_FILENAME), taxonomy)
    _attach_constituents(_read_json(directory / CONSTITUENTS_FILENAME), taxonomy)
    _attach_registry(_read_json(directory / REGISTRY_FILENAME), taxonomy)
    _aggregate_upper_levels(taxonomy)
    return taxonomy


def _aggregate_upper_levels(taxonomy: SwTaxonomy) -> None:
    """Derive level-2 and level-1 constituents by merging level-3 children.

    Buckets are keyed by the **full path** (``l1/l2``) rather than a bare name:
    the source JSON only assigns codes to level-3 nodes, and level-1/level-2
    names repeat across branches (a name can appear both as an L1 and an L2),
    so name-only keys would merge unrelated industries.

    A stock usually belongs to exactly one level-3 industry, but the union is
    built with a seen-set so a duplicate across branches cannot produce two
    rows. Ordering follows the level-3 insertion order from the snapshot, which
    keeps output stable across rebuilds.
    """
    l2_buckets: Dict[str, Dict[str, Dict[str, str]]] = {}
    l1_buckets: Dict[str, Dict[str, Dict[str, str]]] = {}
    l2_names: Dict[str, str] = {}
    l1_names: Dict[str, str] = {}
    for l3_code, stocks in taxonomy.constituents.items():
        industry = taxonomy.industries.get(l3_code)
        if industry is None:
            continue
        l1_key = industry.l1
        l2_key = f"{industry.l1}/{industry.l2}"
        if not l1_key or not industry.l2:
            continue
        l2_names.setdefault(l2_key, industry.l2)
        l1_names.setdefault(l1_key, industry.l1)
        l2_bucket = l2_buckets.setdefault(l2_key, {})
        l1_bucket = l1_buckets.setdefault(l1_key, {})
        for stock in stocks:
            code = stock.get("code")
            if not code:
                continue
            l2_bucket.setdefault(code, stock)
            l1_bucket.setdefault(code, stock)

    taxonomy.l2_constituents = {key: list(bucket.values()) for key, bucket in l2_buckets.items()}
    taxonomy.l1_constituents = {key: list(bucket.values()) for key, bucket in l1_buckets.items()}
    taxonomy.l2_bucket_names = l2_names
    taxonomy.l1_bucket_names = l1_names
    logger.info(
        "sw taxonomy aggregated: l1=%d l2=%d buckets",
        len(taxonomy.l1_constituents),
        len(taxonomy.l2_constituents),
    )


_cache: Dict[str, SwTaxonomy] = {}
_cache_lock = threading.Lock()


def get_taxonomy(data_dir: Optional[str] = None, *, refresh: bool = False) -> SwTaxonomy:
    """Return the cached taxonomy for ``data_dir``."""
    directory = str(resolve_industry_dir(data_dir))
    with _cache_lock:
        if refresh or directory not in _cache:
            taxonomy = build_taxonomy(directory)
            _cache[directory] = taxonomy
            logger.info(
                "sw taxonomy loaded: %s industries, %s stocks from %s",
                len(taxonomy.industries),
                len(taxonomy.stock_to_l3),
                directory,
            )
        return _cache[directory]


def reset_taxonomy_cache() -> None:
    """Drop cached taxonomies; used by tests and after a data sync."""
    with _cache_lock:
        _cache.clear()


def is_enabled() -> bool:
    raw = os.getenv("SW_INDUSTRY_ENABLED", "true")
    return str(raw).strip().lower() not in ("false", "0", "no", "off", "disabled")


__all__ = [
    "DEFAULT_INDUSTRY_DIR",
    "SwIndustry",
    "SwTaxonomy",
    "build_taxonomy",
    "get_taxonomy",
    "is_enabled",
    "reset_taxonomy_cache",
    "resolve_industry_dir",
]
