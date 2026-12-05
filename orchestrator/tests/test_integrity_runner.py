# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Runner, lock, scheduler and small adapters of the Data check (LUM-970 Pass 2)."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import psycopg2
import pytest
from adapters.qdrant_store import QdrantStore
from services.integrity import checks
from services.integrity import runner
from services.integrity import store

import config
from services import consolidation_lock


class Handle:
    def __init__(self) -> None:
        self.exited = 0

    def __exit__(self, *a) -> None:
        self.exited += 1


class SyncExecutor:
    def __init__(self) -> None:
        self.submitted: list = []

    def submit(self, fn, *args):
        self.submitted.append((fn, args))
        fn(*args)


@pytest.fixture
def rec(monkeypatch):
    """Runner with the lock, executor and store replaced by recorders."""
    state = SimpleNamespace(handle=Handle(), runs=[], finished=[], lock_result="handle")
    ex = SyncExecutor()
    monkeypatch.setattr(runner, "_EXECUTOR", ex)
    monkeypatch.setattr(runner.data_folders, "folders_ok", lambda: True)

    def acquire(k1, k2, *, raise_on_error=False):
        assert (k1, k2) == (8420970, 1) and raise_on_error is True
        if isinstance(state.lock_result, Exception):
            raise state.lock_result
        return None if state.lock_result is None else state.handle

    monkeypatch.setattr(runner, "try_acquire_session_lock", acquire)
    monkeypatch.setattr(store, "create_run", lambda m, t, by: state.runs.append((m, t, by)) or 7)
    monkeypatch.setattr(
        store,
        "finish_run",
        lambda rid, status, counts, error=None: state.finished.append((rid, status, counts, error)),
    )
    monkeypatch.setattr(store, "open_counts", lambda: {"file_untracked": 0})
    monkeypatch.setattr(store, "prune_old", lambda: state.finished.append("pruned"))
    monkeypatch.setattr(store, "upsert_findings", lambda run_id, drafts: len(list(drafts)))
    monkeypatch.setattr(
        store,
        "resolve_unseen",
        lambda run_id, kinds, keep_missing_like=(): state.finished.append(
            ("unseen", list(kinds), list(keep_missing_like))
        ),
    )
    monkeypatch.setattr(store, "resolve_refs", lambda *a: None)
    monkeypatch.setattr(store, "get_checksum_cursor", lambda: store.ChecksumCursor())
    monkeypatch.setattr(
        store, "set_checksum_cursor", lambda c: state.finished.append(("cursor", c))
    )
    monkeypatch.setattr(checks, "iter_file_untracked", lambda stats: iter(()))
    monkeypatch.setattr(checks, "iter_file_missing", lambda stats: iter(()))
    monkeypatch.setattr(checks, "iter_vector_findings", lambda stats: iter(()))
    monkeypatch.setattr(checks, "vectors_available", lambda: True)
    state.executor = ex
    return state


def test_start_run_raises_when_the_lock_is_busy_and_creates_no_run(rec) -> None:
    rec.lock_result = None
    with pytest.raises(runner.IntegrityCheckRunning):
        runner.start_run("full", "admin")
    assert rec.runs == [] and rec.executor.submitted == []


def test_start_run_database_error_is_not_read_as_busy(rec) -> None:
    rec.lock_result = psycopg2.OperationalError("connection refused")
    with pytest.raises(psycopg2.OperationalError):
        runner.start_run("full", "admin")
    assert rec.runs == []


def test_start_run_releases_the_lock_when_the_run_row_cannot_be_written(rec, monkeypatch) -> None:
    monkeypatch.setattr(store, "create_run", lambda *a: (_ for _ in ()).throw(RuntimeError("db")))
    with pytest.raises(RuntimeError):
        runner.start_run("full", "admin")
    assert rec.handle.exited == 1 and rec.executor.submitted == []


def test_start_run_releases_the_lock_when_submit_fails(rec, monkeypatch) -> None:
    monkeypatch.setattr(
        runner._EXECUTOR, "submit", lambda *a: (_ for _ in ()).throw(RuntimeError("full"))
    )
    with pytest.raises(RuntimeError):
        runner.start_run("full", "admin")
    assert rec.handle.exited == 1
    # VERIFY-PLAN: the run row is not left "running" when nothing will run it
    (rid, status, _counts, error) = next(f for f in rec.finished if isinstance(f, tuple))
    assert (rid, status) == (7, "failed") and "not started" in error


def test_nightly_prunes_even_when_a_producer_failed(rec, monkeypatch) -> None:
    """VERIFY-PLAN: retention runs every nightly run, not only clean ones."""

    def boom(stats):
        raise RuntimeError("qdrant is down")
        yield  # pragma: no cover

    monkeypatch.setattr(checks, "iter_vector_findings", boom)
    monkeypatch.setattr(runner.config, "get_integrity_checksum_budget_seconds", lambda: 0)
    runner.start_run("full", "schedule", with_checksum=True)
    assert "pruned" in rec.finished
    runner.start_run("full", "admin")
    assert rec.finished.count("pruned") == 1  # an admin run never prunes


def test_skipped_library_root_keeps_its_missing_findings_open(rec, monkeypatch) -> None:
    """VERIFY-PLAN: a library root skipped as not mounted resolves none of its findings."""

    def missing(stats):
        stats.skipped_library_likes.append("/media/lib/%")
        return iter(())

    monkeypatch.setattr(checks, "iter_file_missing", missing)
    runner.start_run("full", "admin")
    unseen = next(f for f in rec.finished if isinstance(f, tuple) and f[0] == "unseen")
    assert "file_missing" in unseen[1] and unseen[2] == ["/media/lib/%"]
    rid, status, counts, error = next(f for f in rec.finished if isinstance(f, tuple) and f[0] == 7)
    assert "skipped_library_likes" not in counts["stats"]


def test_a_run_releases_the_lock_when_a_producer_fails(rec, monkeypatch) -> None:
    def boom(stats):
        raise RuntimeError("qdrant is down")
        yield  # pragma: no cover

    monkeypatch.setattr(checks, "iter_vector_findings", boom)
    assert runner.start_run("full", "admin", started_by="a1") == 7
    (rid, status, counts, error) = next(
        f for f in rec.finished if isinstance(f, tuple) and f[0] == 7
    )
    assert status == "failed" and "vectors" in error and "RuntimeError" in error
    assert rec.handle.exited == 1
    # the failed producer's kinds are not resolved; the others are
    unseen = next(f for f in rec.finished if isinstance(f, tuple) and f[0] == "unseen")
    assert unseen[1] == ["file_untracked", "file_missing"]
    assert rec.runs == [("full", "admin", "a1")]


def test_unexpected_error_still_finishes_the_run_and_releases_the_lock(rec, monkeypatch) -> None:
    monkeypatch.setattr(
        store, "resolve_unseen", lambda *a, **k: (_ for _ in ()).throw(ValueError("x"))
    )
    runner.start_run("full", "admin")
    rid, status, counts, error = next(f for f in rec.finished if isinstance(f, tuple) and f[0] == 7)
    assert status == "failed" and error.startswith("ValueError")
    assert rec.handle.exited == 1


def test_missing_file_check_is_skipped_while_a_data_folder_is_not_in_place(
    rec, monkeypatch
) -> None:
    monkeypatch.setattr(runner.data_folders, "folders_ok", lambda: False)
    monkeypatch.setattr(
        checks, "iter_file_missing", lambda stats: (_ for _ in ()).throw(AssertionError("ran"))
    )
    runner.start_run("full", "admin")
    unseen = next(f for f in rec.finished if isinstance(f, tuple) and f[0] == "unseen")
    assert "file_missing" not in unseen[1] and "file_untracked" in unseen[1]


def test_missing_iter_points_skips_vector_kinds_and_records_it(rec, monkeypatch) -> None:
    monkeypatch.setattr(checks, "vectors_available", lambda: False)
    runner.start_run("full", "admin")
    unseen = next(f for f in rec.finished if isinstance(f, tuple) and f[0] == "unseen")
    assert "vectors_orphaned" not in unseen[1] and "document_no_vectors" not in unseen[1]
    _rid, status, counts, _err = next(f for f in rec.finished if isinstance(f, tuple) and f[0] == 7)
    assert status == "done" and counts["stats"]["vectors_skipped"] == 1


def test_admin_full_run_skips_checksum_and_nightly_includes_it(rec, monkeypatch) -> None:
    calls: list[float] = []

    def fake_pass(budget, cursor, stats, **kw):
        calls.append(budget)
        return checks.ChecksumResult([], store.ChecksumCursor(), True, [])

    monkeypatch.setattr(checks, "checksum_pass", fake_pass)
    monkeypatch.setenv("LUMOGIS_INTEGRITY_CHECKSUM_BUDGET_SECONDS", "123")
    runner.start_run("full", "admin")
    assert calls == []
    runner.run_scheduled()
    assert calls == [123]
    assert "pruned" in rec.finished  # retention runs on the nightly run only
    rec.finished.clear()
    runner.start_run("full", "admin")
    assert "pruned" not in rec.finished


def test_checksum_budget_zero_disables_the_pass(rec, monkeypatch) -> None:
    monkeypatch.setattr(
        checks, "checksum_pass", lambda *a, **k: (_ for _ in ()).throw(AssertionError("ran"))
    )
    monkeypatch.setenv("LUMOGIS_INTEGRITY_CHECKSUM_BUDGET_SECONDS", "0")
    runner.run_scheduled()
    _rid, status, *_ = next(f for f in rec.finished if isinstance(f, tuple) and f[0] == 7)
    assert status == "done"


def test_scheduled_run_skips_when_busy_and_on_database_error(rec, caplog) -> None:
    rec.lock_result = None
    with caplog.at_level(logging.INFO):
        runner.run_scheduled()
    assert "skipped" in caplog.text and rec.runs == []
    rec.lock_result = psycopg2.OperationalError("down")
    with caplog.at_level(logging.WARNING):
        runner.run_scheduled()  # must not raise into the scheduler
    assert rec.runs == []


def test_action_lock_busy_raises_and_free_releases(rec) -> None:
    rec.lock_result = None
    with pytest.raises(runner.IntegrityCheckRunning):
        with runner.action_lock():
            pass
    rec.lock_result = "handle"
    with runner.action_lock():
        assert rec.handle.exited == 0
    assert rec.handle.exited == 1


# -- the shared lock helper --------------------------------------------------


class _Cursor:
    def __init__(self, fail: bool) -> None:
        self.fail = fail

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, *a):
        if self.fail:
            raise psycopg2.OperationalError("lost connection")

    def fetchone(self):
        return {"ok": True}


class _Conn:
    def __init__(self, fail: bool) -> None:
        self.fail, self.closed = fail, False

    def cursor(self, **kw):
        return _Cursor(self.fail)

    def close(self):
        self.closed = True


def test_try_acquire_session_lock_raises_only_when_asked(monkeypatch) -> None:
    conns: list[_Conn] = []

    def opener(dsn):
        conns.append(_Conn(fail=True))
        return conns[-1]

    monkeypatch.setattr(consolidation_lock, "_open_checkout_connection", opener)
    assert consolidation_lock.try_acquire_session_lock(1, 2) is None  # consolidation behaviour
    with pytest.raises(psycopg2.OperationalError):
        consolidation_lock.try_acquire_session_lock(1, 2, raise_on_error=True)
    assert all(c.closed for c in conns) and len(conns) == 2


def test_consolidation_lock_still_delegates(monkeypatch) -> None:
    monkeypatch.setattr(consolidation_lock, "_open_checkout_connection", lambda dsn: _Conn(False))
    handle = consolidation_lock.try_acquire_consolidation_lock("u", "person")
    assert handle is not None and handle._key1 == consolidation_lock.CONSOLIDATION_ADVISORY_KEY1


# -- config and scheduler -----------------------------------------------------


def test_config_getters_fall_back_on_invalid_values(monkeypatch, caplog) -> None:
    monkeypatch.delenv("LUMOGIS_INTEGRITY_CHECK_CRON", raising=False)
    assert config.get_integrity_check_cron() == ("30", "4", "*", "*", "*")
    monkeypatch.setenv("LUMOGIS_INTEGRITY_CHECK_CRON", "0 2 * * 1")
    assert config.get_integrity_check_cron() == ("0", "2", "*", "*", "1")
    monkeypatch.setenv("LUMOGIS_INTEGRITY_CHECK_CRON", "bad")
    with caplog.at_level(logging.WARNING):
        assert config.get_integrity_check_cron() == ("30", "4", "*", "*", "*")
    assert "bad" in caplog.text
    monkeypatch.setenv("LUMOGIS_INTEGRITY_CHECKSUM_BUDGET_SECONDS", "-3")
    assert config.get_integrity_checksum_budget_seconds() == 600
    monkeypatch.setenv("LUMOGIS_INTEGRITY_CHECKSUM_BUDGET_SECONDS", "nope")
    assert config.get_integrity_checksum_budget_seconds() == 600
    monkeypatch.setenv("LUMOGIS_INTEGRITY_CHECKSUM_BUDGET_SECONDS", "0")
    assert config.get_integrity_checksum_budget_seconds() == 0
    monkeypatch.setenv("LUMOGIS_INTEGRITY_CHECK_ENABLED", "false")
    assert config.get_integrity_check_enabled() is False
    monkeypatch.delenv("LUMOGIS_INTEGRITY_CHECK_ENABLED")
    assert config.get_integrity_check_enabled() is True


def _boot_and_collect_jobs(monkeypatch) -> list[dict]:
    import main
    from fastapi.testclient import TestClient

    jobs: list[dict] = []
    sched = config.get_scheduler()
    monkeypatch.setattr(sched, "add_job", lambda *a, **k: jobs.append({"args": a, **k}))
    with TestClient(main.app):
        pass
    return [j for j in jobs if j.get("id") == "integrity_check"]


def test_scheduler_registration_uses_the_env_cron(monkeypatch) -> None:
    monkeypatch.setenv("LUMOGIS_INTEGRITY_CHECK_CRON", "0 2 * * 1")
    (job,) = _boot_and_collect_jobs(monkeypatch)
    assert (job["minute"], job["hour"], job["day_of_week"]) == ("0", "2", "1")
    assert job["trigger"] == "cron" and job["max_instances"] == 1 and job["coalesce"] is True
    assert job["args"][0].__name__ == "run_scheduled"


def test_scheduler_registration_bad_cron_value_falls_back_not_refuses_boot(monkeypatch) -> None:
    """VERIFY-PLAN: five fields with a bad value made add_job raise in lifespan."""
    import main
    from fastapi.testclient import TestClient

    monkeypatch.setenv("LUMOGIS_INTEGRITY_CHECK_CRON", "30 x * * *")
    jobs: list[dict] = []

    def add_job(*a, **k):
        if k.get("id") == "integrity_check" and k.get("hour") == "x":
            raise ValueError('Unrecognized expression "x" for field "hour"')
        jobs.append(k)

    monkeypatch.setattr(config.get_scheduler(), "add_job", add_job)
    with TestClient(main.app):
        pass
    (job,) = [j for j in jobs if j.get("id") == "integrity_check"]
    assert (job["minute"], job["hour"], job["day_of_week"]) == ("30", "4", "*")


@pytest.mark.parametrize("cron", [None, "bad"], ids=["default", "invalid-falls-back"])
def test_scheduler_registration_default_and_invalid_use_0430(monkeypatch, cron) -> None:
    if cron is None:
        monkeypatch.delenv("LUMOGIS_INTEGRITY_CHECK_CRON", raising=False)
    else:
        monkeypatch.setenv("LUMOGIS_INTEGRITY_CHECK_CRON", cron)
    (job,) = _boot_and_collect_jobs(monkeypatch)
    assert (job["minute"], job["hour"]) == ("30", "4")


def test_scheduler_registration_disabled_registers_no_job(monkeypatch) -> None:
    monkeypatch.setenv("LUMOGIS_INTEGRITY_CHECK_ENABLED", "false")
    assert _boot_and_collect_jobs(monkeypatch) == []


# -- QdrantStore.iter_points ----------------------------------------------------


class _Pt:
    def __init__(self, i, payload):
        self.id, self.payload = i, payload


class _Client:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def scroll(self, **kw):
        self.calls.append(kw)
        return self.pages[len(self.calls) - 1]

    def retrieve(self, **kw):
        self.calls.append(kw)
        return [_Pt("a", {"user_id": "u"})]


def test_iter_points_pages_payload_only_and_is_lazy() -> None:
    client = _Client(
        [([_Pt("p1", {"file_path": "/a"}), _Pt("p2", {})], "next"), ([_Pt("p3", None)], None)]
    )
    qs = QdrantStore.__new__(QdrantStore)
    qs._client = client
    gen = qs.iter_points("documents", payload_fields=["file_path"], batch_size=2)
    assert client.calls == []  # a generator: nothing is read until iterated
    got = list(gen)
    assert [g["id"] for g in got] == ["p1", "p2", "p3"] and got[2]["payload"] == {}
    assert all(
        c["with_vectors"] is False and c["with_payload"] == ["file_path"] for c in client.calls
    )
    assert client.calls[1]["offset"] == "next" and len(client.calls) == 2


def test_retrieve_payloads_returns_only_existing_ids_in_one_request() -> None:
    client = _Client([])
    qs = QdrantStore.__new__(QdrantStore)
    qs._client = client
    assert qs.retrieve_payloads("documents", ["a", "b"], payload_fields=["user_id"]) == {
        "a": {"user_id": "u"}
    }
    assert len(client.calls) == 1 and qs.retrieve_payloads("documents", [], payload_fields=[]) == {}
