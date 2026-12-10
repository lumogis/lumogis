# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 098: "Learn from this note" state on captures. Static half.

The live half (replay on a real Postgres, the CHECK, the edit time) is in
``tests/integration/test_note_learn_live.py``.
"""

from __future__ import annotations

import re
from pathlib import Path

_MIG = (
    Path(__file__).resolve().parent.parent.parent
    / "postgres"
    / "migrations"
    / "098-capture-learn.sql"
)


def _sql() -> str:
    return " ".join(re.sub(r"--[^\n]*", "", _MIG.read_text()).split())


def test_M1_the_four_columns_with_their_types_are_added_idempotently():
    sql = _sql()
    for column, kind in (
        ("learned_at", "TIMESTAMPTZ"),
        ("learned_hash", "TEXT"),
        ("learn_state", "TEXT"),
        ("learn_job_id", "BIGINT"),
    ):
        assert re.search(rf"ADD COLUMN IF NOT EXISTS {column} +{kind};", sql), column
    assert sql.count("ADD COLUMN") == 4
    assert "DROP " not in sql and "DELETE FROM" not in sql and "UPDATE captures" not in sql


def test_M2_the_state_check_is_guarded_for_a_second_run():
    sql = _sql()
    assert (
        "ADD CONSTRAINT captures_learn_state_chk CHECK (learn_state IS NULL OR "
        "learn_state IN ('queued', 'learned', 'failed'));"
    ) in sql
    assert "EXCEPTION WHEN duplicate_object THEN NULL;" in sql


def test_M3_header_documents_rollback():
    header = _MIG.read_text()
    assert "-- Rollback" in header
    for column in ("learn_job_id", "learn_state", "learned_hash", "learned_at"):
        assert f"DROP COLUMN IF EXISTS {column}" in header
