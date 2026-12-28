# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 116: a member may choose "Online AI, cleaned" (LUM-1125).

The live half runs 043's table, then 105, then 116 on a scratch database; it skips when no
Postgres is reachable, like the other migration regressions.
"""

from __future__ import annotations

import re

import pytest
from tests.test_migration_105_privacy_levels import _CONSTRAINT
from tests.test_migration_105_privacy_levels import _INIT
from tests.test_migration_105_privacy_levels import _MIG as _M105
from tests.test_migration_105_privacy_levels import _checks
from tests.test_migration_105_privacy_levels import _strip_comments
from tests.test_migration_105_privacy_levels import _try_insert
from tests.test_migration_105_privacy_levels import scratch  # noqa: F401 - fixture

psycopg2 = pytest.importorskip("psycopg2")

_M116 = _M105.with_name("116-cleaned-privacy-level.sql")
_VALUES = "CHECK (restriction IN ('inherit', 'allow_cleaned', 'allow_lookups', 'local_only'))"


def test_the_migration_and_init_sql_hold_the_same_four_values():
    assert f"ADD CONSTRAINT {_CONSTRAINT} {_VALUES}" in _strip_comments(_M116.read_text())
    assert f"CONSTRAINT {_CONSTRAINT} {_VALUES}" in _strip_comments(_INIT.read_text())


def test_the_migration_changes_no_stored_row():
    sql = _strip_comments(_M116.read_text()).upper()
    for verb in ("UPDATE ", "DELETE ", "INSERT "):
        assert verb not in sql


def _run(conn, sql: str) -> None:
    with conn.cursor() as cur:
        cur.execute(sql)


def _rows(conn) -> list[tuple]:
    with conn.cursor() as cur:
        cur.execute("SELECT user_id, restriction FROM privacy_user_settings ORDER BY 1")
        return cur.fetchall()


def _rollback_sql() -> str:
    """The rollback written in the migration's comment, minus the runner's own table."""
    comment = _M116.read_text().split("-- Rollback", 1)[1]
    lines = [m.group(1) for m in re.finditer(r"^--   (.*)$", comment, re.M)]
    return "\n".join(line for line in lines if "schema_migrations" not in line)


def test_upgrade_keeps_every_choice_and_rollback_never_loosens(scratch):  # noqa: F811
    _run(scratch, _M105.read_text())
    before = [("a", "inherit"), ("b", "allow_lookups"), ("c", "local_only")]
    _run(
        scratch,
        "INSERT INTO privacy_user_settings (user_id, restriction) VALUES "
        "('a','inherit'),('b','allow_lookups'),('c','local_only')",
    )
    _run(scratch, "INSERT INTO app_settings (key, value) VALUES ('privacy_mode','allow_cloud')")
    with pytest.raises(psycopg2.errors.CheckViolation):
        _try_insert(scratch, "allow_cleaned")

    for _ in range(2):  # running it again changes nothing
        _run(scratch, _M116.read_text())
        assert _checks(scratch) == [_CONSTRAINT]
        assert _rows(scratch) == before
    with pytest.raises(psycopg2.errors.CheckViolation):
        _try_insert(scratch, "allow_cloud")

    _run(
        scratch,
        "INSERT INTO privacy_user_settings (user_id, restriction) VALUES ('d','allow_cleaned')",
    )
    _run(scratch, "UPDATE app_settings SET value = 'allow_cleaned' WHERE key = 'privacy_mode'")
    _run(scratch, _rollback_sql())
    assert _rows(scratch) == [*before, ("d", "local_only")]
    with scratch.cursor() as cur:
        cur.execute("SELECT key, value FROM app_settings")
        assert cur.fetchall() == [("privacy_mode", "local_only")]
    with pytest.raises(psycopg2.errors.CheckViolation):
        _try_insert(scratch, "allow_cleaned")


def test_a_renamed_constraint_is_still_replaced(scratch):  # noqa: F811
    _run(scratch, _M105.read_text())
    _run(
        scratch,
        f"ALTER TABLE privacy_user_settings RENAME CONSTRAINT {_CONSTRAINT} TO something_else",
    )
    _run(scratch, _M116.read_text())
    assert _checks(scratch) == [_CONSTRAINT]
    _try_insert(scratch, "allow_cleaned")
