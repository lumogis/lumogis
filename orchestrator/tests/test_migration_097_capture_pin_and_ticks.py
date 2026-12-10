# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 097: pinned notes and the tick-insensitive edit time. Static half.

The live half (replay on a real Postgres, the trigger's behaviour) is in
``tests/integration/test_capture_notes_search_live.py``.
"""

from __future__ import annotations

import re
from pathlib import Path

_MIG = (
    Path(__file__).resolve().parent.parent.parent
    / "postgres"
    / "migrations"
    / "097-capture-pin-and-ticks.sql"
)


def _sql() -> str:
    return " ".join(re.sub(r"--[^\n]*", "", _MIG.read_text()).split())


def test_M1_every_schema_change_is_idempotent():
    sql = _sql()
    assert "ALTER TABLE captures ADD COLUMN IF NOT EXISTS pinned_at TIMESTAMPTZ;" in sql
    assert sql.count("ADD COLUMN") == 1
    assert "CREATE INDEX IF NOT EXISTS captures_user_pinned_updated_idx" in sql
    assert re.findall(r"DROP \w+ IF EXISTS \w+", sql) == [
        "DROP TRIGGER IF EXISTS set_captures_updated_at"
    ]
    assert sql.count("DROP ") == 1
    assert "DELETE FROM" not in sql and "UPDATE captures" not in sql


def test_M2_the_trigger_keeps_096s_columns_and_ignores_ticks():
    when = re.search(r"CREATE TRIGGER set_captures_updated_at .*? WHEN \((.*)\) EXECUTE", _sql())
    assert when
    cond = when.group(1)
    for column in ("title", "url", "tags", "capture_type"):
        assert f"OLD.{column} IS DISTINCT FROM NEW.{column}" in cond
    tick = r"regexp_replace({}.text, '^- \[[xX]\]', '- [ ]', 'gn')"
    assert f"{tick.format('OLD')} IS DISTINCT FROM {tick.format('NEW')}" in cond


def test_M3_the_list_index_matches_the_list_order():
    assert "ON captures (user_id, (pinned_at IS NULL), updated_at DESC, id DESC);" in _sql()


def test_M4_header_documents_rollback():
    assert "-- Rollback" in _MIG.read_text()
