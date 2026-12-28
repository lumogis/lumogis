# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Tests for orchestrator/services/deduplication.py — Pass 4b KG Quality Pipeline.

Test groups:
  1. The search: asks real pairs once, never merges, shows its failures
  4. Winner selection (mention_count, UUID tie-break)
  5. Run lifecycle (row created at start, updated on completion, error handling)
  6. Interrupted run (finished_at IS NULL on next start → fresh run)
  7. POST /entities/deduplicate route (202 with run_ids per member, 409, 500)
  8. run_id / failed contract (LUM-985)
  9. Run-ledger helpers (stale window, latest-batch summary, pre-created rows)

The name rule has its own tests in ``test_duplicate_name_rule.py``.

Runs from repo root: make compose-test (or COMPOSE_FILE=docker-compose.yml docker compose run …).

Weekly quality integration (``edge_quality`` orchestration) lives in
``tests/graph/test_deduplication_weekly_quality.py``.
"""

import logging
import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from unittest.mock import MagicMock
from unittest.mock import patch

import psycopg2.errors
import pytest
from fastapi.testclient import TestClient
from tests.duplicate_names import ANNA
from tests.duplicate_names import ANNA_REAL_PAIRS
from tests.duplicate_names import BEN

# ---------------------------------------------------------------------------
# Shared test data
# ---------------------------------------------------------------------------

ID_A = str(uuid.uuid4())
ID_B = str(uuid.uuid4())
ID_C = str(uuid.uuid4())
USER_ID = "default"

# Ensure canonical ordering (A < B < C)
ID_A, ID_B, ID_C = sorted([ID_A, ID_B, ID_C])

_ENTITY_A = {
    "entity_id": ID_A,
    "name": "Alice Smith",
    "entity_type": "PERSON",
    "aliases": ["A. Smith"],
    "mention_count": 3,
}
_ENTITY_B = {
    "entity_id": ID_B,
    "name": "Alice Sm",
    "entity_type": "PERSON",
    "aliases": [],
    "mention_count": 2,
}
_ENTITY_C = {
    "entity_id": ID_C,
    "name": "Acme Corp",
    "entity_type": "ORG",
    "aliases": [],
    "mention_count": 4,
}


# ---------------------------------------------------------------------------
# Helper: build a minimal mock metadata store
# ---------------------------------------------------------------------------


def _make_ms(
    entities=None,
    distinct_pairs=None,
    run_id=None,
    in_progress_run=None,
):
    ms = MagicMock()
    if entities is None:
        entities = [_ENTITY_A, _ENTITY_B, _ENTITY_C]
    if distinct_pairs is None:
        distinct_pairs = []
    if run_id is None:
        run_id = str(uuid.uuid4())

    def _fetch_one(sql, params=None):
        if "INSERT INTO deduplication_runs" in sql:
            return {"run_id": run_id}
        if "finished_at IS NULL" in sql:
            return in_progress_run
        return None

    def _fetch_all(sql, params=None):
        sql_lower = sql.lower()
        if "from entities" in sql_lower:
            return entities
        if "known_distinct_entity_pairs" in sql_lower:
            return [{"entity_id_a": a, "entity_id_b": b} for (a, b) in distinct_pairs]
        return []

    ms.fetch_one.side_effect = _fetch_one
    ms.fetch_all.side_effect = _fetch_all
    ms.execute.return_value = None
    return ms


# ---------------------------------------------------------------------------
# 1. The search itself. Nothing of the matching is patched.
# ---------------------------------------------------------------------------


class MemoryStore:
    """The tables the search reads and writes, failing the way PostgresStore does.

    A conflicting question returns no row (``ON CONFLICT DO NOTHING``); a question
    about an entry that is gone raises ForeignKeyViolation.
    """

    def __init__(self, entities, distinct=()):
        self.entities = {e["entity_id"]: e for e in entities}
        self.distinct = list(distinct)  # (user_id, id_a, id_b)
        self.questions: list[dict] = []
        self.runs: dict[str, dict] = {}

    def fetch_all(self, sql, params=None):
        if "FROM entities" in sql:
            assert "is_staged = FALSE" in sql and "scope = 'personal'" in sql
            return [
                e
                for e in self.entities.values()
                if e["user_id"] == params[0] and not e["is_staged"]
            ]
        if "known_distinct_entity_pairs" in sql:
            return [
                {"entity_id_a": a, "entity_id_b": b}
                for user, a, b in self.distinct
                if user == params[0]
            ]
        if "DISTINCT ON (user_id)" in sql:
            latest = {r["user_id"]: r for r in self.runs.values() if r["finished_at"]}
            return list(latest.values())
        raise AssertionError(sql)

    def fetch_one(self, sql, params=None):
        if "INSERT INTO deduplication_runs" in sql:
            run_id = f"run-{len(self.runs)}"
            self.runs[run_id] = {"user_id": params[0], "finished_at": None}
            return {"run_id": run_id}
        if "INSERT INTO review_queue" in sql:
            assert "DO NOTHING RETURNING id" in sql
            a, b, reason, user_id = params[:4]
            if a not in self.entities or b not in self.entities:
                raise psycopg2.errors.ForeignKeyViolation("entry is gone")
            if (user_id, *sorted((a, b))) in self.distinct:
                return None
            if any({q["a"], q["b"]} == {a, b} for q in self.questions):
                return None
            self.questions.append({"a": a, "b": b, "reason": reason, "user_id": user_id})
            return {"id": len(self.questions)}
        if "finished_at IS NULL" in sql:
            return None
        if "kg_settings" in sql:
            return None
        raise AssertionError(sql)

    def execute(self, sql, params=None):
        if "DELETE FROM review_queue" in sql:
            user_id, pattern = params
            self.questions = [
                q
                for q in self.questions
                if q["user_id"] != user_id or not q["reason"].startswith(pattern.rstrip("%"))
            ]
        elif "SET  " in sql or "finished_at       = NOW()" in sql:
            row = self.runs.setdefault(params[-1], {"user_id": "?"})
            keys = ("candidate_count", "auto_merged", "queued_for_review", "known_distinct")
            row.update(zip(keys, params), error_message=params[4], finished_at=_T1)
        elif "UPDATE deduplication_runs" in sql:
            row = self.runs.setdefault(params[-1], {"user_id": "?"})
            row.update(
                candidate_count=None,
                auto_merged=None,
                queued_for_review=None,
                error_message=params[0],
                finished_at=_T1,
            )
        else:
            raise AssertionError(sql)

    def names_asked(self):
        return sorted(
            tuple(sorted((self.entities[q["a"]]["name"], self.entities[q["b"]]["name"])))
            for q in self.questions
        )


def _row(name, kind="PERSON", aliases=(), staged=False, user_id=USER_ID, mentions=1, eid=None):
    return {
        "entity_id": eid or str(uuid.uuid4()),
        "name": name,
        "entity_type": kind,
        "aliases": list(aliases),
        "mention_count": mentions,
        "is_staged": staged,
        "user_id": user_id,
    }


def _search(ms, user_id=USER_ID, **kwargs):
    with patch("services.deduplication.config") as cfg:
        cfg.get_metadata_store.return_value = ms
        from services.deduplication import run_deduplication_job

        return run_deduplication_job(user_id, **kwargs)


def test_household_gives_only_the_real_pairs():
    entities = [
        _row(name, kind, aliases, staged, user_id=user)
        for user, household in (("anna", ANNA), ("ben", BEN))
        for name, kind, aliases, staged in household
    ]
    assert len(entities) == 37
    ms = MemoryStore(entities)

    anna = _search(ms, "anna")
    ben = _search(ms, "ben")

    assert ms.names_asked() == ANNA_REAL_PAIRS
    assert {q["user_id"] for q in ms.questions} == {"anna"}
    assert {q["reason"] for q in ms.questions} == {
        "duplicate_search:same_name",
        "duplicate_search:sounds_alike",
    }
    assert (anna["candidate_count"], anna["queued_for_review"], anna["auto_merged"]) == (3, 3, 0)
    assert (ben["candidate_count"], ben["queued_for_review"]) == (0, 0)


def test_a_second_run_asks_nothing_again():
    ms = MemoryStore([_row("Sara Lind"), _row("Sarah Lind")])
    _search(ms)
    second = _search(ms)

    assert len(ms.questions) == 1
    assert (second["candidate_count"], second["queued_for_review"]) == (1, 0)
    assert "failed" not in second


@pytest.mark.parametrize("more_first", [True, False])
def test_question_keeps_the_entry_with_more_mentions(more_first):
    often = _row("Sarah Lind", mentions=7, eid=ID_A if more_first else ID_B)
    once = _row("Sara Lind", mentions=1, eid=ID_B if more_first else ID_A)
    ms = MemoryStore([often, once])

    _search(ms)

    assert (ms.questions[0]["a"], ms.questions[0]["b"]) == (often["entity_id"], once["entity_id"])


def test_known_distinct_is_not_asked():
    ms = MemoryStore(
        [_row("Sara Lind", eid=ID_B), _row("Sarah Lind", eid=ID_A)],
        distinct=[(USER_ID, ID_A, ID_B)],
    )

    result = _search(ms)

    assert ms.questions == []
    assert result["candidate_count"] == 0
    assert ms.runs[result["run_id"]]["known_distinct"] == 1


def test_search_never_merges():
    ms = MemoryStore([_row("Sara Lind", mentions=50), _row("Sara Lind", mentions=50)])

    with patch("services.entity_merge.merge_entities", side_effect=AssertionError("merged")) as m:
        result = _search(ms)

    m.assert_not_called()
    assert "failed" not in result
    assert result["auto_merged"] == 0 and len(ms.questions) == 1


def test_entry_gone_before_the_question_is_skipped():
    gone, kept, other = _row("Sara Lind"), _row("Sarah Lind"), _row("Hale Plumbing", "ORG")
    ms = MemoryStore([gone, kept, other, _row("Hale Plumbing Ltd", "ORG")])
    read = ms.fetch_all

    def _read_then_delete(sql, params=None):
        rows = read(sql, params)
        if "FROM entities" in sql:
            del ms.entities[gone["entity_id"]]
        return rows

    ms.fetch_all = _read_then_delete

    result = _search(ms)

    assert "failed" not in result
    assert (result["candidate_count"], result["queued_for_review"]) == (2, 1)
    assert ms.names_asked() == [("Hale Plumbing", "Hale Plumbing Ltd")]


def test_a_question_that_cannot_be_inserted_fails_the_run():
    ms = MemoryStore([_row("Sara Lind"), _row("Sarah Lind")])
    insert = ms.fetch_one

    def _refuse(sql, params=None):
        if "INSERT INTO review_queue" in sql:
            raise psycopg2.errors.InsufficientPrivilege("permission denied")
        return insert(sql, params)

    ms.fetch_one = _refuse

    result = _search(ms)

    assert result["failed"] is True
    assert result["queued_for_review"] == 0
    assert ms.runs[result["run_id"]]["error_message"] == "permission denied"


@pytest.mark.parametrize("error", [RuntimeError("broken rule"), RuntimeError()])
def test_a_crash_in_the_search_is_visible(error, caplog):
    from routes.admin import kg_job_status
    from services.deduplication import latest_dedup_summary

    ms = MemoryStore([_row("Sara Lind"), _row("Sarah Lind")])
    with patch("services.deduplication.find_duplicates", side_effect=error):
        result = _search(ms)

    assert result["failed"] is True
    assert ms.runs[result["run_id"]]["error_message"] is not None
    assert [r for r in caplog.records if r.levelno == logging.ERROR and r.exc_info]
    assert latest_dedup_summary(ms)["last_failed"] is True
    with patch("config.get_metadata_store", return_value=ms):
        assert kg_job_status()["deduplication"]["last_failed"] is True


# ---------------------------------------------------------------------------
# 4. Winner selection
# ---------------------------------------------------------------------------


class TestWinnerSelection:
    def test_higher_mention_count_wins(self):
        from services.deduplication import _select_winner

        e_high = {**_ENTITY_A, "entity_id": ID_A, "mention_count": 5}
        e_low = {**_ENTITY_B, "entity_id": ID_B, "mention_count": 1}
        winner, loser = _select_winner(e_high, e_low)
        assert winner == ID_A
        assert loser == ID_B

    def test_higher_mention_count_wins_reversed_input(self):
        from services.deduplication import _select_winner

        e_high = {**_ENTITY_A, "entity_id": ID_A, "mention_count": 5}
        e_low = {**_ENTITY_B, "entity_id": ID_B, "mention_count": 1}
        winner, loser = _select_winner(e_low, e_high)
        assert winner == ID_A
        assert loser == ID_B

    def test_tie_lower_uuid_wins(self):
        from services.deduplication import _select_winner

        # ID_A < ID_B (both already sorted)
        e_a = {**_ENTITY_A, "entity_id": ID_A, "mention_count": 3}
        e_b = {**_ENTITY_B, "entity_id": ID_B, "mention_count": 3}
        winner, loser = _select_winner(e_a, e_b)
        assert winner == ID_A
        assert loser == ID_B


# ---------------------------------------------------------------------------
# 5. Run lifecycle
# ---------------------------------------------------------------------------


class TestRunLifecycle:
    def test_run_row_inserted_at_start(self):
        run_id = str(uuid.uuid4())
        ms = _make_ms(run_id=run_id)

        with (
            patch("services.deduplication.config") as mock_cfg,
        ):
            mock_cfg.get_metadata_store.return_value = ms

            from services.deduplication import run_deduplication_job

            result = run_deduplication_job(user_id=USER_ID)

        # fetch_one called to insert run row
        insert_calls = [
            c for c in ms.fetch_one.call_args_list if "INSERT INTO deduplication_runs" in str(c)
        ]
        assert len(insert_calls) >= 1
        assert result["run_id"] == run_id

    def test_run_row_updated_on_completion(self):
        run_id = str(uuid.uuid4())
        ms = _make_ms(run_id=run_id)

        with (
            patch("services.deduplication.config") as mock_cfg,
        ):
            mock_cfg.get_metadata_store.return_value = ms

            from services.deduplication import run_deduplication_job

            run_deduplication_job(user_id=USER_ID)

        update_calls = [
            c for c in ms.execute.call_args_list if "UPDATE deduplication_runs" in str(c)
        ]
        assert len(update_calls) >= 1

    def test_exception_sets_error_message_and_finished_at(self):
        run_id = str(uuid.uuid4())
        ms = _make_ms(run_id=run_id)

        with (
            patch("services.deduplication.config") as mock_cfg,
            patch("services.deduplication.find_duplicates") as mock_find,
        ):
            mock_cfg.get_metadata_store.return_value = ms
            mock_find.side_effect = RuntimeError("simulated failure")

            from services.deduplication import run_deduplication_job

            result = run_deduplication_job(user_id=USER_ID)

        # Must not raise
        assert result["run_id"] == run_id
        # Error update must have been attempted
        error_updates = [
            c
            for c in ms.execute.call_args_list
            if "error_message" in str(c) and "finished_at" in str(c)
        ]
        assert len(error_updates) >= 1

    def test_no_exception_raised_on_run_failure(self):
        run_id = str(uuid.uuid4())
        ms = _make_ms(run_id=run_id)

        with (
            patch("services.deduplication.config") as mock_cfg,
            patch("services.deduplication.find_duplicates") as mock_find,
        ):
            mock_cfg.get_metadata_store.return_value = ms
            mock_find.side_effect = RuntimeError("simulated failure")

            from services.deduplication import run_deduplication_job

            # Should return a dict, not raise
            result = run_deduplication_job(user_id=USER_ID)
        assert isinstance(result, dict)


# ---------------------------------------------------------------------------
# 6. Interrupted run — next run starts fresh (no resume)
# ---------------------------------------------------------------------------


class TestInterruptedRun:
    def test_interrupted_run_does_not_block_new_job_in_service(self):
        """run_deduplication_job itself does not check for interrupted runs.
        The 409 guard lives in the POST /entities/deduplicate route.
        A new run always inserts a fresh row regardless of prior interrupted rows.
        """
        run_id_new = str(uuid.uuid4())
        # Simulate an existing finished_at IS NULL row in the DB
        # run_deduplication_job will still insert a new row (no resume logic).
        ms = _make_ms(run_id=run_id_new)

        with (
            patch("services.deduplication.config") as mock_cfg,
        ):
            mock_cfg.get_metadata_store.return_value = ms

            from services.deduplication import run_deduplication_job

            result = run_deduplication_job(user_id=USER_ID)

        assert result["run_id"] == run_id_new


# ---------------------------------------------------------------------------
# 7. POST /entities/deduplicate route
# ---------------------------------------------------------------------------


def _make_app_with_mocked_stores(ms_mock, vs_mock=None):
    """Return a TestClient with config stores mocked."""
    import sys

    # Minimal mock modules so main.py imports don't fail
    mocks = {}
    for mod in [
        "hooks",
        "events",
        "adapters.postgres_store",
        "adapters.qdrant_store",
        "adapters.ollama_embedder",
        "services.ingest",
        "signals",
        "librechat_config",
        "services.routines",
        "permissions",
    ]:
        if mod not in sys.modules:
            mocks[mod] = MagicMock()

    with patch.dict("sys.modules", mocks):
        from fastapi import FastAPI
        from routes.admin import router

        app = FastAPI()
        app.include_router(router)

        with (
            patch("config.get_metadata_store", return_value=ms_mock),
            patch("config.get_vector_store", return_value=vs_mock or MagicMock()),
        ):
            return TestClient(app)


class _Stop(BaseException):
    """A test-local BaseException (not KeyboardInterrupt, which pytest treats as an abort)."""


def _client():
    from fastapi import FastAPI
    from routes.admin import router

    app = FastAPI()
    app.include_router(router)
    return TestClient(app, raise_server_exceptions=False)


class TestDeduplicateRoute:
    def _post(self, ms, *, in_progress=False, members=("alice", "bob"), run_ids=("r1", "r2")):
        """POST /entities/deduplicate with the dedup helpers patched at their module."""
        job = MagicMock()
        with (
            patch("config.get_metadata_store", return_value=ms),
            patch("config.get_vector_store", return_value=MagicMock()),
            patch("services.deduplication.dedup_run_in_progress", return_value=in_progress),
            patch(
                "services.deduplication.entity_members",
                return_value=None if members is None else list(members),
            ),
            patch(
                "services.deduplication.start_dedup_runs",
                side_effect=run_ids if isinstance(run_ids, Exception) else None,
                return_value=None if isinstance(run_ids, Exception) else list(run_ids),
            ) as start,
            patch("services.deduplication.run_deduplication_job", job),
            patch("services.deduplication.find_duplicates") as search,
        ):
            search.side_effect = AssertionError("the route must not run the pipeline itself")
            resp = _client().post("/entities/deduplicate")
        return resp, job, start

    def test_returns_202_with_run_ids_for_every_member(self):
        resp, job, _ = self._post(MagicMock())

        assert resp.status_code == 202
        body = resp.json()
        assert body == {"status": "started", "run_id": "r1", "run_ids": ["r1", "r2"]}
        assert [c.kwargs for c in job.call_args_list] == [
            {"user_id": "alice", "run_id": "r1"},
            {"user_id": "bob", "run_id": "r2"},
        ]

    def test_returns_409_when_run_in_progress(self):
        resp, job, start = self._post(MagicMock(), in_progress=True)

        assert resp.status_code == 409
        assert "deduplication already running" in resp.json()["detail"]
        start.assert_not_called()
        job.assert_not_called()

    def test_returns_500_when_members_cannot_be_listed(self):
        resp, job, start = self._post(MagicMock(), members=None)

        assert resp.status_code == 500
        assert "could not list members" in resp.json()["detail"]
        start.assert_not_called()
        job.assert_not_called()

    def test_returns_500_when_run_rows_cannot_be_inserted(self):
        resp, job, _ = self._post(MagicMock(), run_ids=RuntimeError("boom"))

        assert resp.status_code == 500
        assert "inserting runs" in resp.json()["detail"]
        job.assert_not_called()

    def test_returns_500_when_the_guard_query_fails(self):
        ms = MagicMock()
        with (
            patch("config.get_metadata_store", return_value=ms),
            patch("services.deduplication.dedup_run_in_progress", side_effect=RuntimeError("db")),
        ):
            resp = _client().post("/entities/deduplicate")

        assert resp.status_code == 500
        assert resp.json()["detail"].startswith("DB error:")

    def test_one_member_failure_does_not_stop_the_rest(self):
        ms = MagicMock()
        job = MagicMock(side_effect=[RuntimeError("alice broke"), {}])
        with (
            patch("config.get_metadata_store", return_value=ms),
            patch("services.deduplication.dedup_run_in_progress", return_value=False),
            patch("services.deduplication.entity_members", return_value=["alice", "bob"]),
            patch("services.deduplication.start_dedup_runs", return_value=["r1", "r2"]),
            patch("services.deduplication.run_deduplication_job", job),
            patch("services.deduplication.close_unfinished_runs") as close,
        ):
            resp = _client().post("/entities/deduplicate")

        assert resp.status_code == 202
        assert [c.kwargs["user_id"] for c in job.call_args_list] == ["alice", "bob"]
        updates = [
            c
            for c in ms.execute.call_args_list
            if "UPDATE deduplication_runs SET finished_at = NOW(), error_message" in c.args[0]
        ]
        assert len(updates) == 1
        assert updates[0].args[1] == ("alice broke", "r1")
        close.assert_called_once()
        assert close.call_args.args[1] == ["r1", "r2"]

    def test_batch_rows_are_closed_when_the_task_stops(self):
        from fastapi import BackgroundTasks

        captured: list = []

        def _record(self, func, *args, **kwargs):
            captured.append((func, args, kwargs))

        with (
            patch("config.get_metadata_store", return_value=MagicMock()),
            patch("services.deduplication.dedup_run_in_progress", return_value=False),
            patch("services.deduplication.entity_members", return_value=["alice", "bob"]),
            patch("services.deduplication.start_dedup_runs", return_value=["r1", "r2"]),
            patch.object(BackgroundTasks, "add_task", _record),
            patch("services.deduplication.run_deduplication_job", side_effect=_Stop),
            patch("services.deduplication.close_unfinished_runs") as close,
        ):
            resp = _client().post("/entities/deduplicate")
            assert resp.status_code == 202
            ((func, args, kwargs),) = captured
            with pytest.raises(_Stop):
                func(*args, **kwargs)

        close.assert_called_once()
        assert close.call_args.args[1] == ["r1", "r2"]


# ---------------------------------------------------------------------------
# 8. run_id / failed contract (LUM-985)
# ---------------------------------------------------------------------------


class TestRunIdAndFailedFlag:
    def _run(self, ms, **kwargs):
        with patch("services.deduplication.config") as cfg:
            cfg.get_metadata_store.return_value = ms
            from services.deduplication import run_deduplication_job

            return run_deduplication_job("alice", **kwargs)

    def test_run_with_given_run_id_skips_insert(self):
        ms = _make_ms()
        result = self._run(ms, run_id="r1")

        assert not [c for c in ms.fetch_one.call_args_list if "INSERT INTO" in str(c)]
        assert result["run_id"] == "r1"
        assert "failed" not in result
        update = [c for c in ms.execute.call_args_list if "UPDATE deduplication_runs" in c.args[0]]
        assert update and update[0].args[1][-1] == "r1"

    def test_failed_run_sets_failed_flag(self):
        ms = _make_ms()
        ms.fetch_all.side_effect = RuntimeError("db down")
        result = self._run(ms, run_id="r1")

        assert result["failed"] is True
        assert result["run_id"] == "r1"
        update = [c for c in ms.execute.call_args_list if "error_message" in c.args[0]]
        assert update and update[0].args[1][-1] == "r1"

    def test_failed_insert_has_no_run_id(self):
        ms = _make_ms()
        ms.fetch_one.side_effect = RuntimeError("cannot insert")
        result = self._run(ms)

        assert result["failed"] is True
        assert result["run_id"] is None


# ---------------------------------------------------------------------------
# 9. Run-ledger helpers and member lists (LUM-985)
# ---------------------------------------------------------------------------

_T1 = datetime(2026, 12, 14, 4, 0, tzinfo=timezone.utc)


class TestRunLedgerHelpers:
    def test_dedup_run_in_progress_uses_stale_window(self):
        from services.deduplication import dedup_run_in_progress

        ms = MagicMock()
        ms.fetch_one.return_value = {"run_id": "r1"}
        assert dedup_run_in_progress(ms) is True
        sql, params = ms.fetch_one.call_args.args
        assert "finished_at IS NULL" in sql
        assert "started_at > NOW() - INTERVAL '1 hour' * %s" in sql
        assert "user_id" not in sql
        assert params == (6,)

        ms.fetch_one.return_value = None
        assert dedup_run_in_progress(ms) is False

    def test_latest_dedup_summary_sums_latest_per_member(self):
        from services.deduplication import latest_dedup_summary

        ms = MagicMock()
        ms.fetch_all.return_value = [
            {
                "user_id": "alice",
                "finished_at": _T1,
                "auto_merged": 1,
                "queued_for_review": 2,
                "candidate_count": 5,
            },
            {
                "user_id": "bob",
                "finished_at": _T1 + timedelta(hours=1),
                "auto_merged": 0,
                "queued_for_review": 3,
                "candidate_count": 4,
            },
            {  # a failed run: finished with NULL counts adds 0
                "user_id": "carol",
                "finished_at": _T1,
                "auto_merged": None,
                "queued_for_review": None,
                "candidate_count": None,
            },
        ]
        out = latest_dedup_summary(ms)

        assert out == {
            "last_run": (_T1 + timedelta(hours=1)).isoformat(),
            "last_auto_merged": 1,
            "last_queued_for_review": 5,
            "last_candidate_count": 9,
            "last_failed": False,
        }
        sql = ms.fetch_all.call_args.args[0]
        assert "DISTINCT ON (user_id)" in sql and "'default'" not in sql

        ms.fetch_all.return_value = []
        empty = latest_dedup_summary(ms)
        assert empty.pop("last_failed") is False
        assert set(empty.values()) == {None}

    def test_latest_dedup_summary_keeps_the_latest_batch_only(self):
        from services.deduplication import latest_dedup_summary

        def row(user, finished, merged):
            return {
                "user_id": user,
                "finished_at": finished,
                "auto_merged": merged,
                "queued_for_review": 0,
                "candidate_count": 0,
            }

        newest = _T1
        ms = MagicMock()
        ms.fetch_all.return_value = [
            row("bob", newest, 1),
            row("carol", newest - timedelta(days=8), 100),
            row("dave", newest - timedelta(hours=23), 10),
        ]
        assert latest_dedup_summary(ms)["last_auto_merged"] == 11

    def test_close_unfinished_runs(self):
        from services.deduplication import close_unfinished_runs

        ms = MagicMock()
        close_unfinished_runs(ms, ["r1", "r2"], "why")
        sql, params = ms.execute.call_args.args
        assert "finished_at IS NULL" in sql and "ANY(%s::uuid[])" in sql
        assert params == ("why", ["r1", "r2"])

        ms.reset_mock()
        close_unfinished_runs(ms, [], "why")
        ms.execute.assert_not_called()

    def test_close_unfinished_runs_swallows_and_logs_a_db_error(self, caplog):
        from services.deduplication import close_unfinished_runs

        ms = MagicMock()
        ms.execute.side_effect = RuntimeError("db")
        with caplog.at_level(logging.WARNING, logger="services.deduplication"):
            close_unfinished_runs(ms, ["r1"], "why")
        assert [r for r in caplog.records if r.levelno == logging.WARNING]

    def test_live_members_contract(self):
        from services import deduplication as d

        ms = MagicMock()
        ms.fetch_all.return_value = [{"user_id": "alice"}, {"user_id": "bob"}]
        assert d._live_members(ms, "SQL") == ["alice", "bob"]

        ms.fetch_all.return_value = []
        assert d._live_members(ms, "SQL") == ["default"]

        ms.fetch_all.side_effect = RuntimeError("db")
        assert d._live_members(ms, "SQL") is None

        ms.fetch_all.side_effect = None
        ms.fetch_all.return_value = [{"user_id": "x"}]
        d.entity_members(ms)
        assert ms.fetch_all.call_args.args[0] == d._ENTITY_MEMBERS_SQL
        d.relation_members(ms)
        assert ms.fetch_all.call_args.args[0] == d._RELATION_MEMBERS_SQL

    def test_start_dedup_runs_one_atomic_insert(self):
        from services.deduplication import start_dedup_runs

        ida, idb = uuid.uuid4(), uuid.uuid4()
        ms = MagicMock()
        ms.fetch_all.return_value = [
            {"run_id": idb, "user_id": "bob"},
            {"run_id": ida, "user_id": "alice"},
        ]
        assert start_dedup_runs(ms, ["alice", "bob"]) == [str(ida), str(idb)]
        assert ms.fetch_all.call_count == 1
        sql, params = ms.fetch_all.call_args.args
        assert "unnest(%s::text[])" in sql
        assert params == (["alice", "bob"],)

    def test_start_dedup_runs_raises_when_a_member_row_is_missing(self):
        from services.deduplication import start_dedup_runs

        ms = MagicMock()
        ms.fetch_all.return_value = [{"run_id": uuid.uuid4(), "user_id": "alice"}]
        with pytest.raises(RuntimeError):
            start_dedup_runs(ms, ["alice", "bob"])
