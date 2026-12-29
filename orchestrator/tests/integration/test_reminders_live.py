# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Reminders (LUM-1143) on a real Postgres: the migration, every statement, the sweep,
export and import, and account deletion.
"""
# ruff: noqa: F811 - pytest fixtures are imported by name and requested by name

from __future__ import annotations

import uuid
from datetime import date
from datetime import datetime
from datetime import time
from datetime import timedelta
from datetime import timezone
from zoneinfo import ZoneInfo

import pytest
from models.reminders import ReminderCreate
from models.reminders import ReminderFields
from tests.integration.test_account_state_cascade_live import auth_env  # noqa: F401
from tests.integration.test_account_state_cascade_live import cast  # noqa: F401
from tests.integration.test_account_state_cascade_live import live_postgres  # noqa: F401
from tests.integration.test_user_erasure_live import stores  # noqa: F401

import config
from services import reminders
from services import user_erasure
from services import user_export

ZONE = "Australia/Brisbane"


@pytest.fixture
def member(cast, live_postgres):
    ids = []

    def make(name="rem"):
        uid = cast.user(name)[0]
        ids.append(uid)
        return uid

    yield make
    ms = config.get_metadata_store()
    for uid in ids:
        ms.execute("DELETE FROM reminders WHERE user_id = %s", (uid,))


def _fields(**over):
    values = {"text": "Call the plumber", "date": "2999-01-01", "time": "09:00", "timezone": ZONE}
    values.update(over)
    return values


def _create(uid, **over):
    out, made = reminders.create(uid, ReminderCreate(id=uuid.uuid4(), **_fields(**over)))
    assert made
    return out


def _db(rid):
    return config.get_metadata_store().fetch_one(
        "SELECT * FROM reminders WHERE id = %s", (str(rid),)
    )


def _set(rid, **values):
    cols = ", ".join(f"{k} = %s" for k in values)
    config.get_metadata_store().execute(
        f"UPDATE reminders SET {cols} WHERE id = %s", (*values.values(), str(rid))
    )


def _mine(rings, uid):
    return [r for r in rings if r.user_id == uid]


def test_create_change_pause_resume_delete(member):
    uid, other = member("a"), member("b")
    body = ReminderCreate(id=uuid.uuid4(), **_fields())
    out, made = reminders.create(uid, body)
    again, made_again = reminders.create(uid, body)
    assert made and not made_again and again.id == out.id
    with pytest.raises(reminders.ReminderError) as taken:
        reminders.create(other, body)
    assert taken.value.code == "id_taken"

    weekly = reminders.change(
        uid, out.id, ReminderFields(**_fields(repeat="week", weekdays=["mon", "thu"]))
    )
    assert weekly.weekdays == ["mon", "thu"] and weekly.date == date(2999, 1, 3)
    assert _db(out.id)["at_time"] == time(9, 0)

    assert reminders.pause(uid, out.id).state == "paused"
    assert _db(out.id)["next_at"] is None
    assert reminders.change(uid, out.id, ReminderFields(**_fields())).state == "paused"
    assert _db(out.id)["next_at"] is None
    assert reminders.resume(uid, out.id).state == "coming_up"
    assert _db(out.id)["next_at"] is not None

    listed = reminders.list_for(uid)
    assert [r.id for r in listed.coming_up] == [out.id]
    assert reminders.list_for(other).coming_up == []
    for call in (reminders.pause, reminders.resume, reminders.done, reminders.delete):
        with pytest.raises(reminders.ReminderError) as missing:
            call(other, out.id)
        assert missing.value.code == "not_found"
    reminders.delete(uid, out.id)
    assert _db(out.id) is None


def test_sweep_done_and_snooze(member):
    uid = member()
    now = datetime.now(timezone.utc)
    once = _create(uid, text="once")
    # An hour ago by the reminder's clock, so that its next ring is not near "later" below.
    hour_ago = (now - timedelta(hours=1)).astimezone(ZoneInfo(ZONE))
    daily = _create(uid, text="daily", repeat="day", date="2020-01-01", time=f"{hour_ago:%H:%M}")
    _set(once.id, next_at=now - timedelta(minutes=1), start_date=now.date() - timedelta(days=1))
    _set(daily.id, next_at=now - timedelta(days=3))

    rings = _mine(reminders.fire_due(now), uid)
    assert sorted(r.text for r in rings) == ["daily", "once"]
    assert _db(once.id)["next_at"] is None and _db(once.id)["due_at"] is not None
    assert _db(daily.id)["next_at"] > now
    assert _mine(reminders.fire_due(now), uid) == []

    assert reminders.snooze(uid, once.id, "ten_minutes").snoozed_until
    with pytest.raises(reminders.ReminderError) as not_due:
        reminders.snooze(uid, once.id, "one_hour")
    assert not_due.value.code == "not_due"
    later = now + timedelta(minutes=11)
    assert [r.text for r in _mine(reminders.fire_due(later), uid)] == ["once"]
    assert _db(once.id)["snoozed_until"] is None

    reminders.done(uid, once.id)
    assert _db(once.id) is None
    reminders.done(uid, daily.id)
    assert _db(daily.id)["due_at"] is None and _db(daily.id)["next_at"] is not None
    reminders.done(uid, daily.id)  # not due: nothing changes


def test_a_regular_ring_keeps_a_later_snooze(member):
    uid = member()
    now = datetime.now(timezone.utc)
    out = _create(uid, repeat="day")
    until = now + timedelta(hours=2)
    _set(out.id, next_at=now - timedelta(minutes=1), due_at=now - timedelta(days=1))
    _set(out.id, snoozed_until=until)

    assert len(_mine(reminders.fire_due(now), uid)) == 1
    assert _db(out.id)["snoozed_until"] == until and _db(out.id)["next_at"] > now
    assert len(_mine(reminders.fire_due(until), uid)) == 1
    assert _db(out.id)["snoozed_until"] is None and _db(out.id)["due_at"] is not None


def test_the_sweep_reads_the_oldest_first_by_snooze_too(member):
    uid = member()
    now = datetime.now(timezone.utc)
    snoozed, plain = _create(uid, text="snoozed", repeat="day"), _create(uid, text="plain")
    _set(snoozed.id, next_at=now - timedelta(minutes=1), snoozed_until=now - timedelta(hours=1))
    _set(plain.id, next_at=now - timedelta(minutes=30))

    rows = config.get_metadata_store().fetch_all(reminders.DUE_SQL, (now, now))
    assert [r["text"] for r in rows if r["user_id"] == uid] == ["snoozed", "plain"]


def test_sweep_keeps_every_3_days(member):
    uid = member()
    zone = ZoneInfo(ZONE)
    now = datetime.now(timezone.utc)
    hour_ago = (now - timedelta(hours=1)).astimezone(zone)
    start = hour_ago.date() - timedelta(days=30)  # so it rang an hour ago
    out = _create(uid, repeat="day", every=3, date=start.isoformat(), time=f"{hour_ago:%H:%M}")
    _set(out.id, next_at=now - timedelta(days=6))

    assert [r.text for r in _mine(reminders.fire_due(now), uid)] == ["Call the plumber"]
    row = _db(out.id)
    assert row["every"] == 3
    assert row["next_at"].astimezone(zone).date() == hour_ago.date() + timedelta(days=3)


def test_a_flip_with_stale_values_changes_nothing(member):
    uid = member()
    out = _create(uid)
    row = _db(out.id)
    now = datetime.now(timezone.utc)
    ms = config.get_metadata_store()
    stale = (now, None, None, str(out.id), uid, row["next_at"] + timedelta(seconds=1), None)
    assert ms.fetch_one(reminders.FLIP_SQL, stale) is None
    assert _db(out.id)["due_at"] is None
    fresh = (now, None, None, str(out.id), uid, row["next_at"], None)
    assert ms.fetch_one(reminders.FLIP_SQL, fresh) is not None


def test_a_disabled_member_waits_and_a_broken_zone_is_paused(member):
    uid, off = member("on"), member("off")
    now = datetime.now(timezone.utc)
    broken, good, waiting = _create(uid), _create(uid, text="good"), _create(off)
    for r in (broken, good, waiting):
        _set(r.id, next_at=now - timedelta(minutes=1))
    _set(broken.id, timezone="Mars/Olympus")
    ms = config.get_metadata_store()
    ms.execute("UPDATE users SET disabled = TRUE WHERE id = %s", (off,))

    rings = reminders.fire_due(now)
    assert [r.text for r in _mine(rings, uid)] == ["good"]
    assert _mine(rings, off) == []
    assert _db(broken.id)["paused"] is True
    assert _db(waiting.id)["due_at"] is None


def test_the_job_takes_its_lock_and_rings_on_the_real_tables(member, monkeypatch):
    from services.notifications import dispatcher
    from signals import reminder_sweep
    from signals.sweep_lock import sweep_lock

    uid = member()
    out = _create(uid)
    _set(out.id, next_at=datetime.now(timezone.utc) - timedelta(seconds=10))
    sent = []
    monkeypatch.setattr(dispatcher, "emit", sent.append)
    with sweep_lock(reminder_sweep.ADVISORY_LOCK_KEY2_REMINDERS) as mine:
        assert mine
        reminder_sweep._sweep()  # another worker holds the lock
        assert sent == []
    reminder_sweep._sweep()
    assert [n.user_id for n in sent if n.user_id == uid] == [uid]


@pytest.mark.parametrize(
    "column, value",
    [
        ("text", ""),
        ("repeat", "hour"),
        ("every", 0),
        ("weekdays", "monday"),
        ("start_date", "1969-12-31"),
        ("start_date", "3000-01-01"),
    ],
)
def test_the_table_refuses_what_the_models_would(member, column, value):
    import psycopg2

    out = _create(member())
    with pytest.raises(psycopg2.IntegrityError):
        _set(out.id, **{column: value})


def test_export_import_and_account_deletion(member, cast, stores):
    uid = member()
    out = _create(uid, repeat="week", weekdays=["mon"])
    _set(out.id, due_at=datetime(2026, 12, 1, tzinfo=timezone.utc))
    _data, filename = user_export.export_user(uid)
    path = user_export._USER_EXPORT_DIR / uid / filename
    before = _db(out.id)
    reminders.delete(uid, out.id)

    email = f"lum1143-{cast.suffix}@home.lan"
    user_export.import_user(path, email, "correct-horse-battery-1")
    ms = config.get_metadata_store()
    new_uid = ms.fetch_one("SELECT id FROM users WHERE email = %s", (email,))["id"]
    cast.ids.append(new_uid)
    after = _db(out.id)
    assert after["user_id"] == new_uid
    for col in ("text", "start_date", "at_time", "timezone", "weekdays", "next_at", "due_at"):
        assert after[col] == before[col], col

    user_erasure._delete_rows(ms, new_uid)
    assert _db(out.id) is None
