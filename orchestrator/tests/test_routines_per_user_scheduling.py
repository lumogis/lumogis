# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Per-user APScheduler routine id wiring (plan ``per_user_batch_jobs``)."""

from __future__ import annotations

import dataclasses
from collections import namedtuple
from datetime import datetime
from datetime import timezone
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
from models.actions import RoutineSpec

_FakeUser = namedtuple("_FakeUser", ["id", "disabled"])


class _FakeJob:
    def __init__(self, job_id: str, sched: MagicMock) -> None:
        self.id = job_id
        self._sched = sched

    def remove(self) -> None:
        self._sched._jobs.pop(self.id, None)


@pytest.fixture
def fake_scheduler(monkeypatch):
    sched = MagicMock()
    sched.running = True
    sched._jobs: dict[str, _FakeJob] = {}

    def add_job(fn, **kwargs):
        jid = kwargs["id"]
        sched._jobs[jid] = _FakeJob(jid, sched)

    def get_job(jid):
        return sched._jobs.get(jid)

    def get_jobs():
        return list(sched._jobs.values())

    sched.add_job.side_effect = add_job
    sched.get_job.side_effect = get_job
    sched.get_jobs.side_effect = get_jobs
    monkeypatch.setattr("config.get_scheduler", lambda: sched)
    return sched


def test_maybe_schedule_uses_per_user_job_id(fake_scheduler, monkeypatch):
    monkeypatch.setattr("config.get_scheduler", lambda: fake_scheduler)
    monkeypatch.setattr("services.routines._routine_jobs", {})

    from services import routines

    spec = RoutineSpec(
        name="weekly_review",
        description="d",
        schedule_cron="0 18 * * 0",
        user_id="alice",
        steps=[{"action_name": "__builtin__weekly_review"}],
        requires_approval=False,
        approved_at=datetime.now(timezone.utc),
        enabled=True,
    )
    routines._maybe_schedule(spec)
    assert "routine_alice_weekly_review" in fake_scheduler._jobs


def test_unschedule_only_removes_target_user_job(fake_scheduler, monkeypatch):
    monkeypatch.setattr("config.get_scheduler", lambda: fake_scheduler)
    monkeypatch.setattr("services.routines._routine_jobs", {})

    from services import routines

    a = RoutineSpec(
        name="weekly_review",
        description="d",
        schedule_cron="0 18 * * 0",
        user_id="alice",
        steps=[{"action_name": "__builtin__weekly_review"}],
        requires_approval=False,
        approved_at=datetime.now(timezone.utc),
        enabled=True,
    )
    b = RoutineSpec(
        name="weekly_review",
        description="d",
        schedule_cron="0 18 * * 0",
        user_id="bob",
        steps=[{"action_name": "__builtin__weekly_review"}],
        requires_approval=False,
        approved_at=datetime.now(timezone.utc),
        enabled=True,
    )
    routines._maybe_schedule(a)
    routines._maybe_schedule(b)
    assert len(fake_scheduler._jobs) == 2
    routines._unschedule("weekly_review", "alice")
    assert "routine_alice_weekly_review" not in fake_scheduler._jobs
    assert "routine_bob_weekly_review" in fake_scheduler._jobs


def test_job_callback_passes_user_id_to_run_routine(monkeypatch):
    from services import routines

    with patch("services.routines.run_routine") as mock_run:
        routines._job_callback("weekly_review", "alice")
    mock_run.assert_called_once_with("weekly_review", user_id="alice")


def test_target_user_ids_returns_enabled_users_when_users_table_populated(monkeypatch):
    from services import routines

    monkeypatch.setattr("services.users.count_users", lambda: 2)
    monkeypatch.setattr(
        "services.users.list_users",
        lambda: [_FakeUser("alice", False), _FakeUser("bob", True)],
    )
    assert routines._target_user_ids() == ["alice"]


def test_target_user_ids_returns_default_when_users_table_empty(monkeypatch):
    from services import routines

    monkeypatch.setattr("services.users.count_users", lambda: 0)
    assert routines._target_user_ids() == ["default"]


def test_ensure_weekly_review_fans_out_to_all_enabled_users(monkeypatch):
    captured: list[RoutineSpec] = []

    def capture(spec: RoutineSpec) -> None:
        captured.append(spec)

    monkeypatch.setattr("services.users.count_users", lambda: 2)
    monkeypatch.setattr(
        "services.users.list_users",
        lambda: [_FakeUser("alice", False), _FakeUser("carol", False)],
    )
    monkeypatch.setattr("services.routines.register_routine", capture)
    from services import routines

    routines._ensure_weekly_review()
    uids = sorted({s.user_id for s in captured if s.name == "weekly_review"})
    assert uids == ["alice", "carol"]
    # The contract the COALESCE upsert relies on: the code never claims an approval.
    assert all(
        s.requires_approval and s.approved_at is None for s in captured if s.name == "weekly_review"
    )


# --------------------------------------------------------------------------
# LUM-1028: scheduling follows the stored approval
#
# These pin how scheduling follows the row and the shape of the statements. They
# are change-detectors, not proof of the SQL (the live module
# tests/integration/test_routines_approval_restart_live.py is). _FakeStore.execute
# raising only protects tests that call register_routine / approve_routine
# directly, because _ensure_* swallows per-member exceptions.
# --------------------------------------------------------------------------


class _FakeStore:
    def __init__(self, fetch_one=None) -> None:
        self._fetch_one = fetch_one
        self.calls: list[tuple[str, tuple]] = []

    def fetch_one(self, query, params=()):
        self.calls.append((query, params))
        return self._fetch_one

    def execute(self, *args, **kwargs):
        raise AssertionError("routines registration/approval must use fetch_one ... RETURNING")


def _spec(name="weekly_review", *, requires_approval=True, approved_at=None) -> RoutineSpec:
    return RoutineSpec(
        name=name,
        description="d",
        schedule_cron="0 18 * * 0",
        user_id="alice",
        steps=[],
        requires_approval=requires_approval,
        approved_at=approved_at,
        enabled=True,
    )


def _use_store(monkeypatch, store) -> None:
    monkeypatch.setattr("services.routines._routine_jobs", {})
    monkeypatch.setattr("config.get_metadata_store", lambda: store)


def test_register_routine_schedules_from_stored_approval(fake_scheduler, monkeypatch):
    from services import routines

    store = _FakeStore(fetch_one={"approved_at": datetime(2026, 12, 1, tzinfo=timezone.utc)})
    _use_store(monkeypatch, store)

    routines.register_routine(_spec())

    assert "routine_alice_weekly_review" in fake_scheduler._jobs
    assert len(store.calls) == 1
    assert "RETURNING approved_at" in store.calls[0][0]
    # The spec's approval is what is sent; the stored one is what is used.
    assert store.calls[0][1][6] is None


def test_register_routine_falls_back_to_spec_when_store_returns_nothing(
    fake_scheduler, monkeypatch
):
    from services import routines

    _use_store(monkeypatch, _FakeStore(fetch_one=None))
    now = datetime.now(timezone.utc)

    routines.register_routine(_spec("weekly_review"))
    routines.register_routine(_spec("inbox_digest", requires_approval=False, approved_at=now))
    # A caller-contract violation: still fails closed.
    routines.register_routine(_spec("probe", requires_approval=True, approved_at=now))

    assert "routine_alice_weekly_review" not in fake_scheduler._jobs
    assert "routine_alice_inbox_digest" in fake_scheduler._jobs
    assert "routine_alice_probe" not in fake_scheduler._jobs


def test_register_routine_stored_null_overrides_spec_approval(fake_scheduler, monkeypatch):
    from services import routines

    _use_store(monkeypatch, _FakeStore(fetch_one={"approved_at": None}))

    routines.register_routine(_spec(approved_at=datetime.now(timezone.utc)))

    assert "routine_alice_weekly_review" not in fake_scheduler._jobs


def test_register_routine_removes_job_the_stored_row_no_longer_allows(fake_scheduler, monkeypatch):
    from services import routines

    _use_store(monkeypatch, _FakeStore(fetch_one={"approved_at": None}))
    jid = "routine_alice_weekly_review"
    fake_scheduler._jobs[jid] = _FakeJob(jid, fake_scheduler)
    routines._routine_jobs[("weekly_review", "alice")] = jid

    routines.register_routine(_spec())

    assert jid not in fake_scheduler._jobs
    assert ("weekly_review", "alice") not in routines._routine_jobs


def test_approve_routine_without_a_row_answers_false(fake_scheduler, monkeypatch):
    from services import routines

    store = _FakeStore(fetch_one=None)
    _use_store(monkeypatch, store)

    assert routines.approve_routine("weekly_review", user_id="alice") is False
    assert len(store.calls) == 1
    assert "RETURNING" in store.calls[0][0]
    assert "routine_alice_weekly_review" not in fake_scheduler._jobs


def test_maybe_schedule_removes_job_when_disabled_or_scheduler_stopped(fake_scheduler, monkeypatch):
    from services import routines

    monkeypatch.setattr("services.routines._routine_jobs", {})
    jid = "routine_alice_inbox_digest"
    spec = _spec("inbox_digest", requires_approval=False, approved_at=datetime.now(timezone.utc))

    routines._maybe_schedule(spec)
    assert jid in fake_scheduler._jobs
    routines._maybe_schedule(dataclasses.replace(spec, enabled=False))
    assert jid not in fake_scheduler._jobs

    routines._maybe_schedule(spec)
    fake_scheduler.running = False
    routines._maybe_schedule(spec)
    assert jid not in fake_scheduler._jobs
