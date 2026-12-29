# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 148, and facts in export, import and erasure (LUM-1222), on real Postgres."""

from __future__ import annotations

import uuid

import psycopg2
import pytest
from tests._chat_attachments_db import _MIGRATIONS
from tests._facts_db import add_members
from tests._facts_db import scratch_facts_db

_148 = _MIGRATIONS / "148-facts.sql"


@pytest.fixture
def store():
    with scratch_facts_db() as db:
        yield db


def _columns(db, table):
    return {
        r["column_name"]
        for r in db.fetch_all(
            "SELECT column_name FROM information_schema.columns WHERE table_name = %s", (table,)
        )
    }


def test_runs_twice_and_copies_the_switch_once(store):
    store.execute("ALTER TABLE member_instructions DROP COLUMN use_facts, DROP COLUMN notice_facts")
    store.execute("INSERT INTO member_instructions (user_id, enabled) VALUES ('alice', FALSE)")
    store.execute("INSERT INTO member_instructions (user_id, enabled) VALUES ('bob', TRUE)")
    store.execute(_148.read_text())
    rows = {
        r["user_id"]: (r["use_facts"], r["notice_facts"])
        for r in store.fetch_all("SELECT * FROM member_instructions")
    }
    assert rows == {"alice": (False, True), "bob": (True, True)}
    store.execute("UPDATE member_instructions SET use_facts = TRUE WHERE user_id = 'alice'")
    store.execute(_148.read_text())
    row = store.fetch_one("SELECT use_facts FROM member_instructions WHERE user_id = 'alice'")
    assert row["use_facts"] is True
    assert {"fact_refs", "seeded"} <= _columns(store, "web_messages")


@pytest.mark.parametrize(
    "scope,state,text,source,kept",
    [
        ("shared", "offered", "x", "noticed", False),
        ("system", "kept", "x", "typed", True),
        ("personal", "kept", "", "typed", True),
        ("personal", "kept", "x" * 301, "typed", True),
        ("personal", "kept", "x", "typed", False),
        ("personal", "gone", "x", "typed", True),
        ("personal", "kept", "x", "model", True),
    ],
)
def test_the_table_refuses(store, scope, state, text, source, kept):
    add_members(store, alice="Alice")
    with pytest.raises(psycopg2.errors.CheckViolation):
        store.execute(
            "INSERT INTO facts (id, user_id, scope, state, text, source, kept_at) "
            "VALUES (%s::uuid, 'alice', %s, %s, %s, %s, CASE WHEN %s THEN NOW() END)",
            (str(uuid.uuid4()), scope, state, text, source, kept),
        )


@pytest.fixture
def full_db(monkeypatch, tmp_path):
    """The whole schema (``init.sql`` and every migration), as an installation has it."""
    from adapters.postgres_store import PostgresStore
    from tests._chat_attachments_db import pg_kwargs
    from tests.integration._pgguard import require_postgres

    import config

    try:
        admin = psycopg2.connect(connect_timeout=3, **pg_kwargs())
    except Exception as exc:  # noqa: BLE001
        require_postgres(exc, what="Postgres for the facts export test")
        return
    admin.autocommit = True
    name = f"t1222_{uuid.uuid4().hex[:12]}"
    with admin.cursor() as cur:
        cur.execute(f'CREATE DATABASE "{name}"')
    db = None
    try:
        conn = psycopg2.connect(connect_timeout=3, **pg_kwargs(name))
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute((_MIGRATIONS.parent / "init.sql").read_text())
            for path in sorted(_MIGRATIONS.glob("*.sql")):
                cur.execute(path.read_text())
        conn.close()
        db = PostgresStore(**pg_kwargs(name))
        monkeypatch.setitem(config._instances, "metadata_store", db)
        monkeypatch.setattr("services.user_export._USER_EXPORT_DIR", tmp_path)
        yield db
    finally:
        if db is not None:
            db.close()
        with admin.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()


def _member_with_facts(db):
    from services import facts
    from services import users

    alice = users.create_user("alice@example.org", "a-long-enough-password", "admin").id
    shared = facts.add(alice, fact_id=str(uuid.uuid4()), text="I like tea", source="typed")
    facts.change(alice, shared.fact["id"], shared=True)
    gone = facts.add(alice, fact_id=str(uuid.uuid4()), text="I am 30", source="told")
    facts.delete(alice, gone.fact["id"])
    db.execute(
        "INSERT INTO member_instructions (user_id, enabled, use_facts, notice_facts) "
        "VALUES (%s, FALSE, FALSE, FALSE)",
        (alice,),
    )
    return alice, shared.fact["id"]


def test_export_and_import_keep_the_facts_and_take_them_private(full_db, tmp_path):
    import io
    import zipfile

    from services import facts
    from services import user_export

    alice, fact_id = _member_with_facts(full_db)
    archive, _ = user_export.export_user(alice)
    names = zipfile.ZipFile(io.BytesIO(archive)).namelist()
    assert {"postgres/facts.json", "postgres/fact_marks.json"} <= set(names)
    # Into a household where the old rows are gone, as after a move.
    for table in ("facts", "fact_marks", "member_instructions"):
        full_db.execute(f"DELETE FROM {table}")
    path = tmp_path / "again.zip"
    path.write_bytes(archive)
    user_export.import_user(path, "carol@example.org", "a-long-enough-password")
    row = full_db.fetch_one("SELECT * FROM facts")
    assert str(row["id"]) == fact_id and row["scope"] == "personal" and row["state"] == "kept"
    assert row["user_id"] != alice
    assert len(facts.marks(row["user_id"])) == 1
    switches = full_db.fetch_one("SELECT use_facts, notice_facts FROM member_instructions")
    assert (switches["use_facts"], switches["notice_facts"]) == (False, False)


def test_messages_of_an_older_export_count_as_copied(full_db, tmp_path):
    import io
    import json
    import zipfile

    from services import user_export

    alice, _ = _member_with_facts(full_db)
    chat = str(uuid.uuid4())
    full_db.execute(
        "INSERT INTO web_conversations (conversation_id, user_id, title) "
        "VALUES (%s::uuid, %s, 'x')",
        (chat, alice),
    )
    full_db.execute(
        "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content, status) "
        "VALUES (%s::uuid, %s::uuid, %s, 'user', 'I am 30', 'complete')",
        (str(uuid.uuid4()), chat, alice),
    )
    archive, _ = user_export.export_user(alice)
    path = tmp_path / "old.zip"
    with zipfile.ZipFile(io.BytesIO(archive)) as old, zipfile.ZipFile(path, "w") as new:
        for name in old.namelist():
            data = old.read(name)
            if name == "postgres/web_messages.json":
                rows = json.loads(data)
                for row in rows:
                    del row["seeded"]
                data = json.dumps(rows).encode()
            new.writestr(name, data)
    for table in ("web_messages", "web_conversations", "facts", "fact_marks"):
        full_db.execute(f"DELETE FROM {table}")
    user_export.import_user(path, "carol@example.org", "a-long-enough-password")
    assert full_db.fetch_one("SELECT seeded FROM web_messages")["seeded"] is True


def test_erasure_takes_shared_facts_and_marks_too(full_db):
    from services import user_erasure

    alice, _ = _member_with_facts(full_db)
    with full_db.transaction():
        counts = user_erasure._delete_rows(full_db, alice)
    assert counts["facts"] == 1 and counts["fact_marks"] == 1
    assert full_db.fetch_one("SELECT COUNT(*) AS n FROM facts")["n"] == 0
