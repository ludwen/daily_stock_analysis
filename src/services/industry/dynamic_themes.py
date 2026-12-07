# -*- coding: utf-8 -*-
"""Dynamic theme board (Eastmoney BK1717 "题材股") stored separately.

Why separate from the Shenwan tree:

- Its constituents churn frequently (the board is a running hot-theme pool),
  while Shenwan industries change at most quarterly.
- It is a concept board, not an industry level, so it has no place in the
  L1/L2/L3 hierarchy.
- Keeping it in its own file means a refresh can never corrupt the industry
  snapshot, and the two can run on different schedules.

Storage: ``data/industry/dynamic_themes.json``. The file mirrors the Shenwan
constituent shape (``code``/``name``/``market``) so consumers can treat both
sources uniformly.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

DYNAMIC_THEME_BK = "BK1717"
DYNAMIC_THEME_NAME = "题材股"
DYNAMIC_THEME_FILE = "dynamic_themes.json"
DEFAULT_REFRESH_HOURS = 24

_PUSH2_CLIST = "https://push2.eastmoney.com/api/qt/clist/get"
_UT = "8fa82fefe8754e2f9f6b563017f916f"


@dataclass
class DynamicThemes:
    """Snapshot of the dynamic theme board."""

    bk_code: str = DYNAMIC_THEME_BK
    name: str = DYNAMIC_THEME_NAME
    stocks: List[Dict[str, str]] = field(default_factory=list)
    fetched_at: str = ""
    stale: bool = False

    @property
    def is_loaded(self) -> bool:
        return bool(self.stocks)

    def flags_of(self, stock_code: str) -> Dict[str, str]:
        """Return industry-shaped flags so the theme fits the same pipeline.

        A dynamic-theme member reports ``sw_l1 = 题材股``; it deliberately does
        not claim an L2/L3 because it is not a real industry branch.
        """
        code = _normalize_code(stock_code)
        if not code:
            return {}
        if code in {item["code"] for item in self.stocks}:
            return {
                "sw_l1": DYNAMIC_THEME_NAME,
                "sw_l2": "",
                "sw_l3": DYNAMIC_THEME_NAME,
                "sw_l3_code": DYNAMIC_THEME_BK,
            }
        return {}

    def describe(self) -> Dict[str, Any]:
        return {
            "bk_code": self.bk_code,
            "name": self.name,
            "stock_count": len(self.stocks),
            "fetched_at": self.fetched_at,
            "stale": self.stale,
        }


def _normalize_code(value: Any) -> str:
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


def resolve_store_path(data_dir: Optional[str] = None) -> Path:
    """Resolve ``data/industry/dynamic_themes.json``."""
    from src.services.industry.sw_taxonomy import resolve_industry_dir

    directory = resolve_industry_dir(data_dir)
    return directory / DYNAMIC_THEME_FILE


def is_enabled() -> bool:
    raw = os.getenv("DYNAMIC_THEME_ENABLED", "true")
    return str(raw).strip().lower() not in ("false", "0", "no", "off", "disabled")


def refresh_hours() -> float:
    raw = os.getenv("DYNAMIC_THEME_REFRESH_HOURS")
    if raw is None or str(raw).strip() == "":
        return float(DEFAULT_REFRESH_HOURS)
    try:
        return max(0.0, float(str(raw).strip()))
    except (TypeError, ValueError):
        logger.warning("invalid DYNAMIC_THEME_REFRESH_HOURS=%r, using default", raw)
        return float(DEFAULT_REFRESH_HOURS)


# --------------------------------------------------------------------------
# persistence
# --------------------------------------------------------------------------


def load_dynamic_themes(data_dir: Optional[str] = None) -> DynamicThemes:
    """Read the stored snapshot. Never raises."""
    path = resolve_store_path(data_dir)
    if not path.exists():
        return DynamicThemes()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("failed to read dynamic themes %s: %s", path, exc)
        return DynamicThemes()

    stocks: List[Dict[str, str]] = []
    for row in payload.get("stocks") or []:
        code = _normalize_code(row.get("code"))
        if not code:
            continue
        stocks.append(
            {
                "code": code,
                "name": str(row.get("name") or "").strip(),
                "market": str(row.get("market") or "").strip(),
            }
        )
    return DynamicThemes(
        bk_code=str(payload.get("bk_code") or DYNAMIC_THEME_BK),
        name=str(payload.get("name") or DYNAMIC_THEME_NAME),
        stocks=stocks,
        fetched_at=str(payload.get("fetched_at") or ""),
    )


def save_dynamic_themes(themes: DynamicThemes, data_dir: Optional[str] = None) -> Path:
    """Atomically persist the snapshot."""
    path = resolve_store_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "bk_code": themes.bk_code,
        "name": themes.name,
        "fetched_at": themes.fetched_at,
        "stock_count": len(themes.stocks),
        "stocks": themes.stocks,
    }
    tmp = path.with_name(f".{path.name}.{time.time_ns()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


# --------------------------------------------------------------------------
# remote fetch
# --------------------------------------------------------------------------


def _fetch_from_eastmoney(bk_code: str) -> List[Dict[str, str]]:
    """Pull constituents of a board from ``push2 clist``.

    The endpoint caps a page at 100 rows regardless of ``pz``; page until the
    reported total is reached (the same bug that silently truncated the
    Shenwan snapshot before it was fixed).

    Falls back to ``DYNAMIC_THEME_PROXY`` (e.g. the local browser proxy) when
    the direct connection is rejected. Eastmoney blocks this host in some
    networks, and the theme board is refreshed daily, so the fallback matters.
    """
    import os

    import requests

    headers = {
        "User-Agent": "Mozilla/5.0",
        "Referer": "https://quote.eastmoney.com/",
    }
    proxy_base = (os.getenv("DYNAMIC_THEME_PROXY") or "").strip().rstrip("/")
    rows: List[Dict[str, str]] = []
    page = 1
    total = None
    while page <= 50:
        params = {
            "pn": page,
            "pz": 100,
            "po": 1,
            "np": 1,
            "fltt": 2,
            "invt": 2,
            "fid": "f12",
            "fs": f"b:{bk_code}",
            "fields": "f12,f13,f14",
            "ut": _UT,
        }
        payload = _request_page(_PUSH2_CLIST, params, headers, proxy_base)
        data = payload.get("data") or {}
        diff = data.get("diff") or []
        if isinstance(diff, dict):
            diff = list(diff.values())
        if not diff:
            break
        for item in diff:
            if not isinstance(item, dict):
                continue
            code = _normalize_code(item.get("f12"))
            if not code:
                continue
            market_flag = item.get("f13")
            rows.append(
                {
                    "code": code,
                    "name": str(item.get("f14") or "").strip(),
                    "market": "沪" if market_flag == 1 else ("深" if market_flag == 0 else ""),
                }
            )
        total = int(data.get("total") or 0)
        if total and len(rows) >= total:
            break
        page += 1
    return rows


def _request_page(url: str, params: dict, headers: dict, proxy_base: str) -> dict:
    """GET one page, retrying through ``proxy_base`` when the direct call fails."""
    import requests

    try:
        response = requests.get(url, params=params, headers=headers, timeout=12)
        response.raise_for_status()
        return response.json()
    except Exception as direct_exc:  # noqa: BLE001 - try the proxy path
        if not proxy_base:
            raise
        path = url.split("push2.eastmoney.com", 1)[-1]
        logger.info("direct push2 failed (%s), retrying via %s", direct_exc, proxy_base)
        response = requests.get(f"{proxy_base}{path}", params=params, headers=headers, timeout=20)
        response.raise_for_status()
        return response.json()


def refresh_dynamic_themes(
    data_dir: Optional[str] = None,
    *,
    bk_code: str = DYNAMIC_THEME_BK,
) -> Dict[str, Any]:
    """Fetch the board and persist it.

    Returns a small status dict. Network failure keeps the previous snapshot
    untouched and reports ``ok: False`` — the theme board must never take down
    a screening run.
    """
    if not is_enabled():
        return {"ok": False, "reason": "disabled"}
    try:
        stocks = _fetch_from_eastmoney(bk_code)
    except Exception as exc:  # noqa: BLE001 - degrade, keep old snapshot
        logger.warning("dynamic theme refresh failed for %s: %s", bk_code, exc)
        return {"ok": False, "reason": str(exc), "bk_code": bk_code}
    if not stocks:
        return {"ok": False, "reason": "empty payload", "bk_code": bk_code}

    themes = DynamicThemes(
        bk_code=bk_code,
        name=DYNAMIC_THEME_NAME,
        stocks=stocks,
        fetched_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
    path = save_dynamic_themes(themes, data_dir)
    logger.info("dynamic theme board refreshed: %s stocks=%d", bk_code, len(stocks))
    return {"ok": True, "bk_code": bk_code, "stock_count": len(stocks), "path": str(path)}


# --------------------------------------------------------------------------
# cache
# --------------------------------------------------------------------------

_cache: Dict[str, DynamicThemes] = {}
_cache_lock = threading.Lock()


def get_dynamic_themes(
    data_dir: Optional[str] = None,
    *,
    refresh: bool = False,
) -> DynamicThemes:
    """Return the cached snapshot for ``data_dir``."""
    key = str(resolve_store_path(data_dir))
    with _cache_lock:
        if refresh or key not in _cache:
            _cache[key] = load_dynamic_themes(data_dir)
        return _cache[key]


def reset_dynamic_theme_cache() -> None:
    with _cache_lock:
        _cache.clear()


__all__ = [
    "DYNAMIC_THEME_BK",
    "DYNAMIC_THEME_NAME",
    "DynamicThemes",
    "get_dynamic_themes",
    "is_enabled",
    "load_dynamic_themes",
    "refresh_dynamic_themes",
    "refresh_hours",
    "reset_dynamic_theme_cache",
    "resolve_store_path",
    "save_dynamic_themes",
]
