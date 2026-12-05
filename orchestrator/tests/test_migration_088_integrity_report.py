# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 088 shape (LUM-970 Pass 2): static SQL assertions, no database required."""

from __future__ import annotations

import pathlib
import re

from services.integrity import KINDS

_SQL = (
    pathlib.Path(__file__).resolve().parent.parent.parent
    / "postgres"
    / "migrations"
    / "088-integrity-report.sql"
).read_text()


def _statements(prefix: str) -> list[str]:
    return [ln for ln in _SQL.splitlines() if ln.strip().upper().startswith(prefix)]


def test_migration_is_additive_and_idempotent_with_a_rollback_note() -> None:
    assert len(_statements("CREATE TABLE IF NOT EXISTS")) == 2
    assert len(_statements("CREATE INDEX IF NOT EXISTS")) == 4
    assert not _statements("ALTER TABLE") and not _statements("DROP TABLE")
    assert "Rollback:" in _SQL


def test_kind_check_lists_exactly_the_kinds() -> None:
    body = re.search(r"kind\s+TEXT\s+NOT NULL CHECK \(kind IN\s*\(([^)]*)\)\)", _SQL)
    assert body is not None
    assert tuple(re.findall(r"'([a-z_]+)'", body.group(1))) == KINDS


def test_findings_are_unique_per_kind_and_ref_and_runs_have_a_status_check() -> None:
    assert "UNIQUE (kind, ref)" in _SQL
    assert "'running','done','failed','interrupted'" in _SQL
    assert "ON DELETE SET NULL" in _SQL
