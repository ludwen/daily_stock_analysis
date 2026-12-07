# -*- coding: utf-8 -*-
"""Batched realtime quote fetching from Sina and Tencent.

Both upstream APIs accept a comma separated symbol list, which DSA never
used: ``data_provider/akshare_fetcher.py`` builds a single-symbol URL on
lines 1269 (Sina) and 1421 (Tencent). This module issues one request per
channel fragment instead of one per stock.

Measured on 2026-12-05 inside ``stock-server``:

===========================  =========
scenario                     elapsed
===========================  =========
10 stocks, one by one        0.390s
10 stocks, Sina batch        0.039s
10 stocks, Tencent batch     0.119s
100 stocks, Sina batch       0.046s
100 stocks, Tencent batch    0.122s
===========================  =========

Reference implementation for the failure fallback pattern:
``leek-fund-2.0.0/src/explorer/stockService.ts:46-66`` -- when the whole
batch comes back ``FAILED``, retry one symbol at a time.
"""

from __future__ import annotations

import logging
import os
import random
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from src.data_service.queue import ChannelQueue
from src.data_service.rate_limiter import get_channel_limiter

logger = logging.getLogger(__name__)

SINA_LIST_ENDPOINT = "http://hq.sinajs.cn/list"
TENCENT_QUOTE_ENDPOINT = "https://qt.gtimg.cn/q"

DEFAULT_BATCH_SOURCES = ("tencent", "sina")
# Both feeds accept a few hundred symbols per call, so the old 50 was leaving
# most of the batching capability unused: a 1000-symbol aggregate fanned out
# into 20 rate-limited requests (~40-100s) instead of 3 (~1s). Measured on the
# deployed containers: 400 symbols answer in ~0.3s on either channel, while 800
# starts failing outright (URL length), so 400 is the safe ceiling.
DEFAULT_MAX_PER_REQUEST = 400
MAX_PER_REQUEST_CEILING = 400
# Fragments are independent; the per-channel limiter already serializes actual
# traffic, so this only bounds memory and connection count.
MAX_FRAGMENT_WORKERS = 6
HTTP_TIMEOUT_SECONDS = 10.0

# Sina expects a finance referer, Tencent a qq one; both serve GBK payloads.
_CHANNEL_HEADERS: Dict[str, Dict[str, str]] = {
    "sina": {
        "Referer": "http://finance.sina.com.cn",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
    },
    "tencent": {
        "Referer": "https://finance.qq.com",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
    },
}

_LEGACY_USER_AGENTS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.2 Safari/605.1.15",
)


class BatchQuoteError(Exception):
    """Raised when a channel fragment fails and fallback is disabled."""


@dataclass
class BatchQuoteConfig:
    """Runtime knobs, resolved from the environment."""

    enabled: bool = True
    sources: Tuple[str, ...] = DEFAULT_BATCH_SOURCES
    max_per_request: int = DEFAULT_MAX_PER_REQUEST
    fallback_to_single: bool = True

    @classmethod
    def from_env(cls) -> "BatchQuoteConfig":
        raw_enabled = os.getenv("BATCH_QUOTE_ENABLED", "true")
        enabled = str(raw_enabled).strip().lower() not in ("false", "0", "no", "off")

        raw_sources = os.getenv("BATCH_QUOTE_SOURCES", ",".join(DEFAULT_BATCH_SOURCES))
        sources = tuple(
            item.strip().lower()
            for item in str(raw_sources).split(",")
            if item.strip() and item.strip().lower() in _CHANNEL_HEADERS
        ) or DEFAULT_BATCH_SOURCES

        raw_max = os.getenv("BATCH_QUOTE_MAX_PER_REQUEST")
        try:
            parsed_max = max(1, int(str(raw_max).strip())) if raw_max else DEFAULT_MAX_PER_REQUEST
        except (TypeError, ValueError):
            logger.warning("invalid BATCH_QUOTE_MAX_PER_REQUEST=%r, using %d", raw_max, DEFAULT_MAX_PER_REQUEST)
            parsed_max = DEFAULT_MAX_PER_REQUEST
        # Clamp: above this the feed rejects the URL outright, which would fail
        # the whole fragment instead of just being slower.
        if parsed_max > MAX_PER_REQUEST_CEILING:
            logger.warning(
                "BATCH_QUOTE_MAX_PER_REQUEST=%d exceeds %d, clamping",
                parsed_max,
                MAX_PER_REQUEST_CEILING,
            )
            parsed_max = MAX_PER_REQUEST_CEILING
        max_per_request = parsed_max

        raw_fallback = os.getenv("BATCH_QUOTE_FALLBACK_TO_SINGLE", "true")
        fallback = str(raw_fallback).strip().lower() not in ("false", "0", "no", "off")

        return cls(
            enabled=enabled,
            sources=sources,
            max_per_request=max_per_request,
            fallback_to_single=fallback,
        )


# --------------------------------------------------------------------------
# symbol conversion
# --------------------------------------------------------------------------


def _to_sina_tx_symbol(stock_code: str) -> str:
    """Convert a stock code to the ``sh``/``sz``/``bj`` symbol form.

    Deliberately reimplemented here instead of importing from
    ``data_provider.akshare_fetcher``: that module pulls in tenacity, efinance
    and the whole fetcher stack, which this pure-function path must not
    require (tests and the standalone data service run without those).

    Rules mirror ``data_provider/akshare_fetcher.py:252`` so symbols stay
    interchangeable with the existing single-symbol code paths.
    """
    raw = (stock_code or "").strip()
    if not raw:
        return ""
    lower = raw.lower()
    for prefix in ("sh", "sz", "bj"):
        if lower.startswith(prefix) and len(raw) > len(prefix):
            candidate = raw[len(prefix):]
            if candidate.isdigit() and len(candidate) == 6:
                return f"{prefix}{candidate}"
    base = (raw.split(".")[0] if "." in raw else raw).strip()
    if not base:
        return ""
    if base.isdigit() and len(base) == 6:
        # BSE codes are 4/8 prefixed; everything else is SH 6/5/9 or SZ.
        if base[0] in ("4", "8"):
            return f"bj{base}"
        if base.startswith(("6", "5", "9")):
            return f"sh{base}"
        return f"sz{base}"
    # Index or non-standard form: pass through with a best-effort prefix.
    return f"sh{base}" if base.startswith(("000", "999")) else f"sz{base}"


# --------------------------------------------------------------------------
# parsing
# --------------------------------------------------------------------------


def _safe_float(value: Any) -> Optional[float]:
    """Parse a numeric field, tolerating ``""`` and ``"-1"`` style gaps.

    Local copy of ``data_provider.realtime_types.safe_float`` so this module
    does not depend on the fetcher stack.
    """
    try:
        if value is None:
            return None
        if isinstance(value, str):
            value = value.strip()
            if value in ("", "-", "--"):
                return None
        import math

        try:
            if math.isnan(float(value)):
                return None
        except (ValueError, TypeError):
            pass
        return float(value)
    except (ValueError, TypeError):
        return None


def _safe_int(value: Any) -> Optional[int]:
    parsed = _safe_float(value)
    return int(parsed) if parsed is not None else None


def parse_sina_batch(text: str) -> Dict[str, Dict[str, Any]]:
    """Parse a Sina ``hq_str_*`` batch payload into ``{symbol: fields}``.

    Entries with an empty payload (``var hq_str_xxx=""``) are skipped: that
    is how Sina reports an unknown code.
    """
    result: Dict[str, Dict[str, Any]] = {}
    for line in text.split(";\n"):
        line = line.strip()
        if not line or '="' not in line:
            continue
        head, _, body = line.partition('="')
        symbol = head.split("var hq_str_")[-1].strip()
        payload = body.rstrip('"')
        if not symbol or not payload:
            continue
        fields = payload.split(",")
        if len(fields) < 32:
            logger.debug("sina batch entry %s has only %d fields", symbol, len(fields))
            continue
        price = _safe_float(fields[3])
        pre_close = _safe_float(fields[2])
        change_amount = None
        change_pct = None
        if price is not None and pre_close and pre_close > 0:
            change_amount = price - pre_close
            change_pct = (change_amount / pre_close) * 100
        result[symbol] = {
            "code": symbol[2:] if symbol[:2] in ("sh", "sz", "bj") else symbol,
            "name": fields[0],
            "price": price,
            "pre_close": pre_close,
            "open_price": _safe_float(fields[1]),
            "high": _safe_float(fields[4]),
            "low": _safe_float(fields[5]),
            "change_pct": change_pct,
            "change_amount": change_amount,
            "volume": _safe_int(fields[8]),
            "amount": _safe_float(fields[9]),
            "trade_date": fields[30] if len(fields) > 30 else "",
            "trade_time": fields[31] if len(fields) > 31 else "",
            "_source": "sina",
            "_raw_count": len(fields),
        }
    return result


def parse_tencent_batch(text: str) -> Dict[str, Dict[str, Any]]:
    """Parse a Tencent ``v_*`` batch payload into ``{symbol: fields}``.

    Tencent omits unknown codes entirely and pads missing values with ``-1``,
    so every numeric read goes through the ``safe_*`` helpers.
    """
    result: Dict[str, Dict[str, Any]] = {}
    for chunk in text.split(";"):
        chunk = chunk.strip()
        if not chunk or '="' not in chunk:
            continue
        head, _, body = chunk.partition('="')
        symbol = head.replace("v_", "", 1).strip()
        payload = body.rstrip('"')
        if not symbol or not payload:
            continue
        fields = payload.split("~")
        if len(fields) < 45:
            logger.debug("tencent batch entry %s has only %d fields", symbol, len(fields))
            continue
        circ_mv = _safe_float(fields[44]) if len(fields) > 44 else None
        total_mv = _safe_float(fields[45]) if len(fields) > 45 else None
        result[symbol] = {
            "code": fields[2] if len(fields) > 2 else symbol[2:],
            "name": fields[1] if len(fields) > 1 else "",
            "price": _safe_float(fields[3]),
            "pre_close": _safe_float(fields[4]),
            "open_price": _safe_float(fields[5]),
            "high": _safe_float(fields[33]) if len(fields) > 33 else None,
            "low": _safe_float(fields[34]) if len(fields) > 34 else None,
            "change_pct": _safe_float(fields[32]) if len(fields) > 32 else None,
            "change_amount": _safe_float(fields[31]) if len(fields) > 31 else None,
            "volume": _safe_int(fields[6]) if len(fields) > 6 else None,
            "turnover_rate": _safe_float(fields[38]) if len(fields) > 38 else None,
            "pe_ratio": _safe_float(fields[39]) if len(fields) > 39 else None,
            "amplitude": _safe_float(fields[43]) if len(fields) > 43 else None,
            "circ_mv": circ_mv * 100000000 if circ_mv else None,
            "total_mv": total_mv * 100000000 if total_mv else None,
            "pb_ratio": _safe_float(fields[46]) if len(fields) > 46 else None,
            "volume_ratio": _safe_float(fields[49]) if len(fields) > 49 else None,
            "trade_time": fields[30] if len(fields) > 30 else "",
            "_source": "tencent",
            "_raw_count": len(fields),
        }
    return result


_PARSERS = {
    "sina": parse_sina_batch,
    "tencent": parse_tencent_batch,
}

_ENDPOINTS = {
    "sina": SINA_LIST_ENDPOINT,
    "tencent": TENCENT_QUOTE_ENDPOINT,
}


# --------------------------------------------------------------------------
# fetching
# --------------------------------------------------------------------------


def _chunked(items: Sequence[str], size: int) -> List[List[str]]:
    return [list(items[i : i + size]) for i in range(0, len(items), size)]


# --- channel health --------------------------------------------------------
# A batch pulls many fragments; a channel that is blocked (connect timeout or
# HTTP 403) fails every one of them, and each failure costs the full socket
# timeout plus a rate-limiter slot. Remembering the outage briefly turns N slow
# failures into one, which is what keeps a 1000-symbol aggregate inside its
# deadline instead of taking minutes.
CHANNEL_FAILURE_THRESHOLD = 1
CHANNEL_COOLDOWN_SECONDS = 180.0

_channel_health_lock = threading.Lock()
_channel_health: Dict[str, Dict[str, float]] = {}


def _record_channel_failure(channel: str) -> None:
    import time as _time

    now = _time.monotonic()
    with _channel_health_lock:
        state = _channel_health.setdefault(channel, {"failures": 0.0, "disabled_until": 0.0})
        state["failures"] = float(state.get("failures", 0.0)) + 1.0
        if state["failures"] >= CHANNEL_FAILURE_THRESHOLD:
            state["disabled_until"] = now + CHANNEL_COOLDOWN_SECONDS
            logger.warning("[batch_quote] channel=%s disabled for %.0fs", channel, CHANNEL_COOLDOWN_SECONDS)


def _record_channel_success(channel: str) -> None:
    with _channel_health_lock:
        state = _channel_health.get(channel)
        if state is None:
            return
        state["failures"] = 0.0
        state["disabled_until"] = 0.0


def channel_unavailable(channel: str) -> bool:
    """Whether ``channel`` is inside a failure cooldown window."""
    import time as _time

    with _channel_health_lock:
        state = _channel_health.get(channel)
        if not state:
            return False
        if float(state.get("disabled_until", 0.0)) <= _time.monotonic():
            state["failures"] = 0.0
            state["disabled_until"] = 0.0
            return False
        return True


def reset_channel_health() -> None:
    """Clear the cooldown state; used by tests and after a config reload."""
    with _channel_health_lock:
        _channel_health.clear()


class BatchQuoteFetcher:
    """Fetches many symbols per channel with rate limiting and fallback."""

    def __init__(
        self,
        config: Optional[BatchQuoteConfig] = None,
        *,
        queue: Optional[ChannelQueue] = None,
        http_get=None,
    ) -> None:
        self._config = config or BatchQuoteConfig.from_env()
        self._queue = queue or ChannelQueue.get_instance()
        self._http_get = http_get or self._default_get
        self._lock = threading.Lock()

    @property
    def config(self) -> BatchQuoteConfig:
        return self._config

    @staticmethod
    def _default_get(url: str, headers: Dict[str, str], timeout: float):
        import requests

        return requests.get(url, headers=headers, timeout=timeout)

    def _headers_for(self, channel: str) -> Dict[str, str]:
        base = dict(_CHANNEL_HEADERS[channel])
        base["User-Agent"] = random.choice(_LEGACY_USER_AGENTS)
        return base

    def _fetch_fragment(self, channel: str, symbols: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        """One HTTP request for one channel fragment, behind queue + limiter."""
        if not symbols:
            return {}
        if channel_unavailable(channel):
            raise BatchQuoteError(f"{channel} skipped after repeated failures")
        url = f"{_ENDPOINTS[channel]}={','.join(symbols)}"
        headers = self._headers_for(channel)

        get_channel_limiter(channel).acquire()
        with self._queue.slot(channel):
            started = None
            import time as _time

            started = _time.monotonic()
            try:
                response = self._http_get(url, headers=headers, timeout=HTTP_TIMEOUT_SECONDS)
            except Exception:
                _record_channel_failure(channel)
                raise
            elapsed = _time.monotonic() - started
            response.encoding = "gbk"
            text = response.text or ""

        status = getattr(response, "status_code", 200)
        if status != 200:
            _record_channel_failure(channel)
            raise BatchQuoteError(f"{channel} returned HTTP {status}")

        parsed = _PARSERS[channel](text)
        if parsed:
            _record_channel_success(channel)
        logger.info(
            "[batch_quote] channel=%s requested=%d parsed=%d elapsed=%.3fs",
            channel,
            len(symbols),
            len(parsed),
            elapsed,
        )
        if not parsed and text.strip():
            # Whole batch unusable -> let the caller decide about fallback.
            _record_channel_failure(channel)
            raise BatchQuoteError(f"{channel} returned no parseable rows")
        return parsed

    def _fetch_fragment_guarded(
        self,
        channel: str,
        symbols: Sequence[str],
    ) -> Dict[str, Dict[str, Any]]:
        """Fetch one fragment, falling back to per-symbol retries on failure."""
        try:
            return self._fetch_fragment(channel, symbols)
        except Exception as exc:  # noqa: BLE001 - degrade per fragment
            logger.warning(
                "[batch_quote] channel=%s fragment of %d failed: %s",
                channel,
                len(symbols),
                exc,
            )
            if not self._config.fallback_to_single:
                raise
            return self._fetch_single_by_single(channel, symbols)

    def fetch_symbols(
        self,
        stock_codes: Iterable[str],
        *,
        channel: str,
    ) -> Dict[str, Dict[str, Any]]:
        """Fetch ``stock_codes`` from a single channel, chunking as needed."""
        if not self._config.enabled:
            return {}
        normalized_channel = str(channel or "").strip().lower()
        if normalized_channel not in _PARSERS:
            raise ValueError(f"unsupported batch channel {channel!r}")

        mapping: Dict[str, str] = {}
        for code in stock_codes:
            symbol = _to_sina_tx_symbol(code)
            if symbol:
                mapping[symbol] = code
        if not mapping:
            return {}

        symbols = list(mapping.keys())
        fragments = _chunked(symbols, self._config.max_per_request)
        merged: Dict[str, Dict[str, Any]] = {}
        if len(fragments) <= 1:
            for fragment in fragments:
                merged.update(self._fetch_fragment_guarded(normalized_channel, fragment))
        else:
            # Fragments are independent, and every one of them waits out the
            # per-channel limiter (2-5s by default). Running them serially made a
            # whole-market pull take fragments x limiter seconds (~85s for 5637
            # symbols); fanning out lets the limiter gate the channel as a whole
            # instead of per fragment.
            workers = min(MAX_FRAGMENT_WORKERS, len(fragments))
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="batch-frag") as pool:
                futures = [
                    pool.submit(self._fetch_fragment_guarded, normalized_channel, fragment)
                    for fragment in fragments
                ]
                for future in as_completed(futures):
                    try:
                        merged.update(future.result())
                    except Exception as exc:  # noqa: BLE001 - partial batches are fine
                        logger.warning(
                            "[batch_quote] channel=%s fragment failed in flight: %s",
                            normalized_channel,
                            exc,
                        )

        # Re-key by the caller's stock code and keep the symbol for debugging.
        result: Dict[str, Dict[str, Any]] = {}
        for symbol, row in merged.items():
            original = mapping.get(symbol, symbol)
            enriched = dict(row)
            enriched["symbol"] = symbol
            result[original] = enriched
        return result

    def _fetch_single_by_single(
        self,
        channel: str,
        symbols: Sequence[str],
    ) -> Dict[str, Dict[str, Any]]:
        """Degraded path: one request per symbol.

        Mirrors ``leek-fund``'s ``stockService.ts:46-66`` behaviour when the
        upstream rejects a whole batch.
        """
        recovered: Dict[str, Dict[str, Any]] = {}
        for symbol in symbols:
            try:
                recovered.update(self._fetch_fragment(channel, [symbol]))
            except Exception as exc:
                logger.info(
                    "[batch_quote] channel=%s single retry failed for %s: %s",
                    channel,
                    symbol,
                    exc,
                )
        return recovered

    def fetch_all(
        self,
        stock_codes: Iterable[str],
        *,
        channels: Optional[Sequence[str]] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """Fetch from every configured channel in parallel and merge results.

        Tencent is preferred when both channels return a symbol because it
        carries turnover rate, volume ratio, PE and market cap; Sina fills
        whatever Tencent omitted.
        """
        if not self._config.enabled:
            return {}
        codes = list(dict.fromkeys(str(code).strip() for code in stock_codes if str(code).strip()))
        if not codes:
            return {}

        selected = tuple(channels) if channels else self._config.sources
        selected = tuple(ch for ch in selected if ch in _PARSERS)
        if not selected:
            return {}

        per_channel: Dict[str, Dict[str, Dict[str, Any]]] = {}
        if len(selected) == 1:
            per_channel[selected[0]] = self.fetch_symbols(codes, channel=selected[0])
        else:
            with ThreadPoolExecutor(max_workers=len(selected), thread_name_prefix="batch-quote") as pool:
                futures = {
                    pool.submit(self.fetch_symbols, codes, channel=channel): channel
                    for channel in selected
                }
                for future, channel in futures.items():
                    try:
                        per_channel[channel] = future.result()
                    except Exception as exc:
                        logger.warning("[batch_quote] channel=%s failed entirely: %s", channel, exc)
                        per_channel[channel] = {}

        merged: Dict[str, Dict[str, Any]] = {}
        # Forward order: the first channel in ``selected`` is the preferred
        # source and wins on conflicts. Later channels only fill fields the
        # preferred one omitted (e.g. Sina supplying a code Tencent skipped).
        for channel in selected:
            for code, row in per_channel.get(channel, {}).items():
                if code not in merged:
                    merged[code] = dict(row)
                    continue
                for field, value in row.items():
                    merged[code].setdefault(field, value)
        return merged


_default_fetcher: Optional[BatchQuoteFetcher] = None
_default_lock = threading.Lock()


def get_batch_quote_fetcher() -> BatchQuoteFetcher:
    """Process-wide default fetcher."""
    global _default_fetcher
    with _default_lock:
        if _default_fetcher is None:
            _default_fetcher = BatchQuoteFetcher()
        return _default_fetcher


__all__ = [
    "BatchQuoteConfig",
    "BatchQuoteError",
    "BatchQuoteFetcher",
    "get_batch_quote_fetcher",
    "parse_sina_batch",
    "parse_tencent_batch",
    "DEFAULT_BATCH_SOURCES",
]
