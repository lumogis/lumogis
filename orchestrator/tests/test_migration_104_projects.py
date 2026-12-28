# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 104 (projects): idempotent, and its constraints hold (LUM-1040)."""

from __future__ import annotations

import uuid
from pathlib import Path

import psycopg2.errors
import pytest
from tests._chat_attachments_db import scratch_attachments_db

_SQL = (Path(__file__).resolve().parents[2] / "postgres/migrations/104-projects.sql").read_text()


@pytest.fixture(scope="module")
def store():
    with scratch_attachments_db() as s:
        yield s


def test_applies_twice_without_error(store):
    store.execute(_SQL)
    store.execute(_SQL)


def _project(store, name="p", instructions="", scope="personal") -> str:
    pid = str(uuid.uuid4())
    store.execute(
        "INSERT INTO projects (project_id, user_id, name, instructions, scope) "
        "VALUES (%s::uuid, 'anna', %s, %s, %s)",
        (pid, name, instructions, scope),
    )
    return pid


def test_project_checks(store):
    for bad in (
        dict(name=""),
        dict(name="x" * 81),
        dict(instructions="y" * 2001),
        dict(scope="system"),
    ):
        with pytest.raises(psycopg2.errors.CheckViolation):
            _project(store, **bad)
    _project(store, name="x" * 80, instructions="y" * 2000, scope="shared")


def _library_row(store, pid, doc, **over):
    cols = dict(
        id=str(uuid.uuid4()),
        user_id="anna",
        source="library",
        document_id=doc,
        original_filename="a.pdf",
        stored_suffix=".pdf",
        mime_type="application/pdf",
        kind="document",
        size_bytes=0,
        status="ready",
        project_id=pid,
        **over,
    )
    names = ", ".join(cols)
    marks = ", ".join(["%s"] * len(cols))
    store.execute(f"INSERT INTO chat_attachments ({names}) VALUES ({marks})", tuple(cols.values()))


def test_file_row_shape_and_uniqueness(store):
    pid = _project(store)
    _library_row(store, pid, 7)
    with pytest.raises(psycopg2.errors.UniqueViolation):
        _library_row(store, pid, 7)
    _library_row(store, _project(store), 7)  # the same document in another project is fine
    chat = str(uuid.uuid4())
    store.execute(
        "INSERT INTO web_conversations (conversation_id, user_id) VALUES (%s::uuid, 'anna')",
        (chat,),
    )
    with pytest.raises(psycopg2.errors.CheckViolation):
        _library_row(store, pid, 8, conversation_id=chat)


def test_delete_project_nulls_chats_and_cascades_files(store):
    pid = _project(store)
    chat = str(uuid.uuid4())
    store.execute(
        "INSERT INTO web_conversations (conversation_id, user_id, project_id) "
        "VALUES (%s::uuid, 'anna', %s::uuid)",
        (chat, pid),
    )
    _library_row(store, pid, 99)
    store.execute("DELETE FROM projects WHERE project_id = %s::uuid", (pid,))
    row = store.fetch_one(
        "SELECT project_id FROM web_conversations WHERE conversation_id = %s::uuid", (chat,)
    )
    assert row["project_id"] is None
    left = store.fetch_one(
        "SELECT COUNT(*) AS n FROM chat_attachments "
        "WHERE document_id = 99 AND project_id = %s::uuid",
        (pid,),
    )
    assert left["n"] == 0
