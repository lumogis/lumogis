# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 089: ``web_messages.cut_off`` (LUM-1015).

Static half reads the SQL (always runs). Live half builds a pre-089 database
(migrations 027 + 047 with an old answer), applies 089 twice and proves existing rows
read ``false`` and that a ``complete`` row can hold ``cut_off = true``. Skips, like the
086 test, when no Postgres is reachable.
"""

# ruff: noqa: E501  (SQL literals)

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parent.parent.parent
_MIG = _REPO / "postgres" / "migrations" / "089-web-messages-cut-off.sql"
_M027 = _REPO / "postgres" / "migrations" / "027-web-conversations.sql"
_M047 = _REPO / "postgres" / "migrations" / "047-web-messages-refs.sql"
_M086 = _REPO / "postgres" / "migrations" / "086-web-chat-saved.sql"

_CHAT = str(uuid.uuid4())

_STUBS = """
CREATE FUNCTION update_updated_at_column() RETURNS TRIGGER AS $$
BEGIN NEW.updated_at = NOW(); RETURN NEW; END; $$ LANGUAGE plpgsql;
CREATE TABLE action_proposals (id BIGSERIAL PRIMARY KEY);
CREATE TABLE user_batch_jobs (
    id BIGSERIAL PRIMARY KEY, user_id TEXT NOT NULL DEFAULT 'default', kind TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb, status TEXT NOT NULL DEFAULT 'pending',
    finished_at TIMESTAMPTZ
);
"""


def _strip_comments(sql: str) -> str:
    return " ".join(re.sub(r"--[^\n]*", "", sql).split())


def test_the_migration_is_additive_and_idempotent():
    sql = _strip_comments(_MIG.read_text())
    assert sql.count("ADD COLUMN IF NOT EXISTS cut_off BOOLEAN NOT NULL DEFAULT FALSE") == 1
    for forbidden in ("DROP ", "ALTER COLUMN", "UPDATE ", "DELETE ", "status_check"):
        assert forbidden not in sql  # no new status value, nothing that breaks an older image


def test_the_migration_documents_its_rollback():
    text = _MIG.read_text()
    assert "Rollback" in text and "DROP COLUMN cut_off" in text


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
        pytest.skip(f"Postgres not reachable for the migration 089 test: {exc}")
    admin.autocommit = True
    name = f"t089_{uuid.uuid4().hex[:12]}"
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
            cur.execute(_M027.read_text())
            cur.execute(_M047.read_text())
            cur.execute(_M086.read_text())
            cur.execute(
                "INSERT INTO web_conversations (conversation_id, user_id, title) VALUES (%s, 'alice', 'old')",
                (_CHAT,),
            )
            cur.execute(
                "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content) "
                "VALUES (%s, %s, 'alice', 'assistant', 'an old answer')",
                (str(uuid.uuid4()), _CHAT),
            )
            cur.execute(_MIG.read_text())
            cur.execute(_MIG.read_text())  # idempotent: a second run is a no-op
        yield conn
    finally:
        conn.close()
        with admin.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()


def test_existing_rows_read_false(db):
    with db.cursor() as cur:
        cur.execute("SELECT cut_off FROM web_messages WHERE content = 'an old answer'")
        assert cur.fetchone() == (False,)


def test_a_complete_row_can_be_cut_off(db):
    with db.cursor() as cur:
        mid = str(uuid.uuid4())
        cur.execute(
            "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content, status, cut_off) "
            "VALUES (%s, %s, 'alice', 'assistant', 'cut', 'complete', TRUE)",
            (mid, _CHAT),
        )
        cur.execute("SELECT status, cut_off FROM web_messages WHERE message_id = %s", (mid,))
        assert cur.fetchone() == ("complete", True)
