# -*- coding: utf-8 -*-
"""Background warmer for board daily series.

Why this exists
---------------
Eastmoney's board kline host is unreachable from some networks, so a board
series falls back to equal-weight aggregating its members. That is correct but
expensive: 346 Shenwan level-3 industries x ~60 members is ~20k stock-daily
reads on a cold cache. Doing that on the request path would hold a page for
minutes, which is exactly the "always timing out" complaint this change set
addresses.

So the request path only resolves a small, high-signal slice of boards (largest
turnover first) and reports the rest as ``metrics_available=false``. This module
fills the remainder in the background, a few boards per tick, so the second and
later page loads see progressively more metrics without ever waiting.

Both the stock-daily reads and the resulting board series are cached by trade
date, so warming is one-off per session: a warm board costs a cache read.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

# Boards resolved per tick. Small on purpose: warming must never compete with a
# user request for the per-channel rate limiters.
DEFAULT_TICK_BOARDS = 6
# Seconds between ticks.
DEFAULT_TICK_INTERVAL = 8.0
# Upper bound so a permanently failing source cannot retry forever.
MAX_ATTEMPTS_PER_BOARD = 2

_lock = threading.Lock()
_state: Dict[str, Any] = {
    "started": False,
    "enabled": False,
    "pending": [],
    "done": 0,
    "failed": 0,
    "last_error": "",
    "last_run_at": 0.0,
    "running": False,
}
_thread: Optional[threading.Thread] = None


def _enabled() -> bool:
    raw = os.getenv("BOARD_HISTORY_WARMER_ENABLED", "true")
    return str(raw).strip().lower() not in ("false", "0", "no", "off")


def is_disabled_for_tests() -> bool:
    """Whether warming must stay off because a test runner is active.

    Warming spawns a daemon thread that reads the real cache DB and hits the
    network. Under pytest that outlives the test that scheduled it and leaks
    into later tests, so it must not start at all.
    """
    return "PYTEST_CURRENT_TEST" in os.environ


def _tick_boards() -> int:
    raw = os.getenv("BOARD_HISTORY_WARMER_BATCH")
    try:
        return max(1, int(str(raw).strip())) if raw else DEFAULT_TICK_BOARDS
    except (TypeError, ValueError):
        return DEFAULT_TICK_BOARDS


def _tick_interval() -> float:
    raw = os.getenv("BOARD_HISTORY_WARMER_INTERVAL_SEC")
    try:
        return max(1.0, float(str(raw).strip())) if raw else DEFAULT_TICK_INTERVAL
    except (TypeError, ValueError):
        return DEFAULT_TICK_INTERVAL


def schedule(bk_codes: Sequence[str]) -> None:
    """Queue boards for background warming and start the worker if needed.

    Duplicates and already-finished boards are ignored, so repeated page loads
    do not reset progress. Safe to call from any thread.
    """
    if not _enabled() or is_disabled_for_tests():
        return
    codes = [str(code).strip().upper() for code in bk_codes if str(code).strip()]
    if not codes:
        return

    with _lock:
        known = set(_state["pending"]) | set(_state.get("finished") or ())
        added = [code for code in codes if code not in known]
        if not added:
            return
        _state["pending"].extend(added)
        _state["enabled"] = True
        if _state["running"]:
            return
        _state["running"] = True

    _ensure_thread()


def _ensure_thread() -> None:
    global _thread
    with _lock:
        if _thread is not None and _thread.is_alive():
            return
        thread = threading.Thread(target=_worker, name="board-history-warmer", daemon=True)
        thread.start()
        _thread = thread
        logger.info("board history warmer started")


def _worker() -> None:
    """Drain the queue in small ticks. Never raises out of the thread."""
    try:
        while True:
            with _lock:
                pending: List[str] = _state["pending"]
                if not pending:
                    _state["running"] = False
                    return
                batch = pending[: _tick_boards()]
                del pending[: len(batch)]
            _warm(batch)
            time.sleep(_tick_interval())
    except Exception as exc:  # noqa: BLE001 - a warmer must never crash the app
        logger.warning("board history warmer stopped: %s", exc)
        with _lock:
            _state["running"] = False
            _state["last_error"] = str(exc)


def _warm(codes: List[str]) -> None:
    """Resolve one batch of boards, updating counters only."""
    try:
        from src.services.industry.board_metrics import build_board_multi_period

        result = build_board_multi_period(codes, limit=60, budget_seconds=30.0)
    except Exception as exc:  # noqa: BLE001 - keep warming the rest
        logger.warning("board history warm batch failed: %s", exc)
        with _lock:
            _state["failed"] += len(codes)
            _state["last_error"] = str(exc)
            _state["last_run_at"] = time.time()
        return

    resolved = len((result or {}).get("series") or {})
    with _lock:
        _state["done"] += resolved
        _state["failed"] += max(0, len(codes) - resolved)
        _state["last_run_at"] = time.time()
        finished = _state.setdefault("finished", [])
        finished.extend(codes)
        # Keep the finished ledger bounded; boards cycle by trade date anyway.
        if len(finished) > 4000:
            del finished[:2000]
        _state["last_error"] = str((result or {}).get("source_note") or "")


def stats() -> Dict[str, Any]:
    """Progress snapshot for the diagnostics endpoint."""
    with _lock:
        return {
            "enabled": bool(_state["enabled"]),
            "running": bool(_state["running"]),
            "pending": len(_state["pending"]),
            "done": int(_state["done"]),
            "failed": int(_state["failed"]),
            "last_run_at": float(_state["last_run_at"]),
            "last_error": str(_state["last_error"]),
        }


def reset() -> None:
    """Clear progress; used by tests."""
    with _lock:
        _state.update(
            {
                "enabled": False,
                "pending": [],
                "done": 0,
                "failed": 0,
                "last_error": "",
                "last_run_at": 0.0,
                "running": False,
                "finished": [],
            }
        )


__all__ = ["MAX_ATTEMPTS_PER_BOARD", "reset", "schedule", "stats"]
