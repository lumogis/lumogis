# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 092: ``member_instructions`` (LUM-1018). Static half; always runs.

The live half (CHECK violation on a real Postgres) is I1 in
``tests/integration/test_member_instructions_live.py``.
"""

from __future__ import annotations

import re
from pathlib import Path

_MIG = (
    Path(__file__).resolve().parent.parent.parent
    / "postgres"
    / "migrations"
    / ("092-member-instructions.sql")
)


def _sql() -> str:
    return " ".join(re.sub(r"--[^\n]*", "", _MIG.read_text()).split())


def test_creates_the_table_idempotently_without_a_foreign_key():
    sql = _sql()
    assert "CREATE TABLE IF NOT EXISTS member_instructions" in sql
    assert "user_id TEXT PRIMARY KEY," in sql  # no DEFAULT: a row names its member
    assert "REFERENCES" not in sql  # AUTH_ENABLED=false has no users table rows
    assert "enabled BOOLEAN NOT NULL DEFAULT TRUE" in sql
    for forbidden in ("DROP ", "ALTER TABLE", "DELETE FROM", "UPDATE "):
        assert forbidden not in sql  # additive: nothing that breaks an older image


def test_check_limits_match_the_python_constant():
    from models.member_instructions import MAX_CHARS

    sql = _sql()
    m = re.search(
        r"CHECK \( char_length\(about_you\) <= (\d+) AND char_length\(answer_style\) <= (\d+) \)",
        sql,
    )
    assert m, "CHECK must bound both columns"
    assert int(m.group(1)) == int(m.group(2)) == MAX_CHARS == 1000


def test_documents_its_rollback():
    assert "DROP TABLE IF EXISTS member_instructions" in _MIG.read_text()
