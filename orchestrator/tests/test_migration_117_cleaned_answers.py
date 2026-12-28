# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 117: the record of a cleaned answer and the health choice (LUM-1126).

The live half runs on a scratch database; it skips when no Postgres is reachable.
"""

from __future__ import annotations

import re

import pytest
from tests.test_migration_105_privacy_levels import _INIT
from tests.test_migration_105_privacy_levels import _MIG as _M105
from tests.test_migration_105_privacy_levels import _strip_comments
from tests.test_migration_105_privacy_levels import scratch  # noqa: F401 - fixture

pytest.importorskip("psycopg2")

_M117 = _M105.with_name("117-cleaned-answers.sql")


def test_a_fresh_install_has_the_same_health_column():
    column = "health_online BOOLEAN NOT NULL DEFAULT FALSE"
    for path in (_M117, _INIT):
        assert column in re.sub(r"\s+", " ", _strip_comments(path.read_text()))


def _run(conn, sql: str) -> list[tuple]:
    with conn.cursor() as cur:
        cur.execute(sql)
        return cur.fetchall() if cur.description else []


def test_upgrade_leaves_health_off_and_rollback_keeps_the_answers(scratch):  # noqa: F811
    _run(
        scratch,
        "CREATE TABLE web_messages (message_id INT, content TEXT, user_id TEXT, "
        "created_at TIMESTAMPTZ)",
    )
    _run(scratch, "INSERT INTO web_messages (message_id, content) VALUES (1, 'an answer')")
    _run(scratch, "INSERT INTO privacy_user_settings (user_id, restriction) VALUES ('a','inherit')")
    for _ in range(2):  # running it again changes nothing
        _run(scratch, _M117.read_text())
        assert _run(scratch, "SELECT health_online FROM privacy_user_settings") == [(False,)]
        assert _run(scratch, "SELECT content, cleaned FROM web_messages") == [("an answer", None)]
    comment = _M117.read_text().split("-- Rollback", 1)[1]
    lines = [m.group(1) for m in re.finditer(r"^--   (.*)$", comment, re.M)]
    _run(scratch, "\n".join(line for line in lines if "schema_migrations" not in line))
    assert _run(scratch, "SELECT message_id, content FROM web_messages") == [(1, "an answer")]
