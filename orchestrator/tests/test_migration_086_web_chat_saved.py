# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 086: chats saved on the server (LUM-994).

Static half reads the SQL (always runs). Live half builds a pre-086 database
(migrations 027 + 047, seeded with old chats), applies 086 twice and proves the
backfill, the order trigger, the count triggers and the no-catch-up rule. Skips,
like the other migration regressions here, when no Postgres is reachable.
"""

# ruff: noqa: E501  (SQL literals)

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parent.parent.parent
_MIG = _REPO / "postgres" / "migrations" / "086-web-chat-saved.sql"
_M027 = _REPO / "postgres" / "migrations" / "027-web-conversations.sql"
_M047 = _REPO / "postgres" / "migrations" / "047-web-messages-refs.sql"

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


# ── static ───────────────────────────────────────────────────────────────────


def test_the_migration_is_idempotent_by_construction():
    sql = _strip_comments(_MIG.read_text())
    assert sql.count("ADD COLUMN IF NOT EXISTS") == 5
    assert "CREATE UNIQUE INDEX IF NOT EXISTS web_messages_conversation_seq_uniq" in sql
    assert sql.count("CREATE INDEX IF NOT EXISTS") == 3
    assert sql.count("CREATE OR REPLACE TRIGGER") == 2
    assert "EXCEPTION WHEN duplicate_object THEN NULL" in sql


def test_the_migration_documents_its_rollback():
    text = _MIG.read_text()
    assert "Rollback" in text and "DROP TRIGGER web_messages_seq" in text


# ── live ─────────────────────────────────────────────────────────────────────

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


_OLD_CHAT = str(uuid.uuid4())
_TIED_CHAT = str(uuid.uuid4())
_EMPTY_CHAT = str(uuid.uuid4())
_T = "2026-11-01 10:00:00+00"


@pytest.fixture(scope="module")
def db():
    try:
        admin = psycopg2.connect(**_kwargs())
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Postgres not reachable for the migration 086 test: {exc}")
    admin.autocommit = True
    name = f"t086_{uuid.uuid4().hex[:12]}"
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
            # A pre-086 world: a chat with 3 messages and NO sessions row, one with
            # equal timestamps, and one empty row.
            cur.execute(
                "INSERT INTO web_conversations (conversation_id, user_id, title) VALUES "
                "(%s, 'alice', 'old'), (%s, 'alice', 'tied'), (%s, 'alice', 'empty')",
                (_OLD_CHAT, _TIED_CHAT, _EMPTY_CHAT),
            )
            for i, (role, ts) in enumerate(
                [
                    ("user", "2026-11-01 10:00:00+00"),
                    ("assistant", "2026-11-01 10:00:05+00"),
                    ("user", "2026-11-01 10:01:00+00"),
                ]
            ):
                cur.execute(
                    "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content, created_at) "
                    "VALUES (%s, %s, 'alice', %s, %s, %s)",
                    (str(uuid.uuid4()), _OLD_CHAT, role, f"m{i}", ts),
                )
            ids = sorted(str(uuid.uuid4()) for _ in range(3))
            for i, mid in enumerate(ids):
                cur.execute(
                    "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content, created_at) "
                    "VALUES (%s, %s, 'alice', 'user', %s, %s)",
                    (mid, _TIED_CHAT, f"t{i}", _T),
                )
            cur.execute(_MIG.read_text())
            cur.execute(_MIG.read_text())  # idempotent: a second run is a no-op
        yield conn
    finally:
        conn.close()
        with admin.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()


def _one(conn, sql, params=()):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()


def test_backfill_gives_old_messages_an_order(db):
    with db.cursor() as cur:
        cur.execute(
            "SELECT content, seq FROM web_messages WHERE conversation_id = %s ORDER BY seq",
            (_OLD_CHAT,),
        )
        assert cur.fetchall() == [("m0", 1), ("m1", 2), ("m2", 3)]


def test_backfill_breaks_timestamp_ties_by_id_and_keeps_seq_unique(db):
    with db.cursor() as cur:
        cur.execute(
            "SELECT message_id::text, seq FROM web_messages WHERE conversation_id = %s ORDER BY seq",
            (_TIED_CHAT,),
        )
        rows = cur.fetchall()
    assert [s for _, s in rows] == [1, 2, 3]
    assert [m for m, _ in rows] == sorted(m for m, _ in rows)


def test_last_message_at_follows_the_newest_message(db):
    (ts,) = _one(
        db, "SELECT last_message_at FROM web_conversations WHERE conversation_id = %s", (_OLD_CHAT,)
    )
    assert ts.isoformat().startswith("2026-11-01T10:01:00")
    (none,) = _one(
        db,
        "SELECT last_message_at FROM web_conversations WHERE conversation_id = %s",
        (_EMPTY_CHAT,),
    )
    assert none is None


def test_migration_marks_old_chats_summarised(db):
    """No catch-up: an old chat with 3 messages and no sessions row counts as summarised."""
    (n, done) = _one(
        db,
        "SELECT message_count, summarised_message_count FROM web_conversations WHERE conversation_id = %s",
        (_OLD_CHAT,),
    )
    assert (n, done) == (3, 3)
    # nothing is left for the sweep to pick up
    (open_count,) = _one(
        db, "SELECT count(*) FROM web_conversations WHERE message_count > summarised_message_count"
    )
    assert open_count == 0


def test_trigger_assigns_the_next_seq_and_a_new_message_is_unsummarised(db):
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content) VALUES (%s, %s, 'alice', 'user', 'new')",
            (str(uuid.uuid4()), _OLD_CHAT),
        )
        cur.execute("SELECT max(seq) FROM web_messages WHERE conversation_id = %s", (_OLD_CHAT,))
        assert cur.fetchone()[0] == 4
        cur.execute(
            "SELECT message_count, summarised_message_count FROM web_conversations WHERE conversation_id = %s",
            (_OLD_CHAT,),
        )
        assert cur.fetchone() == (4, 3)


def test_explicit_seq_is_kept_and_a_duplicate_refused(db):
    chat = str(uuid.uuid4())
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO web_conversations (conversation_id, user_id) VALUES (%s, 'alice')", (chat,)
        )
        cur.execute(
            "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content, seq) VALUES (%s, %s, 'alice', 'user', 'x', 7)",
            (str(uuid.uuid4()), chat),
        )
        with pytest.raises(psycopg2.errors.UniqueViolation) as exc:
            cur.execute(
                "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content, seq) VALUES (%s, %s, 'alice', 'user', 'y', 7)",
                (str(uuid.uuid4()), chat),
            )
        assert exc.value.diag.constraint_name == "web_messages_conversation_seq_uniq"


def test_status_check_refuses_an_unknown_status(db):
    chat = str(uuid.uuid4())
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO web_conversations (conversation_id, user_id) VALUES (%s, 'alice')", (chat,)
        )
        with pytest.raises(psycopg2.errors.CheckViolation):
            cur.execute(
                "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content, status) VALUES (%s, %s, 'alice', 'user', 'x', 'weird')",
                (str(uuid.uuid4()), chat),
            )


def test_bump_uses_the_message_time_not_now(db):
    chat = str(uuid.uuid4())
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO web_conversations (conversation_id, user_id) VALUES (%s, 'alice')", (chat,)
        )
        cur.execute(
            "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content, created_at) VALUES (%s, %s, 'alice', 'user', 'x', '2020-01-01 00:00:00+00')",
            (str(uuid.uuid4()), chat),
        )
        cur.execute(
            "SELECT last_message_at FROM web_conversations WHERE conversation_id = %s", (chat,)
        )
        assert cur.fetchone()[0].year == 2020


def test_delete_trigger_keeps_counts(db):
    chat = str(uuid.uuid4())
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO web_conversations (conversation_id, user_id) VALUES (%s, 'alice')", (chat,)
        )
        for i in range(4):
            cur.execute(
                "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content) VALUES (%s, %s, 'alice', 'user', %s)",
                (str(uuid.uuid4()), chat, f"d{i}"),
            )
        cur.execute(
            "UPDATE web_conversations SET summarised_message_count = 4 WHERE conversation_id = %s",
            (chat,),
        )
        cur.execute("DELETE FROM web_messages WHERE conversation_id = %s AND seq = 4", (chat,))
        cur.execute(
            "SELECT message_count, summarised_message_count FROM web_conversations WHERE conversation_id = %s",
            (chat,),
        )
        assert cur.fetchone() == (3, 3)
        # a whole-chat delete (cascade) must still work with the trigger in place
        cur.execute("DELETE FROM web_conversations WHERE conversation_id = %s", (chat,))
        cur.execute("SELECT count(*) FROM web_messages WHERE conversation_id = %s", (chat,))
        assert cur.fetchone()[0] == 0
