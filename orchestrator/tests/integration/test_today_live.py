# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The morning message (LUM-950) on a real Postgres: who is a member, and one run end to end
with a stored reminder and a stored email. Only the notification itself is replaced.
"""
# ruff: noqa: F811 - pytest fixtures are imported by name and requested by name

from __future__ import annotations

import uuid
from datetime import datetime
from datetime import timezone

import pytest
from models.reminders import ReminderCreate
from services.notifications import dispatcher
from signals import triage_reminders
from tests.integration._kg_live import live_pg  # noqa: F401 (fixture)

from services import reminders
from services import today


@pytest.fixture
def members(live_pg):
    ids = []

    def make(*, disabled=False):
        uid = f"today-{uuid.uuid4().hex[:10]}"
        live_pg.execute(
            "INSERT INTO users (id, email, password_hash, role, disabled) "
            "VALUES (%s, %s, 'x', 'user', %s)",
            (uid, f"{uid}@lumogis.invalid", disabled),
        )
        ids.append(uid)
        return uid

    yield make
    for uid in ids:
        live_pg.execute("DELETE FROM reminders WHERE user_id = %s", (uid,))
        live_pg.execute("DELETE FROM signals WHERE user_id = %s", (uid,))
        live_pg.execute("DELETE FROM users WHERE id = %s", (uid,))


def test_the_members_are_those_whose_account_is_on(members):
    on, off = members(), members(disabled=True)
    found = triage_reminders._active_members()
    assert on in found and off not in found


def test_one_run_with_a_reminder_and_an_email(members, live_pg, monkeypatch):
    uid, other = members(), members()
    reminder = ReminderCreate(
        id=uuid.uuid4(), text="Pay the rent", date="2999-01-01", time="09:00", timezone="UTC"
    )
    reminders.create(uid, reminder)
    live_pg.execute(
        "UPDATE reminders SET due_at = NOW(), next_at = NULL WHERE user_id = %s", (uid,)
    )
    live_pg.execute(
        "INSERT INTO signals (signal_id, user_id, source_id, title, url, importance_score) "
        "VALUES (%s, %s, 'mail', 'Invoice', 'imap://x/1', 0.9)",
        (str(uuid.uuid4()), uid),
    )
    sent = []
    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(dispatcher, "emit", sent.append)
    monkeypatch.setattr(today, "house_needs", lambda _now, _zone: None)
    monkeypatch.setattr(triage_reminders, "_BRIEF_HOUR", datetime.now(timezone.utc).hour)

    triage_reminders._run_morning_briefs()

    (note,) = [n for n in sent if n.user_id in (uid, other)]
    assert note.user_id == uid
    assert (note.title, note.body) == ("Today", "Reminder: Pay the rent. 1 email needs you.")
