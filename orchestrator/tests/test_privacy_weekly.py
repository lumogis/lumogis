# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Unit tests for ``signals/privacy_weekly.py`` (LUM-1038).

The job is driven with a frozen ``now`` against patched collaborators: the member list, the
batched zone read, the counts and ``emit``. Counts and week maths are proven in
``test_online_activity.py``; here the subject is who gets one notification, when, and what
it says and links to.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
from signals import privacy_weekly as pw

from services import online_activity

UTC = timezone.utc
# Mon 2026-12-14 09:05 in Berlin (08:05Z) and in UTC
MON_BERLIN = datetime(2026, 12, 14, 8, 5, tzinfo=UTC)
MON_UTC = datetime(2026, 12, 14, 9, 5, tzinfo=UTC)


def _user(uid, disabled=False):
    return SimpleNamespace(id=uid, disabled=disabled)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.delenv("TZ", raising=False)
    e = SimpleNamespace(
        users=[_user("alice")],
        zones={"alice": "Europe/Berlin"},
        counts={"alice": (2, 0, 3)},
        counted_with=[],
        recorded=None,
        emit=MagicMock(),
    )
    monkeypatch.setattr("services.users.list_users", lambda: e.users)
    monkeypatch.setattr(pw, "_load_brief_timezones", lambda: dict(e.zones))
    monkeypatch.setattr("services.online_activity.recorded_since", lambda: e.recorded)

    def counts(user_id, week, *, tz, now=None):
        e.counted_with.append((user_id, week, tz))
        value = e.counts[user_id]
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr("services.online_activity.member_counts", counts)
    monkeypatch.setattr("services.notifications.dispatcher.emit", e.emit)
    return e


def _emitted(env):
    return [c.args[0] for c in env.emit.call_args_list]


def test_weekly_sends_on_monday_9_local(env):
    pw._run_weekly(MON_BERLIN)
    (note,) = _emitted(env)
    assert note.notification_type.value == "privacy_weekly"
    assert note.body == "2 of your 5 chat questions went to an online AI model."
    assert note.metadata["target_path"] == "/settings/online?week=1"
    assert env.counted_with == [("alice", 1, ZoneInfo("Europe/Berlin"))]


def test_weekly_skips_disabled_users(env):
    env.users = [_user("alice", disabled=True)]
    pw._run_weekly(MON_BERLIN)
    assert env.counted_with == [] and env.emit.call_count == 0


def test_weekly_user_without_zone_uses_utc_quietly_and_links_utc_weeks(env, caplog):
    env.zones = {}
    caplog.set_level(logging.DEBUG)
    pw._run_weekly(MON_UTC)
    (note,) = _emitted(env)
    assert env.counted_with[0][2] == ZoneInfo("UTC")
    assert note.metadata["target_path"] == "/settings/online?week=1&tz=UTC"
    # 24 hourly ticks across the day: the job's own gate never logs the fallback warning.
    for hour in range(24):
        pw._enumerate_users(MON_UTC.replace(hour=hour))
    assert not [r for r in caplog.records if "notification_timezone_fallback" in r.getMessage()]


def test_weekly_user_without_zone_goes_by_the_servers_as_quiet_hours_do(env, monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Berlin")
    env.zones = {}
    pw._run_weekly(MON_UTC)
    assert env.emit.call_count == 0  # 10:05 in Berlin
    pw._run_weekly(MON_BERLIN)
    (note,) = _emitted(env)
    assert env.counted_with[0][2] == ZoneInfo("Europe/Berlin")
    assert note.metadata["target_path"] == "/settings/online?week=1&tz=Europe/Berlin"


def test_weekly_invalid_saved_zone_is_treated_as_unset(env):
    env.zones = {"alice": "Mars/Base"}
    pw._run_weekly(MON_UTC)
    assert _emitted(env)[0].metadata["target_path"].endswith("&tz=UTC")


def test_weekly_skips_week_before_record_started(env):
    week_start = datetime(2026, 12, 7, 0, 0, tzinfo=ZoneInfo("Europe/Berlin"))
    env.recorded = week_start + timedelta(days=2)
    pw._run_weekly(MON_BERLIN)
    assert env.counted_with == [] and env.emit.call_count == 0
    for ok in (None, week_start - timedelta(days=30)):
        env.recorded = ok
        env.emit.reset_mock()
        pw._run_weekly(MON_BERLIN)
        assert env.emit.call_count == 1


@pytest.mark.parametrize(
    "now",
    [
        datetime(2026, 12, 14, 9, 5, tzinfo=ZoneInfo("Europe/Berlin")).replace(hour=10),
        datetime(2026, 12, 15, 9, 5, tzinfo=ZoneInfo("Europe/Berlin")),
    ],
)
def test_weekly_skips_other_hours_and_days(env, now):
    pw._run_weekly(now.astimezone(UTC))
    assert env.counted_with == [] and env.emit.call_count == 0


def test_weekly_skips_members_with_no_questions(env):
    env.counts = {"alice": (0, 0, 0)}
    pw._run_weekly(MON_BERLIN)
    assert env.counted_with and env.emit.call_count == 0


def test_weekly_per_user_isolation(env, caplog):
    env.users = [_user("alice"), _user("bob")]
    env.zones = {"alice": "Europe/Berlin", "bob": "Europe/Berlin"}
    env.counts = {"alice": RuntimeError("db down"), "bob": (1, 0, 0)}
    caplog.set_level(logging.WARNING)
    pw._run_weekly(MON_BERLIN)
    assert [n.user_id for n in _emitted(env)] == ["bob"]
    assert len([r for r in caplog.records if "privacy_weekly: skipped" in r.getMessage()]) == 1


def test_weekly_lock_not_acquired_is_noop(env, monkeypatch):
    seen = {}

    @contextmanager
    def no_lock(key2):
        seen["key2"] = key2
        yield False

    monkeypatch.setattr(pw, "sweep_lock", no_lock)
    pw._send_weekly()
    assert seen["key2"] == 42
    assert env.counted_with == [] and env.emit.call_count == 0


def test_weekly_holds_the_lock_while_it_runs(env, monkeypatch):
    @contextmanager
    def lock(key2):
        yield True

    monkeypatch.setattr(pw, "sweep_lock", lock)
    monkeypatch.setattr(pw, "_run_weekly", MagicMock())
    pw._send_weekly()
    pw._run_weekly.assert_called_once()


def test_weekly_imports_the_shared_lock_helper():
    from signals import sweep_lock

    assert pw.sweep_lock is sweep_lock.sweep_lock


def test_weekly_never_calls_member_week(env, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the job reads counts only")

    monkeypatch.setattr(online_activity, "member_week", boom)
    pw._run_weekly(MON_BERLIN)
    assert env.emit.call_count == 1


def test_weekly_list_users_failure_ends_the_tick_quietly(env, monkeypatch):
    def boom():
        raise RuntimeError("db down")

    monkeypatch.setattr("services.users.list_users", boom)
    pw._run_weekly(MON_BERLIN)  # must not raise
    assert env.emit.call_count == 0


def test_weekly_payload_has_no_titles_or_models(env):
    pw._run_weekly(MON_BERLIN)
    (note,) = _emitted(env)
    assert set(note.metadata) == {"target_path", "online", "total"}
    text = " ".join([note.title, note.body, *map(str, note.metadata.values())]).lower()
    for leak in ("claude", "chatgpt", "lease", "library"):
        assert leak not in text


def test_start_and_stop_register_job(monkeypatch):
    jobs = {}

    class _Job:
        def remove(self):
            jobs.pop("privacy_weekly", None)

    class _Sched:
        running = True

        def add_job(self, fn, **kw):
            jobs[kw["id"]] = kw

        def get_job(self, job_id):
            return _Job() if job_id in jobs else None

    monkeypatch.setattr("config.get_scheduler", lambda: _Sched())
    pw.start()
    assert jobs["privacy_weekly"]["trigger"] == "cron" and jobs["privacy_weekly"]["minute"] == 5
    pw.stop()
    assert jobs == {}


def test_signals_start_all_starts_and_stops_the_job():
    import inspect

    import signals

    assert "start_privacy_weekly()" in inspect.getsource(signals.start_all)
    assert "stop_privacy_weekly()" in inspect.getsource(signals.stop_all)
