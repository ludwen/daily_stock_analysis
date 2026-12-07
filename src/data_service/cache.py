# -*- coding: utf-8 -*-
"""Independent SQLite cache for the data service.

Deliberately separate from ``src.storage.DatabaseManager``:

- Its own engine, WAL journal, and ``busy_timeout`` so high-frequency
  cache writes never contend with analysis-history writes on the main DB.
- Its own file (``data/data_cache.db`` by default), so deleting it only
  loses regenerable data.
- No ORM models. A single ``data_cache`` table keyed by the rendered
  ``DataKey`` string.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from src.data_service.contracts import DataKey

logger = logging.getLogger(__name__)

DEFAULT_CACHE_DB_PATH = "./data/data_cache.db"
DEFAULT_CACHE_BUSY_TIMEOUT_MS = 3000
DEFAULT_MEMORY_CACHE_MAX_ENTRIES = 512

_SCHEMA = """
CREATE TABLE IF NOT EXISTS data_cache (
    cache_key   TEXT PRIMARY KEY,
    data_type   TEXT NOT NULL,
    subject     TEXT NOT NULL,
    payload     TEXT,
    source      TEXT NOT NULL DEFAULT '',
    quality     TEXT NOT NULL DEFAULT 'ok',
    payload_kind TEXT NOT NULL DEFAULT 'json',
    fetched_at  REAL NOT NULL,
    expires_at  REAL,
    updated_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_data_cache_expires ON data_cache (expires_at);
CREATE INDEX IF NOT EXISTS ix_data_cache_type ON data_cache (data_type);
"""


@dataclass(frozen=True)
class CacheEntry:
    """One cached payload plus the metadata needed to rebuild a result."""

    payload: Any
    source: str
    quality: str
    fetched_at: float
    expires_at: Optional[float]

    def is_expired(self, now: Optional[float] = None) -> bool:
        if self.expires_at is None:
            return False
        return (now if now is not None else time.time()) >= self.expires_at


def _resolve_db_path(raw_path: Optional[str] = None) -> Path:
    """Resolve the cache DB path from argument, env, or default."""
    value = (raw_path or os.getenv("DATA_CACHE_DB_PATH") or DEFAULT_CACHE_DB_PATH).strip()
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    return path


def _resolve_busy_timeout_ms() -> int:
    raw = os.getenv("DATA_CACHE_BUSY_TIMEOUT_MS")
    if raw is None or str(raw).strip() == "":
        return DEFAULT_CACHE_BUSY_TIMEOUT_MS
    try:
        return max(0, int(str(raw).strip()))
    except (TypeError, ValueError):
        logger.warning("invalid DATA_CACHE_BUSY_TIMEOUT_MS=%r, using default", raw)
        return DEFAULT_CACHE_BUSY_TIMEOUT_MS


def _is_cache_enabled() -> bool:
    raw = os.getenv("DATA_CACHE_ENABLED", "true")
    return str(raw).strip().lower() not in ("false", "0", "no", "off", "disabled")


class DataCache:
    """Process-wide cache backed by a dedicated SQLite file.

    Two layers:
    - in-process dict guarded by ``self._memory_lock`` for hot hits
    - SQLite for cross-process and restart survival
    """

    _instance: Optional["DataCache"] = None
    _instance_lock = threading.Lock()

    def __init__(
        self,
        db_path: Optional[str] = None,
        *,
        busy_timeout_ms: Optional[int] = None,
        memory_max_entries: int = DEFAULT_MEMORY_CACHE_MAX_ENTRIES,
    ) -> None:
        self._path = _resolve_db_path(db_path)
        self._busy_timeout_ms = (
            _resolve_busy_timeout_ms() if busy_timeout_ms is None else max(0, int(busy_timeout_ms))
        )
        self._memory_max_entries = max(1, int(memory_max_entries))
        self._memory: Dict[str, CacheEntry] = {}
        self._memory_lock = threading.Lock()
        self._sqlite_lock = threading.RLock()
        self._conn = None
        self._initialized = False

    # -- lifecycle ---------------------------------------------------------

    @classmethod
    def get_instance(cls, db_path: Optional[str] = None) -> "DataCache":
        """Return the process-wide singleton.

        A non-default ``db_path`` creates a separate instance (used by tests).
        """
        if db_path is not None:
            return cls(db_path=db_path)
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """Drop the singleton; tests use this between cases."""
        with cls._instance_lock:
            instance = cls._instance
            cls._instance = None
        if instance is not None:
            instance.close()

    def close(self) -> None:
        with self._sqlite_lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:  # pragma: no cover - defensive
                    logger.debug("failed to close data cache connection", exc_info=True)
                self._conn = None
            self._initialized = False
        with self._memory_lock:
            self._memory.clear()

    # -- sqlite plumbing ---------------------------------------------------

    def _ensure_connection(self):
        if self._conn is not None and self._initialized:
            return self._conn
        with self._sqlite_lock:
            if self._conn is not None and self._initialized:
                return self._conn
            self._path.parent.mkdir(parents=True, exist_ok=True)
            try:
                conn = self._open_connection()
            except sqlite3.DatabaseError as exc:
                # Every row here is regenerable, so a corrupt file must not take
                # the cache permanently offline: rebuild it instead of serving
                # "unavailable" until someone deletes the file by hand.
                logger.warning("data cache corrupt (%s), rebuilding at %s", exc, self._path)
                self._discard_corrupt_file()
                conn = self._open_connection()
            self._conn = conn
            self._initialized = True
            logger.info("data cache ready at %s", self._path)
            return self._conn

    def _open_connection(self):
        conn = sqlite3.connect(
            str(self._path),
            timeout=self._busy_timeout_ms / 1000 if self._busy_timeout_ms else 5.0,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(f"PRAGMA busy_timeout={int(self._busy_timeout_ms)}")
            conn.execute("PRAGMA synchronous=NORMAL")
            # Regenerable data: a larger page cache is cheaper than disk IO.
            conn.execute("PRAGMA cache_size=-8192")
            conn.executescript(_SCHEMA)
            conn.commit()
        except Exception:
            conn.close()
            raise
        return conn

    def _discard_corrupt_file(self) -> None:
        """Delete a corrupt cache file and its WAL sidecars.

        Deliberately narrow: only the dedicated cache DB is touched, never the
        analysis database. Losing it costs a refetch, not history.
        """
        for suffix in ("", "-wal", "-shm"):
            target = self._path.with_name(self._path.name + suffix)
            try:
                target.unlink(missing_ok=True)
            except OSError as exc:  # pragma: no cover - best effort
                logger.warning("cannot remove corrupt cache file %s: %s", target, exc)

    def _handle_corruption(self) -> None:
        """Drop the dead connection and rebuild the cache file."""
        with self._sqlite_lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:  # pragma: no cover - already broken
                    logger.debug("closing corrupt cache connection failed", exc_info=True)
                self._conn = None
            self._initialized = False
            self._discard_corrupt_file()
        with self._memory_lock:
            self._memory.clear()

    # -- memory layer ------------------------------------------------------

    def _memory_get(self, cache_key: str, *, now: float, ttl_override: Optional[float]) -> Optional[CacheEntry]:
        with self._memory_lock:
            entry = self._memory.get(cache_key)
            if entry is None:
                return None
            effective_ttl = ttl_override
            if effective_ttl is not None and effective_ttl > 0:
                if now - entry.fetched_at >= effective_ttl:
                    self._memory.pop(cache_key, None)
                    return None
            elif entry.is_expired(now):
                self._memory.pop(cache_key, None)
                return None
            return entry

    def _memory_put(self, cache_key: str, entry: CacheEntry) -> None:
        with self._memory_lock:
            self._memory[cache_key] = entry
            overflow = len(self._memory) - self._memory_max_entries
            if overflow > 0:
                # Insertion-ordered dict: drop the oldest keys first.
                for stale_key in list(self._memory.keys())[:overflow]:
                    self._memory.pop(stale_key, None)

    # -- public API --------------------------------------------------------

    def get(self, key: DataKey, *, ttl_seconds: Optional[float] = None) -> Optional[CacheEntry]:
        """Return a live entry for ``key`` or ``None``.

        ``ttl_seconds`` overrides the stored expiry when positive; ``0`` or
        ``None`` means "trust the stored ``expires_at``".
        """
        if not _is_cache_enabled():
            return None
        cache_key = key.cache_key
        now = time.time()
        entry = self._memory_get(cache_key, now=now, ttl_override=ttl_seconds)
        if entry is not None:
            return entry

        try:
            conn = self._ensure_connection()
        except Exception:
            logger.warning("data cache unavailable, treating as miss", exc_info=True)
            return None

        try:
            with self._sqlite_lock:
                row = conn.execute(
                    "SELECT payload, source, quality, payload_kind, fetched_at, expires_at "
                    "FROM data_cache WHERE cache_key = ?",
                    (cache_key,),
                ).fetchone()
        except sqlite3.DatabaseError as exc:
            # Corruption discovered mid-flight (e.g. two writers on one file).
            # Drop the handle so the next access rebuilds instead of failing
            # every read for the rest of the process lifetime.
            logger.warning("data cache read failed (%s), rebuilding", exc)
            self._handle_corruption()
            return None
        if row is None:
            return None

        fetched_at = float(row["fetched_at"])
        expires_at = row["expires_at"]
        entry = CacheEntry(
            payload=_decode_payload(row["payload"], row["payload_kind"]),
            source=str(row["source"] or ""),
            quality=str(row["quality"] or "ok"),
            fetched_at=fetched_at,
            expires_at=float(expires_at) if expires_at is not None else None,
        )

        if ttl_seconds is not None and ttl_seconds > 0:
            if now - fetched_at >= ttl_seconds:
                return None
        elif entry.is_expired(now):
            return None

        self._memory_put(cache_key, entry)
        return entry

    def set(
        self,
        key: DataKey,
        payload: Any,
        *,
        source: str = "",
        quality: str = "ok",
        ttl_seconds: Optional[float] = None,
    ) -> None:
        """Store ``payload`` for ``key``. ``ttl_seconds`` of 0/None means no expiry."""
        if not _is_cache_enabled():
            return
        now = time.time()
        expires_at = now + ttl_seconds if ttl_seconds and ttl_seconds > 0 else None
        normalized_payload, encoded, payload_kind = _normalize_payload(payload)
        entry = CacheEntry(
            payload=normalized_payload,
            source=source,
            quality=quality,
            fetched_at=now,
            expires_at=expires_at,
        )
        self._memory_put(key.cache_key, entry)

        try:
            conn = self._ensure_connection()
        except Exception:
            logger.warning("data cache write skipped, store unavailable", exc_info=True)
            return

        with self._sqlite_lock:
            try:
                conn.execute(
                    "INSERT INTO data_cache "
                    "(cache_key, data_type, subject, payload, source, quality, payload_kind, fetched_at, expires_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(cache_key) DO UPDATE SET "
                    "payload=excluded.payload, source=excluded.source, quality=excluded.quality, "
                    "payload_kind=excluded.payload_kind, fetched_at=excluded.fetched_at, "
                    "expires_at=excluded.expires_at, updated_at=excluded.updated_at",
                    (
                        key.cache_key,
                        key.data_type.value,
                        key.subject,
                        encoded,
                        source,
                        quality,
                        payload_kind,
                        now,
                        expires_at,
                        now,
                    ),
                )
                conn.commit()
            except Exception:
                logger.warning("data cache write failed for %s", key.cache_key, exc_info=True)

    def delete(self, key: DataKey) -> None:
        cache_key = key.cache_key
        with self._memory_lock:
            self._memory.pop(cache_key, None)
        try:
            conn = self._ensure_connection()
        except Exception:
            return
        with self._sqlite_lock:
            try:
                conn.execute("DELETE FROM data_cache WHERE cache_key = ?", (cache_key,))
                conn.commit()
            except Exception:
                logger.debug("data cache delete failed for %s", cache_key, exc_info=True)

    def purge_expired(self, *, limit: int = 500) -> int:
        """Delete expired rows. Returns the number of removed rows."""
        try:
            conn = self._ensure_connection()
        except Exception:
            return 0
        now = time.time()
        with self._sqlite_lock:
            try:
                cursor = conn.execute(
                    "DELETE FROM data_cache WHERE expires_at IS NOT NULL AND expires_at <= ?",
                    (now,),
                )
                conn.commit()
                return int(cursor.rowcount or 0)
            except Exception:
                logger.debug("data cache purge failed", exc_info=True)
                return 0

    def stats(self) -> Dict[str, Any]:
        """Return lightweight diagnostics for the data center page."""
        try:
            conn = self._ensure_connection()
        except Exception:
            return {"enabled": _is_cache_enabled(), "path": str(self._path), "rows": 0, "available": False}
        with self._sqlite_lock:
            try:
                total = conn.execute("SELECT COUNT(*) FROM data_cache").fetchone()[0]
                now = time.time()
                expired = conn.execute(
                    "SELECT COUNT(*) FROM data_cache WHERE expires_at IS NOT NULL AND expires_at <= ?",
                    (now,),
                ).fetchone()[0]
            except Exception:
                return {"enabled": _is_cache_enabled(), "path": str(self._path), "rows": 0, "available": False}
        with self._memory_lock:
            memory_entries = len(self._memory)
        return {
            "enabled": _is_cache_enabled(),
            "path": str(self._path),
            "rows": int(total),
            "expired": int(expired),
            "memory_entries": memory_entries,
            "available": True,
        }


def _normalize_payload(payload: Any) -> Tuple[Any, Optional[str], str]:
    """Return ``(normalized_payload, text, kind)``.

    Normalizing up front keeps the memory layer and the SQLite layer
    returning the same shape. Without this, a dataclass with ``to_dict()``
    would come back as the object on a hot hit and as a dict after a
    restart -- a silent inconsistency for callers.
    """
    if payload is None:
        return None, None, "null"
    if isinstance(payload, (dict, list, str, int, float, bool)):
        try:
            return payload, json.dumps(payload, ensure_ascii=False, default=str), "json"
        except (TypeError, ValueError):
            logger.debug("payload not JSON serializable, storing repr", exc_info=True)
            return payload, repr(payload), "repr"
    to_dict = getattr(payload, "to_dict", None)
    if callable(to_dict):
        try:
            normalized = to_dict()
            return normalized, json.dumps(normalized, ensure_ascii=False, default=str), "json"
        except Exception:
            logger.debug("payload.to_dict() failed, storing repr", exc_info=True)
    return payload, repr(payload), "repr"


def _decode_payload(text: Optional[str], payload_kind: str) -> Any:
    if text is None:
        return None
    if payload_kind == "json":
        try:
            return json.loads(text)
        except (TypeError, ValueError):
            logger.debug("cached payload is not valid JSON, returning raw text")
            return text
    return text


__all__ = [
    "CacheEntry",
    "DataCache",
    "DEFAULT_CACHE_BUSY_TIMEOUT_MS",
    "DEFAULT_CACHE_DB_PATH",
]
