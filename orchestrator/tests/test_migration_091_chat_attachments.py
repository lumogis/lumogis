# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 091: ``chat_attachments`` (LUM-1017).

The static half reads the SQL and always runs. The live half builds a pre-091 database
(migrations 027 + 047 + 086 + 089), applies 091 twice and proves the keys and CHECKs. It
skips, like the 089 test, when no Postgres is reachable.
"""

# ruff: noqa: E501  (SQL literals)

from __future__ import annotations

import os
import re
import typing
import uuid
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parent.parent.parent
_MIG = _REPO / "postgres" / "migrations" / "091-chat-attachments.sql"
_PRE = [
    _REPO / "postgres" / "migrations" / "027-web-conversations.sql",
    _REPO / "postgres" / "migrations" / "047-web-messages-refs.sql",
    _REPO / "postgres" / "migrations" / "086-web-chat-saved.sql",
    _REPO / "postgres" / "migrations" / "089-web-messages-cut-off.sql",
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
"""


def _strip_comments(sql: str) -> str:
    return " ".join(re.sub(r"--[^\n]*", "", sql).split())


def _check_list(sql: str, column: str) -> set[str]:
    """The quoted values of ``<column> ... IN ( ... )`` in the statement."""
    m = re.search(rf"\b{column}\s+TEXT[^,]*?IN\s*\(([^)]*)\)", sql)
    assert m, f"no CHECK list found for {column}"
    return set(re.findall(r"'([^']+)'", m.group(1)))


def test_the_migration_creates_the_table_idempotently_with_both_foreign_keys():
    sql = _strip_comments(_MIG.read_text())
    assert "CREATE TABLE IF NOT EXISTS chat_attachments" in sql
    assert "user_id TEXT NOT NULL DEFAULT 'default'" in sql
    assert (
        "conversation_id UUID NULL REFERENCES web_conversations(conversation_id) ON DELETE CASCADE"
        in sql
    )
    assert "message_id UUID NULL REFERENCES web_messages(message_id) ON DELETE SET NULL" in sql
    assert "read_attempt INT NOT NULL DEFAULT 1" in sql
    assert "read_started_at TIMESTAMPTZ NULL" in sql
    assert "chat_attachments_bound_has_chat" in sql
    assert "CREATE OR REPLACE TRIGGER chat_attachments_updated_at" in sql
    for forbidden in ("DROP ", "ALTER TABLE web_", "DELETE FROM", "UPDATE web_"):
        assert forbidden not in sql  # additive: nothing that breaks an older image


def test_the_check_lists_match_the_response_model_literals():
    from models.api_v1 import ChatAttachmentResponse

    sql = _strip_comments(_MIG.read_text())
    hints = typing.get_type_hints(ChatAttachmentResponse)
    status_values = set(typing.get_args(hints["status"]))
    error_values = {
        v
        for arg in typing.get_args(hints["error"])
        for v in (typing.get_args(arg) or (arg,))
        if isinstance(v, str)
    }
    kind_values = set(typing.get_args(hints["kind"]))
    assert _check_list(sql, "status") == status_values
    assert _check_list(sql, "error") == error_values
    assert _check_list(sql, "kind") == kind_values


def test_the_migration_documents_its_rollback():
    text = _MIG.read_text()
    assert "Rollback" in text and "DROP TABLE chat_attachments" in text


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
        pytest.skip(f"Postgres not reachable for the migration 091 test: {exc}")
    admin.autocommit = True
    name = f"t091_{uuid.uuid4().hex[:12]}"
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


def _chat_and_message(cur) -> tuple[str, str]:
    chat, msg = str(uuid.uuid4()), str(uuid.uuid4())
    cur.execute(
        "INSERT INTO web_conversations (conversation_id, user_id, title) VALUES (%s, 'alice', 't')",
        (chat,),
    )
    cur.execute(
        "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content) "
        "VALUES (%s, %s, 'alice', 'user', 'q')",
        (msg, chat),
    )
    return chat, msg


def _insert(cur, *, conversation_id=None, message_id=None) -> str:
    aid = str(uuid.uuid4())
    cur.execute(
        "INSERT INTO chat_attachments (id, user_id, conversation_id, message_id, original_filename, "
        "stored_suffix, mime_type, kind, size_bytes) "
        "VALUES (%s, 'alice', %s, %s, 'a.txt', '.txt', 'text/plain', 'document', 10)",
        (aid, conversation_id, message_id),
    )
    return aid


def test_a_new_row_reads_the_defaults(db):
    with db.cursor() as cur:
        aid = _insert(cur)
        cur.execute(
            "SELECT status, error, read_attempt, read_started_at, filed_at, removed_from_library "
            "FROM chat_attachments WHERE id = %s",
            (aid,),
        )
        assert cur.fetchone() == ("reading", None, 1, None, None, False)


def test_deleting_the_message_sets_message_id_null(db):
    with db.cursor() as cur:
        chat, msg = _chat_and_message(cur)
        aid = _insert(cur, conversation_id=chat, message_id=msg)
        cur.execute("DELETE FROM web_messages WHERE message_id = %s", (msg,))
        cur.execute(
            "SELECT conversation_id::text, message_id FROM chat_attachments WHERE id = %s", (aid,)
        )
        assert cur.fetchone() == (chat, None)


def test_deleting_the_conversation_deletes_the_row(db):
    with db.cursor() as cur:
        chat, msg = _chat_and_message(cur)
        aid = _insert(cur, conversation_id=chat, message_id=msg)
        cur.execute("DELETE FROM web_conversations WHERE conversation_id = %s", (chat,))
        cur.execute("SELECT count(*) FROM chat_attachments WHERE id = %s", (aid,))
        assert cur.fetchone() == (0,)


def test_a_bound_row_without_a_conversation_is_refused(db):
    with db.cursor() as cur:
        _, msg = _chat_and_message(cur)
        with pytest.raises(psycopg2.errors.CheckViolation) as ei:
            _insert(cur, conversation_id=None, message_id=msg)
        assert "chat_attachments_bound_has_chat" in str(ei.value)


def test_the_status_error_and_kind_checks_refuse_other_values(db):
    with db.cursor() as cur:
        aid = _insert(cur)
        for sql in (
            "UPDATE chat_attachments SET status = 'done' WHERE id = %s",
            "UPDATE chat_attachments SET error = 'no_extractor' WHERE id = %s",
            "UPDATE chat_attachments SET kind = 'audio' WHERE id = %s",
            "UPDATE chat_attachments SET size_bytes = 0 WHERE id = %s",
        ):
            with pytest.raises(psycopg2.errors.CheckViolation):
                cur.execute(sql, (aid,))


def test_the_indexes_and_the_updated_at_trigger_exist(db):
    with db.cursor() as cur:
        cur.execute("SELECT indexname FROM pg_indexes WHERE tablename = 'chat_attachments'")
        names = {r[0] for r in cur.fetchall()}
        assert {
            "idx_chat_attachments_conversation",
            "idx_chat_attachments_unsent",
            "idx_chat_attachments_message",
            "idx_chat_attachments_stored_path",
        } <= names
        aid = _insert(cur)
        cur.execute(
            "UPDATE chat_attachments SET created_at = NOW() - interval '1 day' WHERE id = %s",
            (aid,),
        )
        cur.execute("UPDATE chat_attachments SET text_truncated = TRUE WHERE id = %s", (aid,))
        cur.execute("SELECT updated_at > created_at FROM chat_attachments WHERE id = %s", (aid,))
        assert cur.fetchone() == (True,)
