# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 087 shape (LUM-970): static SQL assertions, no database required."""

from __future__ import annotations

import pathlib
import re

from services import data_folders

_SQL = (
    pathlib.Path(__file__).resolve().parent.parent.parent
    / "postgres"
    / "migrations"
    / "087-data-folder-marks.sql"
).read_text()


def _statements(prefix: str) -> list[str]:
    return [ln for ln in _SQL.splitlines() if ln.strip().upper().startswith(prefix)]


def test_migration_is_additive_and_idempotent() -> None:
    assert len(_statements("CREATE TABLE IF NOT EXISTS")) == 1
    assert not _statements("ALTER TABLE") and not _statements("DROP TABLE")
    assert "Rollback:" in _SQL


def test_check_lists_exactly_the_folder_ids() -> None:
    body = re.search(r"CHECK \(folder_id IN \(([^)]*)\)\)", _SQL)
    assert body is not None
    ids = re.findall(r"'([a-z]+)'", body.group(1))
    assert tuple(ids) == data_folders.FOLDER_IDS


def test_marks_table_columns() -> None:
    for col in ("folder_id", "mark_id", "path", "marked_at", "reset_at"):
        assert col in _SQL
    assert "mark_id    UUID        NOT NULL" in _SQL
