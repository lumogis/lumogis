# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A scratch Postgres database for the facts tests (LUM-1222).

The chat schema of ``_chat_attachments_db`` plus migration 092 (member instructions), a
re-run of 148 (which adds the two switches once the table exists) and the ``users``
columns ``services.users`` reads. Not a fixture module.
"""

from __future__ import annotations

from contextlib import contextmanager

from tests._chat_attachments_db import _MIGRATIONS
from tests._chat_attachments_db import scratch_attachments_db

_USERS = """
ALTER TABLE users ADD COLUMN email TEXT NOT NULL DEFAULT '',
    ADD COLUMN password_hash TEXT NOT NULL DEFAULT '', ADD COLUMN role TEXT NOT NULL
    DEFAULT 'user', ADD COLUMN disabled BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), ADD COLUMN display_name TEXT;
"""


@contextmanager
def scratch_facts_db():
    with scratch_attachments_db() as store:
        for name in ("092-member-instructions.sql", "148-facts.sql"):
            store.execute((_MIGRATIONS / name).read_text())
        store.execute(_USERS)
        yield store


def add_members(store, **names: str | None) -> None:
    """``alice="Alice"``: the members, in place of whoever was there."""
    store.execute("TRUNCATE users, facts, fact_marks, member_instructions")
    for user_id, name in names.items():
        store.execute(
            "INSERT INTO users (id, email, display_name) VALUES (%s, %s, %s)",
            (user_id, f"{user_id}@example.org", name),
        )
