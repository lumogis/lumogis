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

import config
from services import calendar_events

SOURCE = SimpleNamespace(
    id="cal-1", source_type="caldav", user_id="alice", name="Private name", at_home=None
)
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
    monkeypatch.setattr("services.calendars.reader_for", lambda source: source)
    # The note on where the calendar was saved from: tests/test_source_at_home.py.
    monkeypatch.setattr(feed_monitor, "_with_place", lambda source: source)
    return calls


def _sync(monkeypatch, outcome):
    def sync(_reader, _user_id, _source_id):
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


def test_syncs_of_one_calendar_do_not_overlap_and_of_two_do():
    inner = []

    class Reader:
        def __init__(self, nested_source):
            self.nested_source = nested_source

        def read(self):
            if self.nested_source:
                inner.append(calendar_events.sync(Reader(None), "alice", self.nested_source))
            return CalendarSnapshot(start=NOW, end=NOW, zone=timezone.utc, error_code="network")

    assert calendar_events.sync(Reader("cal-1"), "alice", "cal-1").error_code == "network"
    assert inner == [None]
    calendar_events.sync(Reader("cal-2"), "alice", "cal-1")
    assert inner[1].error_code == "network"
    # and the guard is free again
    assert calendar_events.sync(Reader(None), "alice", "cal-1") is not None


def test_the_guard_is_released_when_reading_fails():
    class Broken:
        def read(self):
            raise RuntimeError

    for _ in range(2):
        with pytest.raises(RuntimeError):
            calendar_events.sync(Broken(), "alice", "cal-1")


@pytest.mark.parametrize(("row_active", "queued"), [(True, 1), (False, 0), (None, 0)])
def test_a_skipped_poll_is_queued_again_in_a_minute(recorded, monkeypatch, row_active, queued):
    """A new login saved while the old one is being read must be read too."""
    jobs = []
    row = {
        "id": "cal-1",
        "name": "Calendar",
        "source_type": "caldav",
        "url": "",
        "category": "calendar",
        "active": row_active,
        "poll_interval": 3600,
        "extraction_method": "calendar_link",
        "css_selector_override": None,
        "last_polled_at": None,
        "last_signal_at": None,
        "user_id": "alice",
    }
    store = SimpleNamespace(fetch_one=lambda *_a: None if row_active is None else row)
    scheduler = SimpleNamespace(add_job=lambda *a, **kw: jobs.append(kw))
    monkeypatch.setitem(config._instances, "metadata_store", store)
    monkeypatch.setattr(config, "get_scheduler", lambda: scheduler)
    _sync(monkeypatch, None)

    before = datetime.now()
    feed_monitor._poll_source(SOURCE)

    assert len(jobs) == queued
    if queued:
        assert jobs[0]["id"] == "signal_sync_now_cal-1" and jobs[0]["replace_existing"]
        assert 55 <= (jobs[0]["run_date"] - before).total_seconds() <= 65
