# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 101: a Library document attached to a chat by id (LUM-1030).

The static half reads the SQL and always runs. The live half builds a pre-101 database
(migrations 027, 047, 086, 089 and 091) with an existing upload row, applies 101 twice and
proves the existing row survives and the shape CHECKs refuse the bad rows. It skips when no
Postgres is reachable, like the 091 test.
"""

# ruff: noqa: E501  (SQL literals)

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parent.parent.parent
_MIG = _REPO / "postgres" / "migrations" / "101-chat-attachments-library.sql"
_PRE = [
    _REPO / "postgres" / "migrations" / "027-web-conversations.sql",
    _REPO / "postgres" / "migrations" / "047-web-messages-refs.sql",
    _REPO / "postgres" / "migrations" / "086-web-chat-saved.sql",
    _REPO / "postgres" / "migrations" / "089-web-messages-cut-off.sql",
    _REPO / "postgres" / "migrations" / "091-chat-attachments.sql",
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


def test_M1_the_migration_adds_the_columns_both_checks_and_the_index_idempotently():
    sql = _strip_comments(_MIG.read_text())
    assert "ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'upload'" in sql
    assert "ADD COLUMN IF NOT EXISTS document_id BIGINT NULL" in sql
    assert "CHECK (source IN ('upload', 'library'))" in sql
    # Every constraint is dropped before it is added, so a second run is a no-op.
    for name in (
        "chat_attachments_size_bytes_check",
        "chat_attachments_source_check",
        "chat_attachments_source_shape",
    ):
        assert f"DROP CONSTRAINT IF EXISTS {name}" in sql
    assert "CREATE INDEX IF NOT EXISTS idx_chat_attachments_document" in sql
    assert "DELETE FROM" not in sql and "UPDATE chat_attachments" not in sql
    assert "Rollback" in _MIG.read_text()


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
        pytest.skip(f"Postgres not reachable for the migration 101 test: {exc}")
    admin.autocommit = True
    name = f"t101_{uuid.uuid4().hex[:12]}"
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
            # An upload row from before the migration: it must survive and read 'upload'.
            cur.execute(
                "INSERT INTO chat_attachments (id, user_id, original_filename, stored_suffix, "
                "mime_type, kind, size_bytes) VALUES (%s, 'alice', 'a.txt', '.txt', "
                "'text/plain', 'document', 10)",
                ("11111111-1111-1111-1111-111111111111",),
            )
            cur.execute(_MIG.read_text())
            cur.execute(_MIG.read_text())  # idempotent: a second run is a no-op
        yield conn
    finally:
        conn.close()
        with admin.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()


def _insert(
    cur, *, source="upload", document_id=None, size=10, stored_path=None, text=None, status="ready"
):
    cur.execute(
        "INSERT INTO chat_attachments (id, user_id, source, document_id, stored_path, text, "
        "original_filename, stored_suffix, mime_type, kind, size_bytes, status) "
        "VALUES (%s, 'alice', %s, %s, %s, %s, 'a.txt', '.txt', 'text/plain', 'document', %s, %s)",
        (str(uuid.uuid4()), source, document_id, stored_path, text, size, status),
    )


def test_M2_an_existing_upload_row_survives_and_reads_source_upload(db):
    with db.cursor() as cur:
        cur.execute(
            "SELECT source, document_id, size_bytes FROM chat_attachments WHERE id = %s",
            ("11111111-1111-1111-1111-111111111111",),
        )
        assert cur.fetchone() == ("upload", None, 10)


def test_M3_a_well_formed_library_row_is_accepted(db):
    with db.cursor() as cur:
        _insert(cur, source="library", document_id=7, size=0)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"source": "library", "document_id": 7, "size": 0, "stored_path": "/u/x/a.txt"},
        {"source": "library", "document_id": 7, "size": 0, "text": "t"},
        {"source": "library", "document_id": None, "size": 0},
        {"source": "library", "document_id": 0, "size": 0},
        {"source": "library", "document_id": 7, "size": 5},
        {"source": "library", "document_id": 7, "size": 0, "status": "reading"},
        {"source": "upload", "document_id": 7, "size": 10},
        {"source": "upload", "document_id": None, "size": 0},
        {"source": "x", "document_id": None, "size": 10},
    ],
)
def test_M3_the_shape_check_refuses_the_bad_rows(db, kwargs):
    with db.cursor() as cur, pytest.raises(psycopg2.errors.CheckViolation):
        _insert(cur, **kwargs)
