"""Date-verified Eastmoney limit pools used by close snapshots."""

from dataclasses import dataclass
from datetime import date
import re

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


PROVIDER = "eastmoney"
_BASE_URL = "https://push2ex.eastmoney.com"
_POOLS = {
    "closed": ("getTopicZTPool", "fbt:asc", "lbc", 10000),
    "broken": ("getTopicZBPool", "fbt:asc", None, 5000),
    "previous": ("getYesterdayZTPool", "zs:desc", "ylbc", 5000),
    "down": ("getTopicDTPool", "fund:asc", None, 10000),
}


class LimitPoolUnavailable(ValueError):
    """The requested pool could not be verified."""


@dataclass(frozen=True)
class LimitPool:
    boards: dict[str, int | None]
    response_date: date


def fetch_limit_pool(kind: str, trade_date: date, *, corroborate_for: date | None = None) -> LimitPool:
    """Read a full pool, with an optional historical response used for corroboration only.

    Results are cached in the data service cache keyed by ``(kind, trade_date)``
    so repeated reads within one analysis run do not re-hit Eastmoney. Caching
    is best-effort: any cache failure falls through to the live request.
    """
    cached = _read_cached_pool(kind, trade_date, corroborate_for)
    if cached is not None:
        return cached
    pool = _fetch_limit_pool_live(kind, trade_date, corroborate_for)
    _write_cached_pool(kind, trade_date, corroborate_for, pool)
    return pool


def _cache_key(kind: str, trade_date: date, corroborate_for: date | None = None):
    from src.data_service.contracts import DataKey, DataType

    scope = corroborate_for.strftime("%Y%m%d") if corroborate_for else "-"
    return DataKey.build(
        DataType.LIMIT_UP_POOL,
        f"{kind}:{trade_date.strftime('%Y%m%d')}",
        {"corroborate_for": scope},
    )


def _read_cached_pool(kind: str, trade_date: date, corroborate_for: date | None):
    try:
        from src.data_service.cache import DataCache

        entry = DataCache.get_instance().get(_cache_key(kind, trade_date, corroborate_for))
        if entry is None:
            return None
        payload = entry.payload
        if not isinstance(payload, dict):
            return None
        boards = payload.get("boards") or {}
        reported = payload.get("response_date")
        if not isinstance(reported, str):
            return None
        return LimitPool(dict(boards), date.fromisoformat(reported))
    except Exception:  # noqa: BLE001 - cache is an optimisation only
        return None


def _write_cached_pool(kind: str, trade_date: date, corroborate_for: date | None, pool: LimitPool) -> None:
    try:
        from src.data_service.cache import DataCache

        # 30 minutes: a limit pool for a settled trade date does not change.
        DataCache.get_instance().set(
            _cache_key(kind, trade_date, corroborate_for),
            {"boards": dict(pool.boards), "response_date": pool.response_date.isoformat()},
            source=PROVIDER,
            ttl_seconds=1800,
        )
    except Exception:  # noqa: BLE001 - cache is an optimisation only
        pass


def _fetch_limit_pool_live(kind: str, trade_date: date, corroborate_for: date | None) -> LimitPool:
    """Issue the Eastmoney request. Unchanged behaviour from before caching."""
    endpoint, order, board_field, capacity = _POOLS[kind]
    day = trade_date.strftime("%Y%m%d")
    params = {
        "date": day, "Pageindex": 0, "pagesize": capacity, "sort": order,
        "dpt": "wz.ztzt", "ut": "7eea3edcaed734bea9cbfc24409ed989",
    }
    try:
        with requests.Session() as session:
            session.mount(_BASE_URL, HTTPAdapter(max_retries=Retry(
                total=1, backoff_factor=0.5, status_forcelist=(500, 502, 503, 504),
            )))
            response = session.get(f"{_BASE_URL}/{endpoint}", params=params, timeout=(4, 8))
            response.raise_for_status()
            payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise LimitPoolUnavailable(f"{kind} pool request failed") from exc
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or payload.get("rc") != 0:
        raise LimitPoolUnavailable(f"{kind} pool date or status could not be verified")
    rows, total = data.get("pool"), data.get("tc")
    if not isinstance(rows, list) or type(total) is not int or total != len(rows) or total >= capacity:
        raise LimitPoolUnavailable(f"{kind} pool row count could not be verified")
    reported_date = str(data.get("qdate"))
    if reported_date == day:
        response_date = trade_date
    elif (kind == "closed" and corroborate_for is not None and corroborate_for > trade_date
          and reported_date == corroborate_for.strftime("%Y%m%d") and rows):
        # The historical endpoint can echo the latest query date in qdate.
        # A nonempty response is usable only alongside the independently dated yesterday pool.
        response_date = corroborate_for
    else:
        raise LimitPoolUnavailable(f"{kind} pool date could not be verified")
    pool = {}
    for row in rows:
        code = row.get("c") if isinstance(row, dict) else None
        if not isinstance(code, str) or re.fullmatch(r"[0-9]{6}", code) is None or code in pool:
            raise LimitPoolUnavailable(f"{kind} pool contains invalid or duplicate codes")
        board = row.get(board_field) if board_field else None
        if board_field and (type(board) is not int or board < 1):
            raise LimitPoolUnavailable(f"{kind} pool contains an invalid streak")
        pool[code] = board
    return LimitPool(pool, response_date)
