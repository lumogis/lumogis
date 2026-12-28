# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 128 against real Postgres: mails in the Library get their subject."""

# ruff: noqa: F811  (fixtures imported from _fresh_db are used as test parameters)

from __future__ import annotations

import uuid
from pathlib import Path

import db_migrations
import psycopg2
from tests._fresh_db import _conn_kwargs
from tests._fresh_db import fresh_db  # noqa: F401 — fixture
from tests._fresh_db import superuser  # noqa: F401 — fixture

_MIGRATIONS = Path(__file__).resolve().parent.parent.parent / "postgres" / "migrations"
_SQL = _MIGRATIONS / "128-mail-names-in-library.sql"


def test_migration_128_names_only_the_mails_it_may(fresh_db, monkeypatch):
    kwargs = _conn_kwargs(fresh_db())
    monkeypatch.setenv("POSTGRES_DB", kwargs["dbname"])
    monkeypatch.setenv("LUMOGIS_MIGRATIONS_DIR", str(_MIGRATIONS))
    assert db_migrations.main([]) == 0
    conn = psycopg2.connect(**kwargs)
    conn.autocommit = True
    cur = conn.cursor()

    sources: dict[str, str] = {}
    for user in ("u1", "u2"):
        sources[user] = str(uuid.uuid4())
        cur.execute(
            "INSERT INTO sources (id, user_id, name, source_type, url, extraction_method) "
            "VALUES (%s, %s, 'Mail', 'imap', 'imaps://mail.example', 'imap_full_ingest')",
            (sources[user], user),
        )

    expected: dict[tuple[str, str], str] = {}

    def add(key, *, user="u1", subject, kind="email", stored=None, hidden=False, after=None):
        """One document with its ledger row, its mail and its Library row."""
        external_id = f"100:{len(expected) + 1}"
        sid = sources[user]
        path = f"paperless://{sid}/documents/{external_id}"
        old = stored or f"Paperless document {external_id}"
        cur.execute(
            "INSERT INTO external_documents (user_id, source_id, external_kind, external_id, "
            "content_hash, logical_path) VALUES (%s, %s, %s, %s, 'h', %s)",
            (user, sid, kind, external_id, path),
        )
        if subject is not None:
            cur.execute(
                "INSERT INTO signals (signal_id, user_id, source_id, title, url, sender_hidden) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (
                    str(uuid.uuid4()),
                    user,
                    sid,
                    subject,
                    f"imap://{sid}/{external_id.replace(':', '/')}",
                    hidden,
                ),
            )
        cur.execute(
            "INSERT INTO file_index (file_path, file_hash, file_type, user_id, display_name, "
            "updated_at) VALUES (%s, 'h', '', %s, %s, '2026-01-01T00:00:00Z')",
            (path, user, old),
        )
        expected[(user, key)] = (path, after or old)

    add("named", subject="School trip", after="School trip")
    add("folded", subject=" a long\r\n folded\t one ", after="a long folded one")
    add("no subject", subject="(no subject)", after="(no subject)")
    add("empty", subject=" \r\n ")
    add("hidden", subject="Secret", hidden=True)
    add("encoded B", subject="=?utf-8?B?R3LDvMOfZQ==?=")
    add("encoded q", subject="Re: =?iso-8859-1?q?Caf=E9?=")
    add("named already", subject="Other", stored="School trip")
    add("paperless", subject="Not a mail", kind="paperless")
    add("no mail row", subject=None)
    # Another member's mailbox with the same numbers as the first row.
    other = sources["u2"]
    cur.execute(
        "INSERT INTO signals (signal_id, user_id, source_id, title, url) "
        "VALUES (%s, 'u2', %s, 'Theirs', %s)",
        (str(uuid.uuid4()), other, f"imap://{other}/100/1"),
    )
    cur.execute(
        "INSERT INTO external_documents (user_id, source_id, external_kind, external_id, "
        "content_hash, logical_path) VALUES ('u2', %s, 'email', '100:1', 'h', %s)",
        (other, f"paperless://{other}/documents/100:1"),
    )
    cur.execute(
        "INSERT INTO file_index (file_path, file_hash, file_type, user_id, display_name, "
        "updated_at) VALUES (%s, 'h', '', 'u2', 'Paperless document 100:1', "
        "'2026-01-01T00:00:00Z')",
        (f"paperless://{other}/documents/100:1",),
    )
    expected[("u2", "same numbers")] = (f"paperless://{other}/documents/100:1", "Theirs")

    for _ in range(2):  # the second run changes nothing
        cur.execute(_SQL.read_text(encoding="utf-8"))
        cur.execute("SELECT user_id, file_path, display_name FROM file_index")
        names = {(user, path): name for user, path, name in cur.fetchall()}
        for (user, key), (path, name) in expected.items():
            assert names[(user, path)] == name, key

    cur.execute("SELECT count(*) FROM file_index WHERE updated_at <> '2026-01-01T00:00:00Z'")
    assert cur.fetchone()[0] == 0
    conn.close()
