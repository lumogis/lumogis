# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The duplicate search and migration 126 against a real Postgres.

A mock cannot prove the one-row-per-pair index, ``ON CONFLICT``, the foreign key that
fires when an entry goes away mid-run, or what the migration deletes. Each database here
is this module's own (``init.sql`` plus migrations through ``db_migrations.py``).

Unreachable Postgres fails under the CI flag (ADR 257) and skips on a plain host.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest
from tests.integration._pgguard import require_postgres

psycopg2 = pytest.importorskip("psycopg2")

_ORCHESTRATOR = Path(__file__).resolve().parents[2]
_POSTGRES = _ORCHESTRATOR.parent / "postgres"
_MIGRATION = _POSTGRES / "migrations" / "126-duplicate-questions-once.sql"


def _dsn(dbname: str | None = None) -> dict:
    return {
        "host": os.environ.get("POSTGRES_HOST", "postgres"),
        "port": int(os.environ.get("POSTGRES_PORT", "5432")),
        "user": os.environ.get("POSTGRES_USER", "lumogis"),
        "password": os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
        "dbname": dbname or os.environ.get("POSTGRES_DB", "lumogis"),
    }


@contextmanager
def _scratch_database():
    try:
        admin = psycopg2.connect(**_dsn(), connect_timeout=3)
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Postgres")
        raise  # unreachable: require_postgres skips or fails
    admin.autocommit = True
    name = f"t126_{uuid.uuid4().hex[:12]}"
    try:
        with admin.cursor() as cur:
            cur.execute(f'CREATE DATABASE "{name}"')
        yield name
    finally:
        with admin.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()


def _migrate(dbname: str, migrations_dir: Path) -> None:
    env = {
        **os.environ,
        "POSTGRES_DB": dbname,
        "LUMOGIS_MIGRATIONS_DIR": str(migrations_dir),
        "LUMOGIS_BASELINE_SQL": str(_POSTGRES / "init.sql"),
    }
    done = subprocess.run(
        [sys.executable, str(_ORCHESTRATOR / "db_migrations.py")],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, done.stdout + done.stderr


def _store(dbname: str):
    from adapters.postgres_store import PostgresStore

    return PostgresStore(**_dsn(dbname))


def _entity(ms, name: str, owner: str, mentions: int = 1) -> str:
    row = ms.fetch_one(
        "INSERT INTO entities (name, entity_type, user_id, scope, mention_count) "
        "VALUES (%s, 'PERSON', %s, 'personal', %s) RETURNING entity_id",
        (name, owner, mentions),
    )
    return str(row["entity_id"])


def _questions(ms, owner: str) -> list[dict]:
    return ms.fetch_all(
        "SELECT id, candidate_a_id, candidate_b_id, reason FROM review_queue "
        "WHERE user_id = %s ORDER BY id",
        (owner,),
    )


def _search(ms, owner: str) -> dict:
    with patch("config.get_metadata_store", return_value=ms):
        from services.deduplication import run_deduplication_job

        return run_deduplication_job(owner)


# ── the search ───────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def ms():
    with _scratch_database() as name:
        _migrate(name, _POSTGRES / "migrations")
        store = _store(name)
        try:
            yield store
        finally:
            store.close()


@pytest.fixture
def pair(ms):
    owner = f"anna-{uuid.uuid4().hex[:8]}"
    stays = _entity(ms, "Sarah Lind", owner, mentions=5)
    goes = _entity(ms, "Sara Lind", owner)
    return owner, stays, goes


def test_two_runs_give_the_same_rows(ms, pair):
    owner, stays, goes = pair

    first = _search(ms, owner)
    rows = _questions(ms, owner)
    second = _search(ms, owner)

    assert (first["queued_for_review"], second["queued_for_review"]) == (1, 0)
    assert _questions(ms, owner) == rows
    assert [(str(r["candidate_a_id"]), str(r["candidate_b_id"])) for r in rows] == [(stays, goes)]
    assert rows[0]["reason"] == "duplicate_search:sounds_alike"


def test_different_is_not_asked_again(ms, pair):
    owner, stays, goes = pair
    ms.execute(
        "INSERT INTO known_distinct_entity_pairs (user_id, entity_id_a, entity_id_b) "
        "VALUES (%s, %s, %s)",
        (owner, *sorted((stays, goes))),
    )

    result = _search(ms, owner)

    assert _questions(ms, owner) == [] and "failed" not in result


def test_an_entry_deleted_during_the_run_is_skipped(ms, pair):
    from services import deduplication

    owner, stays, _goes = pair
    _entity(ms, "Tom Hale", owner)
    _entity(ms, "Tom Hale", owner)
    real = deduplication.find_duplicates

    def _find_then_delete(entities):
        found = real(entities)
        ms.execute("DELETE FROM entities WHERE entity_id = %s", (stays,))
        return found

    with patch.object(deduplication, "find_duplicates", _find_then_delete):
        result = _search(ms, owner)

    assert "failed" not in result
    assert (result["candidate_count"], result["queued_for_review"]) == (2, 1)
    assert len(_questions(ms, owner)) == 1
    run = ms.fetch_one(
        "SELECT finished_at, error_message FROM deduplication_runs WHERE run_id = %s",
        (result["run_id"],),
    )
    assert run["finished_at"] is not None and run["error_message"] is None


def test_two_runs_at_once_add_one_row(ms, pair):
    from services import deduplication

    owner = pair[0]
    both_have_read = threading.Barrier(2, timeout=30)
    real = deduplication.find_duplicates

    def _find_and_wait(entities):
        found = real(entities)
        both_have_read.wait()
        return found

    results: list[dict] = []
    with (
        patch.object(deduplication, "find_duplicates", _find_and_wait),
        patch("config.get_metadata_store", return_value=ms),
    ):
        threads = [
            threading.Thread(
                target=lambda: results.append(deduplication.run_deduplication_job(owner))
            )
            for _ in range(2)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)

    assert not [r for r in results if r.get("failed")]
    assert sorted(r["queued_for_review"] for r in results) == [0, 1]
    assert len(_questions(ms, owner)) == 1


def test_different_answered_during_the_run_is_not_asked(ms, pair):
    from services import deduplication

    owner, stays, goes = pair
    real = deduplication.find_duplicates

    def _find_then_answer(entities):
        found = real(entities)
        ms.execute(
            "INSERT INTO known_distinct_entity_pairs (user_id, entity_id_a, entity_id_b) "
            "VALUES (%s, %s, %s)",
            (owner, *sorted((stays, goes))),
        )
        return found

    with patch.object(deduplication, "find_duplicates", _find_then_answer):
        result = _search(ms, owner)

    assert "failed" not in result and result["queued_for_review"] == 0
    assert _questions(ms, owner) == []


def test_old_splink_questions_of_this_member_are_removed(ms, pair):
    owner, stays, goes = pair
    other = f"ben-{uuid.uuid4().hex[:8]}"
    bens = [_entity(ms, "Tom Hale", other), _entity(ms, "Paula Berg", other)]
    _ask(ms, stays, goes, "Splink dedup prob=0.720", owner)
    _ask(ms, *bens, "Splink dedup prob=0.610", other)

    result = _search(ms, owner)

    assert [r["reason"] for r in _questions(ms, owner)] == ["duplicate_search:sounds_alike"]
    assert result["queued_for_review"] == 1
    assert len(_questions(ms, other)) == 1


def test_a_clashing_id_fails_the_run_instead_of_losing_the_question(ms, pair):
    owner = pair[0]
    other = f"ben-{uuid.uuid4().hex[:8]}"
    bens = [_entity(ms, "Tom Hale", other), _entity(ms, "Paula Berg", other)]
    _ask(ms, *bens, "waiting", other)
    taken = _questions(ms, other)[0]["id"]
    ms.fetch_one("SELECT setval('review_queue_id_seq', %s, false)", (taken,))

    try:
        result = _search(ms, owner)
    finally:
        ms.fetch_one("SELECT setval('review_queue_id_seq', (SELECT MAX(id) FROM review_queue))")

    assert result["failed"] is True


# ── restore ──────────────────────────────────────────────────────────────────


def test_restore_moves_the_id_sequences_past_the_restored_rows(ms, pair, tmp_path):
    from routes import admin

    owner, stays, goes = pair
    other = f"ben-{uuid.uuid4().hex[:8]}"
    bens = [_entity(ms, "Tom Hale", other), _entity(ms, "Paula Berg", other)]
    top = ms.fetch_one("SELECT nextval('review_queue_id_seq') AS n")["n"]
    old = {
        "id": top + 1,
        "candidate_a_id": bens[0],
        "candidate_b_id": bens[1],
        "reason": "restored",
        "user_id": other,
    }
    action = {"id": 5000, "user_id": other, "action_type": "a", "connector": "c", "mode": "ASK"}
    ahead = ms.fetch_one("SELECT setval('file_index_id_seq', 900) AS n")["n"]
    file_row = {"id": 3, "file_path": f"/d/{other}.md", "file_hash": "h", "file_type": "md"}
    with zipfile.ZipFile(tmp_path / "b.zip", "w") as zf:
        zf.writestr("postgres/review_queue.json", json.dumps([old]))
        zf.writestr("postgres/action_log.json", json.dumps([action]))
        zf.writestr("postgres/file_index.json", json.dumps([{**file_row, "user_id": other}]))

    with (
        patch.object(admin, "_BACKUP_DIR", tmp_path),
        patch("config.get_metadata_store", return_value=ms),
        patch("config.get_vector_store"),
        patch("config.get_embedder"),
    ):
        done = admin.restore(admin.RestoreRequest(zip_path=str(tmp_path / "b.zip")))

    assert done["restored"] == {"review_queue": 1, "action_log": 1, "file_index": 1}
    assert ms.fetch_one("SELECT nextval('action_log_id_seq') AS n")["n"] > 5000
    assert ms.fetch_one("SELECT nextval('file_index_id_seq') AS n")["n"] > ahead
    result = _search(ms, owner)
    assert "failed" not in result and result["queued_for_review"] == 1
    assert len(_questions(ms, owner)) == 1


# ── migration 126 ────────────────────────────────────────────────────────────


def _ask(ms, a: str | None, b: str | None, reason: str, owner: str = "anna") -> None:
    ms.execute(
        "INSERT INTO review_queue (candidate_a_id, candidate_b_id, reason, user_id) "
        "VALUES (%s, %s, %s, %s)",
        (a, b, reason, owner),
    )


def _migrations_before_126(tmp_path) -> Path:
    older = tmp_path / "older"
    older.mkdir()
    for path in (_POSTGRES / "migrations").glob("*.sql"):
        if int(path.name.split("-")[0]) < 126:
            shutil.copy(path, older / path.name)
    return older


def test_migration_126_keeps_new_questions_out_until_the_index_is_there(tmp_path):
    cleanup = _MIGRATION.read_text(encoding="utf-8").split("CREATE UNIQUE INDEX")[0]

    with _scratch_database() as name:
        _migrate(name, _migrations_before_126(tmp_path))
        migrating = psycopg2.connect(**_dsn(name))
        older_service = psycopg2.connect(**_dsn(name))
        try:
            with migrating.cursor() as cur:
                cur.execute(cleanup)
            with older_service.cursor() as cur:
                cur.execute("SET lock_timeout = '1s'")
                with pytest.raises(psycopg2.errors.LockNotAvailable):
                    cur.execute("INSERT INTO review_queue (reason, user_id) VALUES ('x', 'anna')")
        finally:
            migrating.close()
            older_service.close()


def test_migration_126_clears_the_wrong_and_doubled_questions(tmp_path):
    older = _migrations_before_126(tmp_path)

    with _scratch_database() as name:
        _migrate(name, older)
        ms = _store(name)
        try:
            e = [_entity(ms, f"Entry {i}", "anna") for i in range(6)]
            for _ in range(2):
                _ask(ms, e[0], e[1], "Splink dedup prob=0.720")
            _ask(ms, e[2], e[3], "2 tag overlap")
            _ask(ms, e[3], e[2], "3 tag overlap")
            _ask(ms, e[4], None, "half empty")
            _ask(ms, e[4], e[4], "itself")
            _ask(ms, e[5], e[4], "1 tag overlap")  # answered "Different" below
            _ask(ms, e[1], e[5], "kept")
            ms.execute(
                "INSERT INTO known_distinct_entity_pairs (user_id, entity_id_a, entity_id_b) "
                "VALUES ('anna', %s, %s)",
                tuple(sorted((e[4], e[5]))),
            )
            ms.execute(
                "INSERT INTO review_decisions (user_id, item_type, item_id, action) "
                "VALUES ('anna', 'ambiguous_entity', '1', 'distinct')"
            )
            run = ms.fetch_one(
                "INSERT INTO deduplication_runs (user_id) VALUES ('anna') RETURNING run_id"
            )
            ms.execute(
                "INSERT INTO dedup_candidates "
                "(run_id, user_id, entity_id_a, entity_id_b, match_probability) "
                "VALUES (%s, 'anna', %s, %s, 0.7)",
                (run["run_id"], *sorted((e[0], e[1]))),
            )

            _migrate(name, _POSTGRES / "migrations")
            after = _questions(ms, "anna")

            assert [r["reason"] for r in after] == ["2 tag overlap", "kept"]
            assert ms.fetch_all("SELECT 1 FROM dedup_candidates") == []
            assert len(ms.fetch_all("SELECT 1 FROM known_distinct_entity_pairs")) == 1
            assert len(ms.fetch_all("SELECT 1 FROM review_decisions")) == 1
            with pytest.raises(psycopg2.errors.UniqueViolation):
                _ask(ms, e[3], e[2], "again")

            ms.execute(_MIGRATION.read_text(encoding="utf-8"))  # a second run is a no-op
            assert _questions(ms, "anna") == after
        finally:
            ms.close()
