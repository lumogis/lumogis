# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 105: three privacy levels (LUM-1092).

Static half reads the SQL text (always runs). The live half applies 105 to a
scratch database that holds ``043``'s original ``privacy_user_settings`` table and
skips, like the other migration regressions, when no Postgres is reachable.
"""

# ruff: noqa: E501  (SQL literals)

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parent.parent.parent
_MIG = _REPO / "postgres" / "migrations" / "105-privacy-levels.sql"
_M043 = _REPO / "postgres" / "migrations" / "043-privacy-mode.sql"
_INIT = _REPO / "postgres" / "init.sql"
_CONSTRAINT = "privacy_user_settings_restriction_check"


def _strip_comments(sql: str) -> str:
    return " ".join(re.sub(r"--[^\n]*", "", sql).split())


# ── static ───────────────────────────────────────────────────────────────────


def test_the_drop_is_name_independent_and_quoted():
    sql = _strip_comments(_MIG.read_text())
    assert "conrelid = 'privacy_user_settings'::regclass" in sql
    assert "contype = 'c'" in sql
    assert "format('ALTER TABLE privacy_user_settings DROP CONSTRAINT %I', c.conname)" in sql


def test_the_migration_adds_the_named_three_value_check_and_drops_the_lock():
    sql = _strip_comments(_MIG.read_text())
    assert (
        f"ADD CONSTRAINT {_CONSTRAINT} "
        "CHECK (restriction IN ('inherit', 'allow_lookups', 'local_only'))"
    ) in sql
    assert "DELETE FROM app_settings WHERE key = 'privacy_mode_locked'" in sql
    assert "UPDATE privacy_user_settings" not in sql  # comments (the rollback) are stripped


def test_init_sql_names_the_constraint():
    # Its values are pinned by the newest migration's test (116).
    init = _strip_comments(_INIT.read_text())
    assert f"CONSTRAINT {_CONSTRAINT} CHECK (restriction IN (" in init


# ── live ─────────────────────────────────────────────────────────────────────

psycopg2 = pytest.importorskip("psycopg2")


def _kwargs(dbname=None):
    return {
        "host": os.environ.get("POSTGRES_HOST", "postgres"),
        "port": int(os.environ.get("POSTGRES_PORT", "5432")),
        "user": os.environ.get("POSTGRES_USER", "lumogis"),
        "password": os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
        "dbname": dbname or os.environ.get("POSTGRES_DB", "lumogis"),
        "connect_timeout": 3,
    }


def _create_table_043() -> str:
    """043's ``CREATE TABLE`` (up to its first ';'): the old inline CHECK, named by Postgres."""
    text = _M043.read_text()
    start = text.index("CREATE TABLE IF NOT EXISTS privacy_user_settings")
    return text[start : text.index(";", start) + 1]


_APP_SETTINGS = """
CREATE TABLE app_settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
)"""


@pytest.fixture()
def scratch():
    try:
        admin = psycopg2.connect(**_kwargs())
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Postgres not reachable for the migration 105 test: {exc}")
    admin.autocommit = True
    name = f"t105_{uuid.uuid4().hex[:12]}"
    try:
        with admin.cursor() as cur:
            cur.execute(f'CREATE DATABASE "{name}"')
    except Exception as exc:  # noqa: BLE001
        admin.close()
        pytest.skip(f"cannot create a test database: {exc}")
    conn = psycopg2.connect(**_kwargs(name))
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(_APP_SETTINGS)
            cur.execute(_create_table_043())
        yield conn
    finally:
        conn.close()
        with admin.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()


def _apply(conn):
    with conn.cursor() as cur:
        cur.execute(_MIG.read_text())  # no parameters, as the runner does


def _checks(conn) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT conname FROM pg_constraint "
            "WHERE conrelid = 'privacy_user_settings'::regclass AND contype = 'c'"
        )
        return [r[0] for r in cur.fetchall()]


def _try_insert(conn, restriction: str):
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO privacy_user_settings (user_id, restriction) VALUES (%s, %s)",
            (f"u{uuid.uuid4().hex[:6]}", restriction),
        )


def test_the_old_install_names_its_constraint_as_the_migration_expects(scratch):
    assert _checks(scratch) == [_CONSTRAINT]
    with pytest.raises(psycopg2.errors.CheckViolation):
        _try_insert(scratch, "allow_lookups")


def test_apply_widens_the_check_and_removes_the_lock(scratch):
    with scratch.cursor() as cur:
        cur.execute(
            "INSERT INTO privacy_user_settings (user_id, restriction) VALUES ('a','inherit'),('b','local_only')"
        )
        cur.execute(
            "INSERT INTO app_settings (key, value) VALUES ('privacy_mode','local_only'),('privacy_mode_locked','true')"
        )
    _apply(scratch)
    assert _checks(scratch) == [_CONSTRAINT]
    _try_insert(scratch, "allow_lookups")
    for bad in ("allow_cloud", "bogus"):
        with pytest.raises(psycopg2.errors.CheckViolation):
            _try_insert(scratch, bad)
    with scratch.cursor() as cur:
        cur.execute(
            "SELECT user_id, restriction FROM privacy_user_settings WHERE user_id IN ('a','b') ORDER BY 1"
        )
        assert cur.fetchall() == [("a", "inherit"), ("b", "local_only")]
        cur.execute("SELECT key, value FROM app_settings ORDER BY key")
        assert cur.fetchall() == [("privacy_mode", "local_only")]
    _apply(scratch)  # idempotent
    assert _checks(scratch) == [_CONSTRAINT]


def test_a_renamed_old_constraint_is_still_dropped(scratch):
    with scratch.cursor() as cur:
        cur.execute(
            f"ALTER TABLE privacy_user_settings RENAME CONSTRAINT {_CONSTRAINT} TO privacy_restriction_legacy"
        )
    _apply(scratch)
    assert _checks(scratch) == [_CONSTRAINT]
    _try_insert(scratch, "allow_lookups")
