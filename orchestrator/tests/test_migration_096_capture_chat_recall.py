# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 096: notes go into chat (LUM-977 step 2a). Static half; always runs.

The live half (the D1 move and the narrowed trigger on a real Postgres) is L5 in
``tests/integration/test_capture_edit_recall_live.py``.
"""

from __future__ import annotations

import re
from pathlib import Path

_MIG = (
    Path(__file__).resolve().parent.parent.parent
    / "postgres"
    / "migrations"
    / "096-capture-chat-recall.sql"
)


def _sql() -> str:
    return " ".join(re.sub(r"--[^\n]*", "", _MIG.read_text()).split())


def test_M1_every_schema_change_is_idempotent():
    sql = _sql()
    added = re.findall(r"ADD COLUMN IF NOT EXISTS (\w+)", sql)
    assert added == [
        "in_chat",
        "recall_state",
        "recall_attempts",
        "recall_next_at",
        "recall_error",
        "older_note_offer",
    ]
    assert sql.count("ADD COLUMN") == len(added)
    assert re.search(
        r"DO \$\$ BEGIN ALTER TABLE captures ADD CONSTRAINT captures_recall_state_chk .*?"
        r"EXCEPTION WHEN duplicate_object THEN NULL; END \$\$;",
        sql,
    )
    assert "CREATE INDEX IF NOT EXISTS captures_recall_due_idx" in sql


def test_M2_the_data_move_is_never_unconditional():
    updates = re.findall(r"UPDATE captures SET .*?;", _sql())
    assert len(updates) == 2
    assert updates[0].endswith("WHERE status = 'pending';")
    assert "in_chat = FALSE, older_note_offer = TRUE" in updates[0]
    assert updates[1].endswith("WHERE status = 'failed';")
    assert "in_chat = TRUE" in updates[1] and "recall_state = 'catching_up'" in updates[1]


def test_M3_only_the_trigger_is_dropped_and_it_is_recreated_narrower():
    sql = _sql()
    assert "DELETE FROM" not in sql
    assert re.findall(r"DROP \w+ IF EXISTS \w+", sql) == [
        "DROP TRIGGER IF EXISTS set_captures_updated_at"
    ]
    assert sql.count("DROP ") == 1
    when = re.search(r"CREATE TRIGGER set_captures_updated_at .*? WHEN \((.*?)\) EXECUTE", sql)
    assert when
    assert re.findall(r"OLD\.(\w+) IS DISTINCT FROM NEW\.\1", when.group(1)) == [
        "title",
        "text",
        "url",
        "tags",
        "capture_type",
    ]


def test_M4_header_documents_rollback():
    assert "-- Rollback:" in _MIG.read_text()


def test_M5_the_trigger_is_replaced_before_the_data_move():
    sql = _sql()
    assert sql.index("CREATE TRIGGER set_captures_updated_at") < sql.index("UPDATE captures SET")
