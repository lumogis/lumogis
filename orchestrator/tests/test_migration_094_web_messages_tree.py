# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 094: chat messages form a tree; pinned chats (LUM-1014).

Static checks read the SQL and always run. The database half builds the schema up to 093 in
a scratch database, writes linear chats, applies 094 twice and reads back the tree.
"""

from __future__ import annotations

import re
import uuid
from contextlib import contextmanager
from pathlib import Path

import psycopg2
import pytest
from tests._chat_attachments_db import _MIGRATIONS
from tests._chat_attachments_db import _SCHEMA_FILES
from tests._chat_attachments_db import _STUBS
from tests._chat_attachments_db import pg_kwargs
from tests.integration._pgguard import require_postgres

_MIG: Path = _MIGRATIONS / "094-web-messages-tree.sql"


def _code(sql: str) -> str:
    return " ".join(re.sub(r"--[^\n]*", "", sql).split())


# ── static ───────────────────────────────────────────────────────────────────


def test_file_is_idempotent_markers():
    sql = _code(_MIG.read_text())
    assert sql.count("ADD COLUMN IF NOT EXISTS") == 4
    assert "EXCEPTION WHEN duplicate_object THEN NULL" in sql
    assert sql.count("CREATE INDEX IF NOT EXISTS") == 2
    assert sql.count("CREATE UNIQUE INDEX IF NOT EXISTS") == 1
    assert sql.count("CREATE OR REPLACE FUNCTION") == 3
    assert sql.count("CREATE OR REPLACE TRIGGER") == 1
    assert "WHERE current_leaf_id IS NULL" in sql  # the backfill never re-parents a chat


def test_constraint_and_trigger_names():
    sql = _code(_MIG.read_text())
    assert (
        "web_messages_parent_fk" in sql
        and "FOREIGN KEY (conversation_id, parent_message_id)" in sql
    )
    assert "TRIGGER web_messages_parent BEFORE INSERT ON web_messages" in sql
    assert "web_messages_parent" < "web_messages_seq"  # triggers fire by name


def test_trigger_function_comment_names_single_row_rule():
    text = _MIG.read_text()
    assert "one row per statement" in text
    assert "Rollback" in text and "DROP TRIGGER web_messages_parent" in text


# ── database ─────────────────────────────────────────────────────────────────


@contextmanager
def _db_at_093():
    try:
        admin = psycopg2.connect(connect_timeout=3, **pg_kwargs())
    except Exception as exc:  # noqa: BLE001
        require_postgres(exc, what="Postgres for the 094 migration tests")
        return
    admin.autocommit = True
    name = f"t1014m_{uuid.uuid4().hex[:10]}"
    with admin.cursor() as cur:
        cur.execute(f'CREATE DATABASE "{name}"')
    conn = psycopg2.connect(connect_timeout=3, **pg_kwargs(name))
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(_STUBS)
            for fname in _SCHEMA_FILES:
                if not fname.startswith("094"):
                    cur.execute((_MIGRATIONS / fname).read_text())
        yield conn
    finally:
        conn.close()
        with admin.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()


def _apply(conn):
    with conn.cursor() as cur:
        cur.execute(_MIG.read_text())


def _chat(conn, n_rows: int, *, summarised: int = 0) -> tuple[str, list[str]]:
    cid = str(uuid.uuid4())
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO web_conversations (conversation_id, user_id, title) VALUES (%s, 'u', 't')",
            (cid,),
        )
        ids = []
        for i in range(n_rows):
            mid = str(uuid.uuid4())
            cur.execute(
                "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content) "
                "VALUES (%s, %s, 'u', %s, 'x')",
                (mid, cid, "user" if i % 2 == 0 else "assistant"),
            )
            ids.append(mid)
        cur.execute(
            "UPDATE web_conversations SET summarised_message_count = %s WHERE conversation_id = %s",
            (summarised, cid),
        )
    return cid, ids


def test_backfill_links_each_row_to_previous_and_sets_leaf():
    with _db_at_093() as conn:
        c1, ids1 = _chat(conn, 4)
        c2, ids2 = _chat(conn, 2)
        _apply(conn)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT message_id::text, parent_message_id::text FROM web_messages "
                "WHERE conversation_id = %s ORDER BY seq",
                (c1,),
            )
            got = cur.fetchall()
            assert [g[1] for g in got] == [None, *ids1[:-1]]
            cur.execute(
                "SELECT current_leaf_id::text FROM web_conversations WHERE conversation_id = %s",
                (c2,),
            )
            assert cur.fetchone()[0] == ids2[-1]


def test_backfill_sets_summarised_through_seq_from_count():
    with _db_at_093() as conn:
        c1, _ = _chat(conn, 4, summarised=2)
        c0, _ = _chat(conn, 3, summarised=0)
        _apply(conn)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT conversation_id::text, summarised_through_seq FROM web_conversations"
            )
            by = dict(cur.fetchall())
        assert by[c1] == 2 and by[c0] == 0


def test_second_run_keeps_a_root_sibling_a_root():
    with _db_at_093() as conn:
        cid, ids = _chat(conn, 2)
        _apply(conn)
        sibling = str(uuid.uuid4())
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE web_conversations SET current_leaf_id = NULL WHERE conversation_id = %s",
                (cid,),
            )
            cur.execute(
                "UPDATE web_conversations SET current_leaf_id = %s WHERE conversation_id = %s",
                (ids[-1], cid),
            )
            cur.execute(
                "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content, "
                "parent_message_id, seq) VALUES (%s, %s, 'u', 'user', 'root2', NULL, 10)",
                (sibling, cid),
            )
        _apply(conn)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT parent_message_id FROM web_messages WHERE message_id = %s", (sibling,)
            )
            assert cur.fetchone()[0] is None


def test_apply_twice_changes_nothing():
    with _db_at_093() as conn:
        cid, _ = _chat(conn, 4, summarised=2)
        _apply(conn)
        snap = "SELECT message_id, parent_message_id, seq FROM web_messages ORDER BY seq"
        with conn.cursor() as cur:
            cur.execute(snap)
            first = cur.fetchall()
            cur.execute("SELECT current_leaf_id, summarised_through_seq FROM web_conversations")
            head = cur.fetchall()
        _apply(conn)
        with conn.cursor() as cur:
            cur.execute(snap)
            assert cur.fetchall() == first
            cur.execute("SELECT current_leaf_id, summarised_through_seq FROM web_conversations")
            assert cur.fetchall() == head


def test_parent_must_be_in_the_same_chat():
    with _db_at_093() as conn:
        c1, ids1 = _chat(conn, 2)
        c2, ids2 = _chat(conn, 2)
        _apply(conn)
        with conn.cursor() as cur:
            with pytest.raises(psycopg2.errors.ForeignKeyViolation):
                cur.execute(
                    "INSERT INTO web_messages (message_id, conversation_id, user_id, role, "
                    "content, parent_message_id) VALUES (%s, %s, 'u', 'user', 'x', %s)",
                    (str(uuid.uuid4()), c1, ids2[0]),
                )
            cur.execute("DELETE FROM web_messages WHERE message_id = %s", (ids1[0],))
            cur.execute("SELECT count(*) FROM web_messages WHERE conversation_id = %s", (c2,))
            assert cur.fetchone()[0] == 2  # the cascade never crosses chats


def test_multi_row_insert_without_parents_is_documented():
    """Pins "one row per statement": both rows of a two-row insert hang off the old leaf."""
    with _db_at_093() as conn:
        cid, ids = _chat(conn, 2)
        _apply(conn)
        q, a = str(uuid.uuid4()), str(uuid.uuid4())
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content) "
                "VALUES (%s, %s, 'u', 'user', 'q'), (%s, %s, 'u', 'assistant', 'a')",
                (q, cid, a, cid),
            )
            cur.execute(
                "SELECT message_id::text, parent_message_id::text FROM web_messages "
                "WHERE message_id IN (%s, %s)",
                (q, a),
            )
            parents = dict(cur.fetchall())
        assert parents[q] == parents[a] == ids[-1]


def test_trigger_names_sort_parent_before_seq():
    with _db_at_093() as conn:
        cid, ids = _chat(conn, 1)
        _apply(conn)
        mid = str(uuid.uuid4())
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content) "
                "VALUES (%s, %s, 'u', 'user', 'x') RETURNING seq, parent_message_id::text",
                (mid, cid),
            )
            seq, parent = cur.fetchone()
        assert seq == 2 and parent == ids[0]
