# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 107-house-speakers: the six speaker tables and the constraints in use (LUM-907)."""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

psycopg2 = pytest.importorskip("psycopg2")

_MIGRATION = (
    Path(__file__).resolve().parents[2] / "postgres" / "migrations" / "107-house-speakers.sql"
)
_MIGRATION_108 = (
    Path(__file__).resolve().parents[2]
    / "postgres"
    / "migrations"
    / "108-speaker-handoff-removed.sql"
)
_TABLES = (
    "speaker_tokens",
    "house_speakers",
    "speaker_member_prefs",
    "speaker_conversations",
    "speaker_messages",
    "speaker_requests",
)


def _connect():
    try:
        return psycopg2.connect(
            host=os.environ.get("POSTGRES_HOST", "postgres"),
            port=int(os.environ.get("POSTGRES_PORT", "5432")),
            user=os.environ.get("POSTGRES_USER", "lumogis"),
            password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
            dbname=os.environ.get("POSTGRES_DB", "lumogis"),
            connect_timeout=3,
        )
    except psycopg2.OperationalError as exc:
        if os.environ.get("LUMOGIS_REQUIRE_INTEGRATION_DB") == "1":
            pytest.fail(f"LUMOGIS_REQUIRE_INTEGRATION_DB=1 but Postgres is unreachable: {exc}")
        pytest.skip(f"Postgres not reachable: {exc}")


@pytest.fixture
def cur():
    conn = _connect()
    conn.autocommit = False
    schema = f"test_mig107_{uuid.uuid4().hex[:10]}"
    c = conn.cursor()
    c.execute(f"CREATE SCHEMA {schema}")
    c.execute(f"SET search_path TO {schema}, public")
    c.execute(_MIGRATION.read_text())
    try:
        yield c
    finally:
        conn.rollback()
        conn.close()


def test_the_migration_creates_the_six_tables_and_is_idempotent(cur):
    cur.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()"
    )
    assert set(_TABLES) <= {r[0] for r in cur.fetchall()}
    cur.execute(_MIGRATION.read_text())  # a second run changes nothing and does not fail


def test_the_migration_has_no_transaction_control_of_its_own():
    text = _MIGRATION.read_text().upper()
    assert "BEGIN;" not in text and "COMMIT;" not in text


def test_a_request_is_an_action_exactly_when_it_carries_an_action(cur):
    tok = str(uuid.uuid4())
    base = (
        "INSERT INTO speaker_requests (kind, action, token_id, candidates, expires_at) "
        "VALUES (%s, %s, %s, %s, now())"
    )
    cur.execute(base, ("action", '{"domain":"light"}', tok, ["u1"]))
    cur.execute(base, ("answer", None, tok, ["u1"]))
    for kind, action in (("answer", '{"domain":"light"}'), ("action", None)):
        cur.execute("SAVEPOINT s")
        with pytest.raises(psycopg2.errors.CheckViolation):
            cur.execute(base, (kind, action, tok, ["u1"]))
        cur.execute("ROLLBACK TO SAVEPOINT s")


def test_a_satellite_id_must_be_an_assist_entity_shaped_id(cur):
    cur.execute("INSERT INTO house_speakers (satellite_id) VALUES ('assist_satellite.kitchen')")
    for bad in ("Kitchen", "assist_satellite.", "assist satellite.kitchen", "kitchen"):
        cur.execute("SAVEPOINT s")
        with pytest.raises(psycopg2.errors.CheckViolation):
            cur.execute("INSERT INTO house_speakers (satellite_id) VALUES (%s)", (bad,))
        cur.execute("ROLLBACK TO SAVEPOINT s")


def test_a_token_row_needs_a_16_char_prefix_and_a_64_char_hash(cur):
    ok = (
        "INSERT INTO speaker_tokens (token_prefix, token_hash, label, created_by) "
        "VALUES (%s, %s, 'k', 'u')"
    )
    cur.execute(ok, ("a" * 16, "b" * 64))
    for prefix, digest in (("a" * 15, "b" * 64), ("a" * 16, "b" * 63)):
        cur.execute("SAVEPOINT s")
        with pytest.raises(psycopg2.errors.CheckViolation):
            cur.execute(ok, (prefix, digest))
        cur.execute("ROLLBACK TO SAVEPOINT s")


def test_deleting_a_conversation_deletes_its_messages(cur):
    cur.execute("INSERT INTO speaker_conversations (ha_conversation_id) VALUES ('c1') RETURNING id")
    cid = cur.fetchone()[0]
    cur.execute(
        "INSERT INTO speaker_messages (conversation_id, seq, role, content) "
        "VALUES (%s, 1, 'member', 'hi')",
        (cid,),
    )
    cur.execute("DELETE FROM speaker_conversations WHERE id = %s", (cid,))
    cur.execute("SELECT count(*) FROM speaker_messages")
    assert cur.fetchone()[0] == 0


def test_one_conversation_per_home_assistant_conversation_id(cur):
    cur.execute("INSERT INTO speaker_conversations (ha_conversation_id) VALUES ('c1')")
    cur.execute("SAVEPOINT s")
    with pytest.raises(psycopg2.errors.UniqueViolation):
        cur.execute("INSERT INTO speaker_conversations (ha_conversation_id) VALUES ('c1')")
    cur.execute("ROLLBACK TO SAVEPOINT s")


# -- 108-speaker-handoff-removed (LUM-1120) ---------------------------------------------------


def _columns(cur, table):
    cur.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = %s",
        (table,),
    )
    return {r[0] for r in cur.fetchall()}


def test_m1_108_drops_the_hand_off_schema(cur):
    cur.execute(_MIGRATION_108.read_text())
    cur.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()"
    )
    assert "speaker_member_prefs" not in {r[0] for r in cur.fetchall()}
    requests_cols = _columns(cur, "speaker_requests")
    assert not requests_cols & {"question", "conversation_id", "read_aloud_until", "read_aloud_at"}
    assert {"claimed_by", "claimed_at", "utterance", "action"} <= requests_cols
    assert not _columns(cur, "house_speakers") & {"member_ids", "personal_read_aloud"}
    assert "handed_off_seq" not in _columns(cur, "speaker_conversations")


def test_m2_108_deletes_answer_rows_and_keeps_actions(cur):
    tok = str(uuid.uuid4())
    base = (
        "INSERT INTO speaker_requests (kind, action, token_id, candidates, expires_at) "
        "VALUES (%s, %s, %s, %s, now())"
    )
    cur.execute(base, ("answer", None, tok, ["u1"]))
    cur.execute(base, ("action", '{"domain":"light"}', tok, ["u1"]))
    cur.execute(_MIGRATION_108.read_text())
    cur.execute("SELECT kind FROM speaker_requests")
    assert [r[0] for r in cur.fetchall()] == ["action"]


def test_m3_an_answer_row_is_refused_after_108(cur):
    cur.execute(_MIGRATION_108.read_text())
    cur.execute("SAVEPOINT s")
    with pytest.raises(psycopg2.errors.CheckViolation) as err:
        cur.execute(
            "INSERT INTO speaker_requests (kind, token_id, candidates, expires_at) "
            "VALUES ('answer', %s, %s, now())",
            (str(uuid.uuid4()), ["u1"]),
        )
    assert "speaker_requests_kind_check" in str(err.value)
    cur.execute("ROLLBACK TO SAVEPOINT s")
    cur.execute(
        "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE conrelid = 'speaker_requests'::regclass AND contype = 'c' "
        "AND pg_get_constraintdef(oid) LIKE %s",
        ("%kind%",),
    )
    defs = dict(cur.fetchall())
    assert defs["speaker_requests_kind_check"] == "CHECK ((kind = 'action'::text))"
    assert "speaker_requests_check" in defs  # the two-column table check stays


def test_m4_108_is_idempotent_and_has_no_transaction_control(cur):
    cur.execute(_MIGRATION_108.read_text())
    cur.execute(_MIGRATION_108.read_text())
    text = _MIGRATION_108.read_text().upper()
    assert "BEGIN" not in text and "COMMIT" not in text
