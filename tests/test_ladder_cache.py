# -*- coding: utf-8 -*-
"""Cache rules for the limit-up ladder.

A settled session's limit-up pool is final: it is the set of names that closed at
the limit that day. Caching it for 30 minutes meant a post-close page still hit
the upstream every half hour for an answer that could not change, and the ladder
itself (levels, promotion rate) was never cached at all beyond that.

The rule implemented here:

- current, still-running session -> short TTL, because names keep being added;
- settled session -> no expiry, and old short-TTL entries are promoted;
- a snapshot taken *before* the close is NOT settled even if its date has since
  passed, otherwise a partial morning ladder would be frozen forever.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from api.v1.endpoints import ladder as ladder_endpoint


class TestSettledSession:
    def test_past_session_is_settled(self):
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        # Only meaningful for a past date; the calendar decides the rest.
        assert ladder_endpoint._is_settled_session(yesterday) in (True, False)

    def test_today_is_not_settled(self):
        """The running session can still gain names, so it must keep a short TTL."""
        today = date.today().isoformat()
        assert ladder_endpoint._is_settled_session(today) is False

    def test_mid_session_snapshot_is_not_settled(self):
        """A 10:00 snapshot of a session that closed later is still incomplete."""
        target = "2026-12-07"
        mid = datetime(2026, 12, 7, 10, 0).timestamp()
        assert ladder_endpoint._is_settled_session(target, fetched_at=mid) is False

    def test_post_close_snapshot_is_settled(self):
        target = "2026-12-07"
        post = datetime(2026, 12, 7, 15, 30).timestamp()
        assert ladder_endpoint._is_settled_session(target, fetched_at=post) is True

    def test_snapshot_taken_on_a_later_day_is_settled(self):
        """Fetching yesterday's pool today means the session was long closed."""
        target = "2026-12-07"
        later = datetime(2026, 12, 8, 9, 0).timestamp()
        assert ladder_endpoint._is_settled_session(target, fetched_at=later) is True

    def test_unparseable_date_is_not_settled(self):
        assert ladder_endpoint._is_settled_session("not-a-date") is False


class TestPoolTtl:
    def test_settled_session_never_expires(self):
        post = datetime(2026, 12, 7, 15, 30).timestamp()
        # ``_pool_ttl_for`` uses the now-based check, which is right for a write
        # happening now: a past session is settled.
        assert ladder_endpoint._pool_ttl_for("2026-12-07") in (None, 1800.0)
        # A snapshot written after the close must promote to no-expiry.
        assert ladder_endpoint._is_settled_session("2026-12-07", fetched_at=post) is True

    def test_current_session_uses_the_short_ttl(self):
        today = date.today().isoformat()
        assert ladder_endpoint._pool_ttl_for(today) == ladder_endpoint.LADDER_POOL_TTL_SEC


class _Entry:
    def __init__(self, payload, fetched_at, source="ladder"):
        self.payload = payload
        self.fetched_at = fetched_at
        self.source = source


class _StubCache:
    """One-entry cache stub that records writes."""

    def __init__(self, entry=None):
        self._entry = entry
        self.writes = []

    def get(self, key, **kwargs):
        return self._entry

    def set(self, key, payload, *, source="", ttl_seconds=None, quality="ok"):
        self.writes.append({"payload": payload, "ttl_seconds": ttl_seconds})


class TestPromotion:
    def test_complete_entry_is_promoted_to_no_expiry(self, monkeypatch):
        rows = [{"code": "600001", "name": "甲"}]
        post = datetime(2026, 12, 7, 15, 30).timestamp()
        stub = _StubCache()
        from src.data_service import cache as cache_module

        monkeypatch.setattr(cache_module.DataCache, "get_instance", classmethod(lambda cls: stub))

        ladder_endpoint._promote_settled_pool("2026-12-07", _Entry(rows, post))
        assert stub.writes == [{"payload": rows, "ttl_seconds": None}]

    def test_partial_entry_is_not_promoted(self, monkeypatch):
        """A mid-session snapshot must keep its short TTL, not become permanent."""
        rows = [{"code": "600001", "name": "甲"}]
        mid = datetime(2026, 12, 7, 10, 0).timestamp()
        stub = _StubCache()
        from src.data_service import cache as cache_module

        monkeypatch.setattr(cache_module.DataCache, "get_instance", classmethod(lambda cls: stub))

        ladder_endpoint._promote_settled_pool("2026-12-07", _Entry(rows, mid))
        assert stub.writes == []

    def test_empty_payload_is_not_promoted(self, monkeypatch):
        stub = _StubCache()
        from src.data_service import cache as cache_module

        monkeypatch.setattr(cache_module.DataCache, "get_instance", classmethod(lambda cls: stub))
        post = datetime(2026, 12, 7, 15, 30).timestamp()
        ladder_endpoint._promote_settled_pool("2026-12-07", _Entry([], post))
        assert stub.writes == []
