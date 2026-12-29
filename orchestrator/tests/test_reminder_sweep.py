# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The reminder sweep, and its notification through the dispatcher, ntfy and web push
(LUM-1143).
"""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import date
from datetime import datetime
from datetime import time
from datetime import timedelta
from datetime import timezone

import pytest
from models.notifications import ChannelId
from models.notifications import NotificationType
from models.notifications import TypedNotification
from services.credential_tiers import ResolvedCredential
from services.notifications import dispatcher
from services.notifications.channels.ntfy_channel import NtfyChannel
from services.notifications.channels.web_push_channel import WebPushChannel
from signals import reminder_sweep
from tests.reminders_memory_store import RemindersMemoryStore

from services import connector_credentials as ccs
from services import credential_tiers
from services import reminders
from services import webpush


def _note(ntype=NotificationType.REMINDER_DUE, **meta):
    return TypedNotification(
        user_id="alice",
        notification_type=ntype,
        title="Reminder",
        body="zebra: take the medicine",
        metadata={"target_path": "/reminders", **meta},
    )


class _Notifier:
    def __init__(self):
        self.sent = []

    def notify(self, title, body, priority, *, user_id):
        self.sent.append((title, body, user_id))
        return True


@pytest.fixture
def phone(monkeypatch):
    """Web push and ntfy set up for one member, the network replaced by two lists."""
    import config

    class Phone:
        pushes: list[dict] = []
        ntfy = _Notifier()
        tier = "user"
        types_off: set = set()

    Phone.pushes, Phone.ntfy, Phone.types_off = [], _Notifier(), set()

    class _Inline:
        def submit(self, fn, *a, **k):
            fn(*a, **k)

    def push(*, subscription_info, data):
        Phone.pushes.append(json.loads(data))

    def resolve(user_id, connector, **_kw):
        if Phone.tier is None:
            raise ccs.ConnectorNotConfigured("none")
        return ResolvedCredential(payload={"topic": "t", "url": "http://ntfy"}, tier=Phone.tier)

    monkeypatch.setenv("WEBPUSH_VAPID_PRIVATE_KEY", "k")
    monkeypatch.setenv("WEBPUSH_VAPID_SUBJECT", "mailto:a@lumogis.invalid")
    monkeypatch.setenv("NOTIFIER_BACKEND", "ntfy")
    monkeypatch.delenv("NTFY_TOPIC", raising=False)
    monkeypatch.setattr(webpush, "_executor", _Inline())
    monkeypatch.setattr(webpush, "_dispatch_web_push", push)
    monkeypatch.setattr(
        webpush,
        "_list_subscriptions_for_user",
        lambda _u: [
            {"id": 1, "endpoint": "e", "p256dh": "p", "auth": "a", "notify_on_signals": False}
        ],
    )
    monkeypatch.setattr(credential_tiers, "resolve_runtime_credential", resolve)
    monkeypatch.setattr(ccs, "get_record", lambda *_a: None)
    monkeypatch.setattr(ccs, "is_disabled", lambda *_a: False)
    monkeypatch.setattr(config, "get_notifier", lambda: Phone.ntfy)
    monkeypatch.setattr(
        config,
        "get_notification_channels",
        lambda: {ChannelId.NTFY: NtfyChannel(), ChannelId.WEB_PUSH: WebPushChannel()},
    )
    monkeypatch.setattr(dispatcher, "_load_sparse_prefs", lambda _u: Phone.sparse())
    monkeypatch.setattr(
        "services.notifications.preferences._load_sparse_prefs", lambda _u: Phone.sparse()
    )
    # Quiet the whole day, so that every push below is sent in quiet hours.
    monkeypatch.setattr(
        dispatcher,
        "_load_user_settings",
        lambda _u: {
            "timezone": "UTC",
            "quiet_hours_start": time(0, 0),
            "quiet_hours_end": time(23, 59, 59, 999999),
        },
    )
    Phone.sparse = staticmethod(
        lambda: {(ntype, ch): False for ntype in Phone.types_off for ch in ChannelId}
    )
    return Phone


def _reasons(result):
    return {r.channel: (r.status, r.reason) for r in result.channels}


def test_rings_in_quiet_hours_and_ntfy_gets_only_the_fixed_text(phone):
    result = dispatcher.emit(_note(notification_tag="reminder-x-1"))
    got = _reasons(result)
    assert got[ChannelId.WEB_PUSH] == ("delivered", None)
    assert got[ChannelId.NTFY] == ("delivered", None)
    assert phone.ntfy.sent == [("Lumogis", "You have a reminder", "alice")]
    assert phone.pushes == [
        {
            "title": "Reminder",
            "body": "zebra: take the medicine",
            "url": "/reminders",
            "tag": "reminder-x-1",
        }
    ]


def test_another_action_required_type_stays_quiet(phone):
    got = _reasons(dispatcher.emit(_note(NotificationType.ACTION_EXECUTED)))
    assert got[ChannelId.WEB_PUSH] == ("skipped", "quiet_hours")
    assert got[ChannelId.NTFY] == ("skipped", "quiet_hours")
    assert phone.pushes == [] and phone.ntfy.sent == []


def _morning(body="Open: Kitchen window.", *, count=0, plain=False):
    return TypedNotification(
        user_id="alice",
        notification_type=NotificationType.SIGNAL_MORNING_BRIEF,
        title="Today",
        body=body,
        metadata={"count": count, "target_path": "/today", "needs_email_consent": plain},
    )


@pytest.fixture
def daytime(monkeypatch):
    """The morning message is held back in quiet hours."""
    monkeypatch.setattr(dispatcher, "_load_user_settings", lambda _u: {"timezone": "UTC"})


def test_ntfy_never_gets_the_morning_message(phone, daytime):
    got = _reasons(dispatcher.emit(_morning("10:40 Dentist. Open: Kitchen window.", count=3)))
    assert got[ChannelId.NTFY] == ("delivered", None)
    assert phone.ntfy.sent == [("Morning brief", "3 emails need you today", "alice")]
    dispatcher.emit(_morning())
    assert phone.ntfy.sent[1] == ("Lumogis", "Your morning message is ready", "alice")


def test_ntfy_email_goes_to_a_shared_topic_and_the_rest_does_not(phone, daytime):
    phone.tier = "household"
    got = _reasons(dispatcher.emit(_morning()))
    assert got[ChannelId.NTFY] == ("skipped", "not_own_topic")
    assert phone.ntfy.sent == []
    dispatcher.emit(_morning(count=1))
    assert phone.ntfy.sent == [("Morning brief", "1 email needs you today", "alice")]


def test_web_push_of_the_morning_message_needs_no_email_consent(phone, daytime):
    # The one subscription has ``notify_on_signals`` off.
    got = _reasons(dispatcher.emit(_morning()))
    assert got[ChannelId.WEB_PUSH] == ("delivered", None)
    assert phone.pushes == [{"title": "Today", "body": "Open: Kitchen window.", "url": "/today"}]


def test_web_push_of_email_alone_still_asks_for_the_email_consent(phone, daytime):
    got = _reasons(dispatcher.emit(_morning(count=2, plain=True)))
    assert got[ChannelId.WEB_PUSH] == ("skipped", "no_subscriptions")
    needs_you = dispatcher.emit(_note(NotificationType.SIGNAL_NEEDS_YOU))
    assert _reasons(needs_you)[ChannelId.WEB_PUSH] == ("skipped", "no_subscriptions")
    assert phone.pushes == []


@pytest.mark.parametrize("tier", ["household", "system", "env"])
def test_ntfy_never_rings_a_topic_that_is_not_the_members_own(phone, tier):
    phone.tier = tier
    got = _reasons(dispatcher.emit(_note()))
    assert got[ChannelId.NTFY] == ("skipped", "not_own_topic")
    assert phone.ntfy.sent == []
    assert got[ChannelId.WEB_PUSH] == ("delivered", None)


def test_the_type_switched_off_sends_nothing(phone):
    phone.types_off = {NotificationType.REMINDER_DUE}
    dispatcher.emit(_note())
    assert phone.pushes == [] and phone.ntfy.sent == []
    assert reminders.can_ring("alice") is False


def test_can_ring(phone, monkeypatch):
    assert reminders.can_ring("alice") is True  # web push
    monkeypatch.delenv("WEBPUSH_VAPID_PRIVATE_KEY")
    assert reminders.can_ring("alice") is True  # own ntfy topic
    phone.tier = "household"
    assert reminders.can_ring("alice") is False
    phone.tier = None
    assert reminders.can_ring("alice") is False


def test_can_ring_without_a_subscription_or_on_an_error(phone, monkeypatch):
    monkeypatch.setenv("NOTIFIER_BACKEND", "none")
    monkeypatch.setattr(webpush, "has_subscription", lambda _u: False)
    assert reminders.can_ring("alice") is False

    def boom(_u):
        raise RuntimeError("database")

    monkeypatch.setattr(webpush, "has_subscription", boom)
    assert reminders.can_ring("alice") is False


# --- the sweep ---------------------------------------------------------------------------

NOW = datetime(2026, 12, 30, 4, 20, tzinfo=timezone.utc)  # 2:20 pm in Brisbane


@pytest.fixture
def store(monkeypatch):
    import config

    store = RemindersMemoryStore()
    monkeypatch.setitem(config._instances, "metadata_store", store)
    return store


@pytest.fixture
def rang(monkeypatch):
    sent = []
    monkeypatch.setattr(dispatcher, "emit", sent.append)
    return sent


def _add(store, rid="r1", user="alice", **over):
    row = {
        "id": rid,
        "user_id": user,
        "text": f"text of {rid}",
        "start_date": date(2026, 12, 1),
        "at_time": time(9, 0),
        "timezone": "Australia/Brisbane",
        "repeat": "none",
        "every": 1,
        "weekdays": "",
        "paused": False,
        "next_at": None,
        "due_at": None,
        "snoozed_until": None,
    }
    row.update(over)
    store.rows[rid] = row
    return row


def test_on_time(store, rang):
    due = NOW - timedelta(seconds=20)
    local = due + timedelta(hours=10)
    row = _add(store, start_date=local.date(), at_time=local.time(), next_at=due)
    reminder_sweep._run(NOW)
    (note,) = rang
    assert note.notification_type == NotificationType.REMINDER_DUE
    assert (note.user_id, note.title, note.body) == ("alice", "Reminder", "text of r1")
    assert note.metadata == {
        "target_path": "/reminders",
        "notification_tag": f"reminder-r1-{int(NOW.timestamp())}",
    }
    assert row["due_at"] == due and row["next_at"] is None
    reminder_sweep._run(NOW)
    assert len(rang) == 1


def test_three_missed_days_ring_once_with_the_last_time(store, rang):
    row = _add(store, repeat="day", next_at=datetime(2026, 12, 26, 23, tzinfo=timezone.utc))
    reminder_sweep._run(NOW)
    (note,) = rang
    assert note.body == "text of r1 (was due Wednesday 30 December, 9:00 am)"
    assert row["due_at"] == datetime(2026, 12, 29, 23, tzinfo=timezone.utc)
    assert row["next_at"] == datetime(2026, 12, 30, 23, tzinfo=timezone.utc)


def test_two_rings_of_one_reminder_have_different_tags(store, rang):
    _add(store, repeat="day", next_at=datetime(2026, 12, 29, 23, tzinfo=timezone.utc))
    reminder_sweep._run(NOW)
    reminder_sweep._run(NOW + timedelta(days=1))
    assert len({n.metadata["notification_tag"] for n in rang}) == 2


def test_a_snooze_that_ended_rings_and_is_not_late(store, rang):
    due = NOW - timedelta(hours=2)
    nxt = NOW + timedelta(days=1)
    row = _add(store, repeat="day", due_at=due, next_at=nxt, snoozed_until=NOW)
    reminder_sweep._run(NOW)
    assert [n.body for n in rang] == ["text of r1"]
    assert (row["due_at"], row["next_at"], row["snoozed_until"]) == (due, nxt, None)


def test_a_regular_ring_keeps_a_later_snooze_which_then_rings_too(store, rang):
    # 7:00 and 9:00 on 30 December in Brisbane.
    seven = datetime(2026, 12, 29, 21, tzinfo=timezone.utc)
    nine = seven + timedelta(hours=2)
    day = timedelta(days=1)
    row = _add(
        store,
        str(uuid.UUID(int=1)),
        repeat="day",
        at_time=time(7, 0),
        due_at=seven - day,
        next_at=seven,
        snoozed_until=nine,
    )
    reminder_sweep._run(seven)
    assert len(rang) == 1
    assert (row["due_at"], row["next_at"], row["snoozed_until"]) == (seven, seven + day, nine)
    assert reminders._out(row, seven).state == "coming_up"
    reminder_sweep._run(nine)
    assert len(rang) == 2
    assert (row["due_at"], row["next_at"], row["snoozed_until"]) == (seven, seven + day, None)
    assert reminders._out(row, nine).state == "due"


def test_a_regular_ring_and_a_snooze_both_past_ring_once(store, rang):
    seven = datetime(2026, 12, 29, 21, tzinfo=timezone.utc)
    row = _add(
        store,
        repeat="day",
        at_time=time(7, 0),
        due_at=seven - timedelta(days=1),
        next_at=seven,
        snoozed_until=seven + timedelta(hours=2),
    )
    reminder_sweep._run(seven + timedelta(hours=3))
    assert len(rang) == 1 and row["snoozed_until"] is None


def test_changed_between_read_and_update_gives_no_ring(store, rang, monkeypatch):
    row = _add(store, next_at=NOW)
    read = store.fetch_all

    def read_then_change(query, params=()):
        out = read(query, params)
        row["next_at"] = NOW + timedelta(days=1)
        return out

    monkeypatch.setattr(store, "fetch_all", read_then_change)
    reminder_sweep._run(NOW)
    assert rang == [] and row["due_at"] is None


def test_a_bad_zone_is_paused_and_the_next_row_still_rings(store, rang):
    bad = _add(store, "bad", timezone="Mars/Olympus", next_at=NOW - timedelta(minutes=2))
    _add(store, "good", next_at=NOW - timedelta(minutes=1))
    reminder_sweep._run(NOW)
    assert [n.user_id for n in rang] == ["alice"] and "text of good" in rang[0].body
    assert bad["paused"] is True and bad["next_at"] is None


def test_a_database_error_pauses_nothing_and_keeps_what_was_flipped(store, rang, monkeypatch):
    _add(store, "first", next_at=NOW - timedelta(minutes=2))
    second = _add(store, "second", next_at=NOW - timedelta(minutes=1))
    fetch = store.fetch_one

    def failing(query, params=()):
        if query == reminders.FLIP_SQL and "second" in params:
            raise ConnectionError("database went away")
        return fetch(query, params)

    monkeypatch.setattr(store, "fetch_one", failing)
    reminder_sweep._run(NOW)
    assert len(rang) == 1 and "text of first" in rang[0].body
    assert second["paused"] is False and second["next_at"] is not None


def test_a_disabled_members_reminder_waits(store, rang):
    store.disabled = {"alice"}
    row = _add(store, next_at=NOW)
    reminder_sweep._run(NOW)
    assert rang == [] and row["due_at"] is None


def test_a_failed_send_does_not_stop_the_others(store, monkeypatch, caplog):
    _add(store, "one", next_at=NOW - timedelta(minutes=2))
    _add(store, "two", next_at=NOW - timedelta(minutes=1))
    seen = []

    def emit(note):
        seen.append(note.body)
        raise RuntimeError(note.body)  # an error that quotes the text

    monkeypatch.setattr(dispatcher, "emit", emit)
    reminder_sweep._run(NOW)
    assert len(seen) == 2
    assert "text of" not in caplog.text and "ring failed id=one" in caplog.text


def test_a_long_text_is_cut(store, rang):
    _add(store, text="x" * 500, next_at=NOW - timedelta(seconds=1))
    reminder_sweep._run(NOW)
    assert rang[0].body.startswith("x" * 179 + "…")
    assert len(rang[0].body) <= 240


@pytest.mark.parametrize("acquired", [True, False])
def test_the_job_holds_lock_43(monkeypatch, acquired):
    seen = []

    @contextmanager
    def lock(key2):
        seen.append(key2)
        yield acquired

    ran = []
    monkeypatch.setattr(reminder_sweep, "sweep_lock", lock)
    monkeypatch.setattr(reminder_sweep, "_run", ran.append)
    reminder_sweep._sweep()
    assert seen == [43] and bool(ran) is acquired


def test_the_job_runs_at_once_and_every_30_seconds(monkeypatch):
    import config

    jobs = []

    class Scheduler:
        running = True

        def add_job(self, fn, **kw):
            jobs.append(kw)

    monkeypatch.setattr(config, "get_scheduler", Scheduler)
    reminder_sweep.start()
    (job,) = jobs
    assert (job["seconds"], job["id"], job["coalesce"]) == (30, "reminder_sweep", True)
    assert job["next_run_time"] <= datetime.now(timezone.utc)
