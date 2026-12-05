# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The claim SQL's held-kind predicate against a real Postgres (LUM-1009).

A fake store cannot prove the SQL: ``AND NOT (kind = ANY(%s::text[]))`` has to bind a
Python list as a text array, exclude held kinds, touch nothing, and never starve the
kinds that are not held. Each test runs in its own schema with migrations 017 + 035.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from tests.integration._pgguard import require_postgres

from services import batch_queue

pytestmark = pytest.mark.integration

psycopg2 = pytest.importorskip("psycopg2")

_MIGRATIONS = Path(__file__).resolve().parents[3] / "postgres" / "migrations"


def _conn_kwargs() -> dict:
    return {
        "host": os.environ.get("POSTGRES_HOST", "postgres"),
        "port": int(os.environ.get("POSTGRES_PORT", "5432")),
        "user": os.environ.get("POSTGRES_USER", "lumogis"),
        "password": os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
        "dbname": os.environ.get("POSTGRES_DB", "lumogis"),
        "connect_timeout": 3,
    }


@pytest.fixture
def cur():
    try:
        conn = psycopg2.connect(**_conn_kwargs())
    except Exception as exc:  # noqa: BLE001
        require_postgres(exc)
    conn.autocommit = True
    name = f"test_held_{uuid.uuid4().hex[:12]}"
    try:
        c = conn.cursor()
        c.execute(f'CREATE SCHEMA "{name}"')
        c.execute(f'SET search_path TO "{name}"')
        for f in ("017-per-user-batch-jobs.sql", "035-ingest-job-progress.sql"):
            c.execute((_MIGRATIONS / f).read_text(encoding="utf-8"))
        yield c
    finally:
        c = conn.cursor()
        c.execute(f'DROP SCHEMA IF EXISTS "{name}" CASCADE')
        conn.close()


def _enqueue(cur, kind: str, user: str = "u1") -> int:
    cur.execute(
        "INSERT INTO user_batch_jobs (user_id, kind, payload, run_after) "
        "VALUES (%s, %s, '{}'::jsonb, NOW() - INTERVAL '1 second') RETURNING id",
        (user, kind),
    )
    return cur.fetchone()[0]


def _claim(cur, held: list[str], worker: str = "w") -> int | None:
    cur.execute(batch_queue._CLAIM_SQL, (held, 2, worker))
    row = cur.fetchone()
    return row[0] if row else None


def _row(cur, job_id: int):
    cur.execute(
        "SELECT status, attempt, error, run_after FROM user_batch_jobs WHERE id = %s", (job_id,)
    )
    return cur.fetchone()


def test_held_kind_is_skipped_and_untouched(cur):
    held_id = _enqueue(cur, "ingest_upload")
    other_id = _enqueue(cur, "share_document")
    before = _row(cur, held_id)
    assert _claim(cur, ["ingest_upload"]) == other_id
    assert _row(cur, held_id) == before  # pending, attempt 0, no error, run_after unchanged
    assert before[0] == "pending" and before[1] == 0 and before[2] is None
    assert _claim(cur, ["ingest_upload"], "w2") is None  # nothing else eligible
    assert _row(cur, held_id) == before


def test_nothing_held_claims_in_id_order(cur):
    first = _enqueue(cur, "ingest_upload")
    _enqueue(cur, "share_document")
    assert _claim(cur, []) == first


def test_many_held_jobs_do_not_starve_a_free_kind(cur):
    held_ids = [_enqueue(cur, "ingest_upload", user=f"u{i}") for i in range(20)]
    free = _enqueue(cur, "share_document", user="u99")
    assert _claim(cur, ["ingest_upload", "entities_extract"]) == free
    cur.execute("SELECT COUNT(*) FROM user_batch_jobs WHERE status = 'pending'")
    assert cur.fetchone()[0] == len(held_ids)
