# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-968 — migration 100 (DB-free content check)."""

from __future__ import annotations

import re
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parents[2] / "postgres" / "migrations"
FILE = MIGRATIONS / "100-entity-graph-prune-pending.sql"


def _statements() -> list[str]:
    code = "\n".join(
        line
        for line in FILE.read_text(encoding="utf-8").splitlines()
        if not line.strip().startswith("--")
    )
    return [" ".join(s.lower().split()) for s in code.split(";") if s.strip()]


def test_migration_100_adds_one_idempotent_nullable_column():
    assert _statements() == [
        "alter table entities add column if not exists graph_prune_pending_at timestamptz"
    ]


def test_migration_100_has_a_rollback_line_and_no_data_statements():
    text = FILE.read_text(encoding="utf-8")
    assert "Rollback:" in text
    for stmt in _statements():
        assert not re.match(r"(drop|update|delete|insert)\b", stmt)


def test_no_other_migration_uses_100():
    assert [p.name for p in MIGRATIONS.glob("100-*.sql")] == [FILE.name]
