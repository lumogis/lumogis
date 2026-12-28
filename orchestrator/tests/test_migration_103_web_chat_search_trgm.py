# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 103: one owner-keyed trigram index for chat search (LUM-1049).

M1 reads the SQL and always runs. M2 builds a database with the chat tables and the trigram
extension, applies 103 twice and checks the index serves the predicate ``chat_search`` builds
with **both** conditions in its ``Index Cond``. It skips when no Postgres is reachable.
"""

# ruff: noqa: E501  (SQL literals)

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parent.parent.parent
_MIG = _REPO / "postgres" / "migrations" / "103-web-chat-search-trgm.sql"
_PRE = [
    _REPO / "postgres" / "migrations" / "027-web-conversations.sql",
    _REPO / "postgres" / "migrations" / "086-web-chat-saved.sql",
    _REPO / "postgres" / "migrations" / "094-web-messages-tree.sql",
]

_STUBS = """
CREATE FUNCTION update_updated_at_column() RETURNS TRIGGER AS $$
BEGIN NEW.updated_at = NOW(); RETURN NEW; END; $$ LANGUAGE plpgsql;
CREATE TABLE action_proposals (id BIGSERIAL PRIMARY KEY);
CREATE TABLE user_batch_jobs (
    id BIGSERIAL PRIMARY KEY, user_id TEXT NOT NULL DEFAULT 'default', kind TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb, status TEXT NOT NULL DEFAULT 'pending',
    finished_at TIMESTAMPTZ
);
CREATE EXTENSION IF NOT EXISTS pg_trgm;
"""


def _strip_comments(sql: str) -> str:
    return " ".join(re.sub(r"--[^\n]*", "", sql).split())


def test_M1_the_migration_is_fail_closed_and_adds_one_owner_led_index():
    raw = _MIG.read_text()
    sql = _strip_comments(raw)
    assert "DO $$ BEGIN CREATE EXTENSION IF NOT EXISTS btree_gin;" in sql
    assert "WHEN insufficient_privilege THEN RAISE EXCEPTION" in sql
    assert "HINT" in sql
    assert "RAISE WARNING" not in raw  # fail-open would record 103 without the index
    assert sql.count("CREATE INDEX") == 1
    assert (
        "CREATE INDEX IF NOT EXISTS idx_web_messages_user_content_trgm "
        "ON web_messages USING GIN (user_id, content gin_trgm_ops)"
    ) in sql
    assert "CREATE EXTENSION IF NOT EXISTS pg_trgm" not in sql  # 074 owns it
    assert not re.search(r"\b(BEGIN|COMMIT)\s*;", sql)
    assert "Rollback" in raw


psycopg2 = pytest.importorskip("psycopg2")


def _kwargs(dbname=None):
    return {
        "host": os.environ.get("POSTGRES_HOST", "postgres"),
        "port": int(os.environ.get("POSTGRES_PORT", "5432")),
        "user": os.environ.get("POSTGRES_USER", "lumogis"),
        "password": os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
        "dbname": dbname or os.environ.get("POSTGRES_DB", "lumogis"),
        "connect_timeout": 3,
    }


@pytest.fixture(scope="module")
def db():
    try:
        admin = psycopg2.connect(**_kwargs())
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Postgres not reachable for the migration 103 test: {exc}")
    admin.autocommit = True
    name = f"t103_{uuid.uuid4().hex[:12]}"
    try:
        with admin.cursor() as cur:
            cur.execute(f'CREATE DATABASE "{name}"')
    except Exception as exc:  # noqa: BLE001
        admin.close()
        pytest.skip(f"cannot create a test database: {exc}")
    conn = psycopg2.connect(**_kwargs(name))
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(_STUBS)
            for path in _PRE:
                cur.execute(path.read_text())
            cur.execute(_MIG.read_text())
            cur.execute(_MIG.read_text())  # idempotent: a second run is a no-op
        yield conn
    finally:
        conn.close()
        with admin.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()


def test_M2_the_index_exists_and_serves_the_search_predicate_with_both_conditions(db):
    with db.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM pg_indexes WHERE indexname = 'idx_web_messages_user_content_trgm'"
        )
        assert cur.fetchone() is not None
        cur.execute("SET enable_seqscan = off")
        cur.execute(
            "EXPLAIN SELECT 1 FROM web_messages WHERE user_id = %s "
            "AND content ILIKE %s ESCAPE '\\'",
            ("x", "%roofer%"),
        )
        plan = "\n".join(r[0] for r in cur.fetchall())
        cur.execute("RESET enable_seqscan")
    assert "idx_web_messages_user_content_trgm" in plan, plan
    index_cond = re.search(r"Index Cond: (.*)", plan)
    assert index_cond, plan
    assert "user_id" in index_cond.group(1) and "content" in index_cond.group(1), plan
