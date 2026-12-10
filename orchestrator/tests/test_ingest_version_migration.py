# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-972 — migration 090 (DB-free content check, test_smtp_migration.py shape)."""

from __future__ import annotations

import inspect
import re
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parents[2] / "postgres" / "migrations"
FILE = MIGRATIONS / "090-file-index-ingest-version.sql"


def test_migration_090_exists_and_is_idempotent():
    sql = " ".join(FILE.read_text(encoding="utf-8").lower().split())
    assert (
        "alter table file_index add column if not exists ingest_version smallint not null default 1"
        in sql
    )
    assert "rollback" in sql  # the rollback note travels with the migration


def test_no_other_migration_uses_090():
    assert [p.name for p in MIGRATIONS.glob("090-*.sql")] == [FILE.name]


def test_pipeline_version_matches_what_the_migration_documents():
    from services import ingest

    text = FILE.read_text(encoding="utf-8")
    assert re.search(r"2 = structure-aware chunks", text)  # history: never edited
    assert ingest.INGEST_VERSION == 3
    # versions after 090 are documented beside the constant
    source = inspect.getsource(ingest)
    for v in range(1, ingest.INGEST_VERSION + 1):
        assert f"#   {v} = " in source, f"ingest version {v} is undocumented"
