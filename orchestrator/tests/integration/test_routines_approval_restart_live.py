# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A member's routine approval survives a Core restart, on a real Postgres (LUM-1028).

The rule lives in the text of the upsert statement (``_REGISTER_ROUTINE_SQL``): a
fake store cannot prove it, so these tests run the real statement. A "restart" is
``routines.register_all()`` against a fresh fake scheduler, as ``main.py`` does at
start.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from datetime import timezone

import pytest
from models.actions import RoutineSpec
from tests.integration._pgguard import require_postgres

import config
from services import routines


def _connect():
    import os

    from adapters.postgres_store import PostgresStore

    return PostgresStore(
        host=os.environ.get("POSTGRES_HOST", "postgres"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        user=os.environ.get("POSTGRES_USER", "lumogis"),
        password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
        dbname=os.environ.get("POSTGRES_DB", "lumogis"),
    )


class _FakeJob:
    def __init__(self, job_id: str, sched: "_FakeScheduler") -> None:
        self.id = job_id
        self._sched = sched

    def remove(self) -> None:
        self._sched._jobs.pop(self.id, None)


class _FakeScheduler:
    running = True

    def __init__(self) -> None:
        self._jobs: dict[str, _FakeJob] = {}

    def add_job(self, fn, **kwargs) -> None:
        self._jobs[kwargs["id"]] = _FakeJob(kwargs["id"], self)

    def get_job(self, jid):
        return self._jobs.get(jid)

    def get_jobs(self):
        return list(self._jobs.values())


@pytest.fixture
def live_ms(monkeypatch):
    try:
        ms = _connect()
        if not ms.ping():
            raise RuntimeError("postgres ping failed")
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Postgres")
    monkeypatch.setitem(config._instances, "metadata_store", ms)
    try:
        yield ms
    finally:
        ms.close()


def _new_uid() -> str:
    return f"lum1028-{uuid.uuid4().hex[:8]}"


@pytest.fixture
def member(live_ms, monkeypatch):
    uid = _new_uid()
    monkeypatch.setattr(routines, "_target_user_ids", lambda: [uid])
    monkeypatch.setattr(routines, "_routine_jobs", {})
    try:
        yield uid
    finally:
        live_ms.execute("DELETE FROM routines WHERE user_id = %s", (uid,))


@pytest.fixture
def two_members(live_ms, monkeypatch):
    a, b = _new_uid(), _new_uid()
    monkeypatch.setattr(routines, "_target_user_ids", lambda: [a, b])
    monkeypatch.setattr(routines, "_routine_jobs", {})
    try:
        yield a, b
    finally:
        live_ms.execute("DELETE FROM routines WHERE user_id IN (%s, %s)", (a, b))


def _install_scheduler(monkeypatch) -> _FakeScheduler:
    sched = _FakeScheduler()
    monkeypatch.setattr(config, "get_scheduler", lambda: sched)
    return sched


def _restart(monkeypatch) -> _FakeScheduler:
    """Simulate a Core restart: a fresh scheduler, then the start-up registration."""
    sched = _install_scheduler(monkeypatch)
    monkeypatch.setattr(routines, "_routine_jobs", {})
    routines.register_all()
    return sched


def _row(ms, uid, name):
    return ms.fetch_one(
        "SELECT requires_approval, approved_at, description FROM routines "
        "WHERE user_id = %s AND name = %s",
        (uid, name),
    )


def _job(uid, name) -> str:
    return f"routine_{uid}_{name}"


def _listed(uid, name) -> dict:
    return next(r for r in routines.list_routines(user_id=uid) if r["name"] == name)


def test_weekly_review_approval_survives_restart(live_ms, member, monkeypatch):
    uid = member
    sched = _restart(monkeypatch)
    row = _row(live_ms, uid, "weekly_review")
    assert row["requires_approval"] is True and row["approved_at"] is None
    assert _job(uid, "weekly_review") not in sched._jobs

    assert routines.approve_routine("weekly_review", user_id=uid) is True
    approved = _row(live_ms, uid, "weekly_review")["approved_at"]
    assert approved is not None

    live_ms.execute(
        "UPDATE routines SET description = 'stale' WHERE user_id = %s AND name = 'weekly_review'",
        (uid,),
    )
    sched = _restart(monkeypatch)

    row = _row(live_ms, uid, "weekly_review")
    assert row["approved_at"] == approved
    assert _job(uid, "weekly_review") in sched._jobs
    assert row["description"] != "stale"
    listed = _listed(uid, "weekly_review")
    assert listed["approved"] is True and listed["scheduled"] is True


def test_revoked_weekly_review_stays_revoked_after_restart(live_ms, member, monkeypatch):
    uid = member
    _restart(monkeypatch)
    assert routines.approve_routine("weekly_review", user_id=uid) is True
    assert routines.revoke_routine("weekly_review", user_id=uid) is True

    sched = _restart(monkeypatch)

    assert _row(live_ms, uid, "weekly_review")["approved_at"] is None
    assert _job(uid, "weekly_review") not in sched._jobs


def test_inbox_digest_stays_auto_approved_across_restart(live_ms, member, monkeypatch):
    uid = member
    sched1 = _restart(monkeypatch)
    first = _row(live_ms, uid, "inbox_digest")["approved_at"]
    assert first is not None
    assert _job(uid, "inbox_digest") in sched1._jobs

    sched2 = _restart(monkeypatch)
    # Deliberate change-detector: the stored value is kept, not refreshed to now().
    assert _row(live_ms, uid, "inbox_digest")["approved_at"] == first
    assert _job(uid, "inbox_digest") in sched2._jobs

    assert routines.revoke_routine("inbox_digest", user_id=uid) is True
    sched3 = _restart(monkeypatch)
    # Auto-approved: re-approved at start, as before this fix.
    assert _row(live_ms, uid, "inbox_digest")["approved_at"] is not None
    assert _job(uid, "inbox_digest") in sched3._jobs


def test_newly_required_approval_clears_an_old_auto_approval(live_ms, member, monkeypatch):
    uid = member
    name = "lum1028_consent_probe"
    sched = _install_scheduler(monkeypatch)

    def spec(*, required: bool, approved_at):
        return RoutineSpec(
            name=name,
            description="p",
            schedule_cron="0 3 * * *",
            user_id=uid,
            steps=[],
            requires_approval=required,
            approved_at=approved_at,
            enabled=True,
        )

    routines.register_routine(spec(required=False, approved_at=datetime.now(timezone.utc)))
    row = _row(live_ms, uid, name)
    assert row["requires_approval"] is False and row["approved_at"] is not None
    assert _job(uid, name) in sched._jobs

    routines.register_routine(spec(required=True, approved_at=None))
    row = _row(live_ms, uid, name)
    assert row["requires_approval"] is True and row["approved_at"] is None
    assert _job(uid, name) not in sched._jobs

    # Control: a still-required approval is kept, and its job is added back.
    assert routines.approve_routine(name, user_id=uid) is True
    routines.register_routine(spec(required=True, approved_at=None))
    assert _row(live_ms, uid, name)["approved_at"] is not None
    assert _job(uid, name) in sched._jobs

    # Required -> auto-approved: the stored approval wins over the incoming one.
    kept = _row(live_ms, uid, name)["approved_at"]
    routines.register_routine(spec(required=False, approved_at=datetime.now(timezone.utc)))
    row = _row(live_ms, uid, name)
    assert row["requires_approval"] is False and row["approved_at"] == kept
    assert _job(uid, name) in sched._jobs


def test_approval_is_kept_per_member(live_ms, two_members, monkeypatch):
    a, b = two_members
    _restart(monkeypatch)
    for uid in (a, b):
        assert _row(live_ms, uid, "weekly_review")["approved_at"] is None

    assert routines.approve_routine("weekly_review", user_id=a) is True
    approved_a = _row(live_ms, a, "weekly_review")["approved_at"]

    sched = _restart(monkeypatch)

    assert _row(live_ms, a, "weekly_review")["approved_at"] == approved_a
    assert _job(a, "weekly_review") in sched._jobs
    assert _row(live_ms, b, "weekly_review")["approved_at"] is None
    assert _job(b, "weekly_review") not in sched._jobs
    listed_b = _listed(b, "weekly_review")
    assert listed_b["approved"] is False and listed_b["scheduled"] is False
    count = live_ms.fetch_one(
        "SELECT count(*) AS n FROM routines WHERE user_id IN (%s, %s)", (a, b)
    )
    assert count["n"] == 4


def test_approve_without_a_row_is_refused(live_ms, member, monkeypatch):
    uid = member
    sched = _install_scheduler(monkeypatch)

    assert routines.approve_routine("weekly_review", user_id=uid) is False
    assert _row(live_ms, uid, "weekly_review") is None
    assert sched._jobs == {}

    _restart(monkeypatch)
    assert routines.approve_routine("weekly_review", user_id=uid) is True
    assert _row(live_ms, uid, "weekly_review")["approved_at"] is not None
