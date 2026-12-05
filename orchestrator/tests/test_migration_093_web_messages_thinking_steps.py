# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 093: ``web_messages.thinking`` and ``steps`` (LUM-1013, B26).

Static: reads the SQL, always runs. The live half (the CHECKs biting on a real table) is
``tests/integration/test_chat_thinking_live.py`` (I1); a regex cannot prove a constraint
works, only that the file says what the code's limits say.
"""

from __future__ import annotations

import re
from pathlib import Path

from models.api_v1 import STEPS_MAX
from models.api_v1 import THINKING_MAX_CHARS

_MIG = (
    Path(__file__).resolve().parent.parent.parent
    / "postgres"
    / "migrations"
    / "093-web-messages-thinking-steps.sql"
)


def _code(sql: str) -> str:
    return " ".join(re.sub(r"--[^\n]*", "", sql).split())


def test_the_migration_file_exists_and_is_idempotent():
    assert _MIG.is_file()
    sql = _code(_MIG.read_text())
    assert "ADD COLUMN IF NOT EXISTS thinking TEXT NULL" in sql
    assert "ADD COLUMN IF NOT EXISTS steps JSONB NULL" in sql
    # constraints have no IF NOT EXISTS in Postgres: each is guarded by a catalogue check
    assert sql.count("IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname =") == 2
    for forbidden in ("DROP ", "UPDATE ", "DELETE ", "ALTER COLUMN"):
        assert forbidden not in sql  # additive: an older image keeps working


def test_both_checks_are_named():
    sql = _code(_MIG.read_text())
    assert "ADD CONSTRAINT web_messages_thinking_len" in sql
    assert "ADD CONSTRAINT web_messages_steps_array" in sql


def test_check_numbers_equal_the_code_limits():
    """The recorder caps at THINKING_MAX_CHARS and appends "…", hence the + 1."""
    sql = _code(_MIG.read_text())
    m = re.search(r"char_length\(thinking\) <= (\d+)", sql)
    assert m and int(m.group(1)) == THINKING_MAX_CHARS + 1
    m = re.search(r"jsonb_array_length\(steps\) <= (\d+)", sql)
    assert m and int(m.group(1)) == STEPS_MAX
    assert "jsonb_typeof(steps) = 'array'" in sql


def test_the_migration_documents_its_rollback():
    text = _MIG.read_text()
    assert "Rollback" in text
    for needle in ("DROP COLUMN thinking", "DROP COLUMN steps", "DROP CONSTRAINT IF EXISTS"):
        assert needle in text
