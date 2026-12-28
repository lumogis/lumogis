# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What a calendar poll reports, and that one member's polls never overlap (LUM-1132)."""

from datetime import datetime
from datetime import timezone
from types import SimpleNamespace

import pytest
from models.calendar import CalendarSnapshot
from services.calendar_events import SyncResult
from signals import feed_monitor

from services import calendar_events

SOURCE = SimpleNamespace(id="cal-1", source_type="caldav", user_id="alice", name="Private name")
NOW = datetime(2026, 3, 2, tzinfo=timezone.utc)


@pytest.fixture
def recorded(monkeypatch):
    calls = []
    monkeypatch.setattr(
        feed_monitor,
        "_record_poll_health",
        lambda source_id, *, ok, error_code=None: calls.append((ok, error_code)),
    )
    monkeypatch.setattr(feed_monitor, "_update_poll_timestamp", lambda s: calls.append("polled"))
    monkeypatch.setattr("adapters.calendar_adapter.CalendarAdapter", lambda source: source)
    return calls


def _sync(monkeypatch, outcome):
    def sync(_reader, _user_id):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(calendar_events, "sync", sync)


@pytest.mark.parametrize(
    ("outcome", "health"),
    [
        (SyncResult(new=1), (True, None)),
        (SyncResult(error_code="events_unreadable"), (False, "events_unreadable")),
        (SyncResult(error_code="network"), (False, "network")),
        (RuntimeError("private words"), (False, "poll_failed")),
    ],
)
def test_the_outcome_is_recorded(recorded, monkeypatch, caplog, outcome, health):
    _sync(monkeypatch, outcome)
    feed_monitor._poll_source(SOURCE)
    assert recorded == [health, "polled"]
    assert "rivate" not in caplog.text


def test_a_skipped_poll_records_nothing(recorded, monkeypatch):
    _sync(monkeypatch, None)
    feed_monitor._poll_source(SOURCE)
    assert recorded == []


def test_one_members_syncs_do_not_overlap():
    inner = []

    class Reader:
        def __init__(self, nested_user):
            self.nested_user = nested_user

        def read(self):
            if self.nested_user:
                inner.append(calendar_events.sync(Reader(None), self.nested_user))
            return CalendarSnapshot(start=NOW, end=NOW, zone=timezone.utc, error_code="network")

    assert calendar_events.sync(Reader("alice"), "alice").error_code == "network"
    assert inner == [None]
    calendar_events.sync(Reader("bob"), "alice")
    assert inner[1].error_code == "network"
    # and the guard is free again
    assert calendar_events.sync(Reader(None), "alice") is not None


def test_the_guard_is_released_when_reading_fails():
    class Broken:
        def read(self):
            raise RuntimeError

    for _ in range(2):
        with pytest.raises(RuntimeError):
            calendar_events.sync(Broken(), "alice")
