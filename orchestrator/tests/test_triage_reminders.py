# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Unit tests for signals/triage_reminders.py (LUM-648).

Wiring + control flow of the snooze scan and morning message against a fake store
(string-matched SQL + a fake checkout connection for the advisory lock). The real
flip / dedup / member-list SQL semantics are proven against Postgres in
``tests/integration/test_triage_reminders_live.py``.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from datetime import timezone
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest


class _FakeCursor:
    def __init__(self, store):
        self.store = store
        self._last = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, query, params=None):
        q = " ".join(query.split()).lower()
        if "pg_try_advisory_lock" in q:
            self._last = (self.store.lock_ok,)
        elif "pg_advisory_unlock" in q:
            self.store.unlocked = True
            self._last = (True,)
        else:
            self._last = None

    def fetchone(self):
        return self._last


class _FakeConn:
    def __init__(self, store):
        self.store = store
        self.closed = False

    def cursor(self):
        return _FakeCursor(self.store)

    def close(self):
        self.closed = True


class _ReminderStore:
    """Covers the scan UPDATE…RETURNING and the member list."""

    def __init__(self):
        self.lock_ok = True
        self.unlocked = False
        self.worklist: list[dict] = []
        self.members: list[str] = []

    @contextmanager
    def checkout_connection(self):
        conn = _FakeConn(self)
        try:
            yield conn
        finally:
            conn.close()

    def fetch_all(self, query, params=None):
        q = " ".join(query.split()).lower()
        # LUM-664: the flip is now UPDATE signal_triage st ... RETURNING copy fields.
        if q.startswith("update signal_triage st"):
            return list(self.worklist)
        if q == "select id from users where not disabled order by id":
            return [{"id": u} for u in self.members]
        return []

    def fetch_one(self, query, params=None):
        return None


@pytest.fixture
def store(monkeypatch):
    import config as _config

    s = _ReminderStore()
    _config._instances["metadata_store"] = s
    return s


@pytest.fixture
def emit_mock(monkeypatch):
    m = MagicMock()
    from models.notifications import DispatchResult
    from models.notifications import NotificationTier
    from models.notifications import NotificationType

    m.return_value = DispatchResult(
        emit_id="e1",
        user_id="u",
        notification_type=NotificationType.SIGNAL_NEEDS_YOU,
        tier=NotificationTier.ACTION_REQUIRED,
        channels=[],
        outcome="delivered",
    )
    monkeypatch.setattr("services.notifications.dispatcher.emit", m)
    return m


# ─── snooze scan ─────────────────────────────────────────────────────────────


def test_scan_flips_and_emits_single(store, emit_mock):
    # The flip RETURNING now carries the email copy fields (LUM-664) — no extra fetch.
    store.worklist = [
        {
            "user_id": "alice",
            "signal_id": "s1",
            "title": "Rent due",
            "from_display": "Landlord",
            "from_addr": "",
        }
    ]

    from signals import triage_reminders

    triage_reminders._scan_due_snoozes()

    assert emit_mock.call_count == 1
    n = emit_mock.call_args.args[0]
    from models.notifications import NotificationType

    assert n.notification_type == NotificationType.SIGNAL_NEEDS_YOU
    assert n.user_id == "alice"
    assert n.metadata["signal_id"] == "s1"
    assert n.metadata["count"] == 1
    assert n.body == "Rent due"
    assert store.unlocked is True


def test_scan_batches_multiple_per_user(store, emit_mock):
    store.worklist = [
        {"user_id": "alice", "signal_id": "s1", "title": "A", "from_display": "", "from_addr": ""},
        {"user_id": "alice", "signal_id": "s2", "title": "B", "from_display": "", "from_addr": ""},
        {"user_id": "alice", "signal_id": "s3", "title": "C", "from_display": "", "from_addr": ""},
    ]

    from signals import triage_reminders

    triage_reminders._scan_due_snoozes()

    assert emit_mock.call_count == 1
    n = emit_mock.call_args.args[0]
    assert n.metadata["count"] == 3
    assert n.metadata["signal_id"] is None
    assert n.body == "3 snoozed emails are back"


def test_scan_idempotent_empty_worklist_no_emit(store, emit_mock):
    store.worklist = []

    from signals import triage_reminders

    triage_reminders._scan_due_snoozes()
    assert emit_mock.call_count == 0


def test_scan_flips_before_emit_failure_isolated(store, monkeypatch):
    store.worklist = [
        {"user_id": "alice", "signal_id": "s1", "title": "A", "from_display": "", "from_addr": ""},
        {"user_id": "bob", "signal_id": "s2", "title": "B", "from_display": "", "from_addr": ""},
    ]

    calls = []

    def _flaky(notification):
        calls.append(notification.user_id)
        if notification.user_id == "alice":
            raise RuntimeError("boom")
        from models.notifications import DispatchResult
        from models.notifications import NotificationTier
        from models.notifications import NotificationType

        return DispatchResult(
            emit_id="e",
            user_id=notification.user_id,
            notification_type=NotificationType.SIGNAL_NEEDS_YOU,
            tier=NotificationTier.ACTION_REQUIRED,
            channels=[],
            outcome="delivered",
        )

    monkeypatch.setattr("services.notifications.dispatcher.emit", _flaky)

    from signals import triage_reminders

    triage_reminders._scan_due_snoozes()  # must not raise
    assert set(calls) == {"alice", "bob"}  # bob still processed after alice raised


def test_scan_skipped_when_lock_not_acquired(store, emit_mock):
    store.lock_ok = False
    store.worklist = [{"user_id": "alice", "signal_id": "s1"}]

    from signals import triage_reminders

    triage_reminders._scan_due_snoozes()
    emit_mock.assert_not_called()


# ─── morning message ─────────────────────────────────────────────────────────
# What the message says is tested in ``test_today_service.py``; here: who gets it and when.


@pytest.fixture
def brief(store, emit_mock, monkeypatch):
    """A member list and one email each; no calendar, no reminders, no Home Assistant."""
    from services import day_facts
    from services import online_activity
    from services import reminders
    from services import today
    from services import triage_surfacing

    saved: dict[str, str] = {}
    reads: list[str] = []

    def house(_now, zone):
        reads.append(zone.key)

    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(
        online_activity,
        "_saved_zone",
        lambda uid: ZoneInfo(saved[uid]) if uid in saved else None,
    )
    monkeypatch.setattr(today, "house_needs", house)
    monkeypatch.setattr(day_facts, "occurrences", lambda _u, **_k: None)
    monkeypatch.setattr(reminders, "list_for", lambda _u: MagicMock(due=[], coming_up=[]))
    monkeypatch.setattr(triage_surfacing, "count_needs_you_email", lambda _u: 2)
    monkeypatch.setattr("signals.triage_reminders._BRIEF_HOUR", datetime.now(timezone.utc).hour)
    return MagicMock(store=store, emit=emit_mock, saved=saved, reads=reads)


def _briefed(brief):
    return [c.args[0].user_id for c in brief.emit.call_args_list]


def _run():
    from signals import triage_reminders

    triage_reminders._send_morning_briefs()


def test_brief_goes_to_each_active_member_at_their_hour(brief):
    brief.store.members = ["alice", "bob"]
    brief.saved["bob"] = "Asia/Kolkata"  # never the same hour as UTC
    _run()
    assert _briefed(brief) == ["alice"]


def test_brief_reads_the_house_once_for_members_of_one_zone(brief):
    brief.store.members = ["alice", "bob"]
    _run()
    assert _briefed(brief) == ["alice", "bob"]
    assert brief.reads == ["UTC"]


def test_brief_without_a_saved_zone_uses_the_servers(brief, monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    brief.store.members = ["alice"]
    hour = datetime.now(ZoneInfo("Asia/Kolkata")).hour
    monkeypatch.setattr("signals.triage_reminders._BRIEF_HOUR", hour)
    _run()
    assert _briefed(brief) == ["alice"]
    assert brief.reads == ["Asia/Kolkata"]


def test_one_members_failure_never_stops_the_others(brief, monkeypatch):
    from services import today

    real = today.send

    def send(user_id, *args):
        if user_id == "alice":
            raise RuntimeError("boom")
        return real(user_id, *args)

    monkeypatch.setattr(today, "send", send)
    brief.store.members = ["alice", "bob"]
    _run()
    assert _briefed(brief) == ["bob"]


def test_brief_skipped_when_lock_not_acquired(brief):
    brief.store.lock_ok = False
    brief.store.members = ["alice"]
    _run()
    brief.emit.assert_not_called()
