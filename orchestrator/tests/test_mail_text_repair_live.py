# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The repair of stored mail subjects and sender names, against real Postgres (LUM-1206)."""

# ruff: noqa: F811  (fixtures imported from _fresh_db are used as test parameters)

from __future__ import annotations

import base64
import json
import logging
import uuid
from pathlib import Path

import db_migrations
import pytest
from adapters.postgres_store import PostgresStore
from auth import UserContext
from tests._fresh_db import _conn_kwargs
from tests._fresh_db import fresh_db  # noqa: F401 — fixture
from tests._fresh_db import superuser  # noqa: F401 — fixture

import config
from services import email_search
from services import mail_text_repair

_MIGRATIONS = Path(__file__).resolve().parent.parent.parent / "postgres" / "migrations"
_OLD = "2026-01-01T00:00:00+00:00"


def _b(text: str) -> str:
    return f"=?utf-8?b?{base64.b64encode(text.encode()).decode()}?="


SUBJECT = "Grüße vom Ruderclub 🚣"
SENDER = "Jürgen Müller"
CODED = _b(SUBJECT)
# What the model made of the encoded subject: the start of its base64 text.
JUNK = CODED.split("?")[3][:8] + "…"


@pytest.fixture
def ms(fresh_db, monkeypatch):
    kwargs = _conn_kwargs(fresh_db())
    monkeypatch.setenv("POSTGRES_DB", kwargs["dbname"])
    monkeypatch.setenv("LUMOGIS_MIGRATIONS_DIR", str(_MIGRATIONS))
    assert db_migrations.main([]) == 0
    store = PostgresStore(**{k: kwargs[k] for k in ("host", "port", "user", "password", "dbname")})
    monkeypatch.setattr(config, "get_metadata_store", lambda: store)
    yield store
    store.close()


class _Mailboxes:
    def __init__(self, ms):
        self.ms, self.ids, self.uid = ms, {}, 0

    def of(self, user: str) -> str:
        if user not in self.ids:
            self.ids[user] = str(uuid.uuid4())
            self.ms.execute(
                "INSERT INTO sources (id, user_id, name, source_type, url, extraction_method) "
                "VALUES (%s, %s, 'Mail', 'imap', 'imaps://mail.example', 'imap_full_ingest')",
                (self.ids[user], user),
            )
        return self.ids[user]

    def add(
        self,
        *,
        user="u1",
        title=CODED,
        sender="",
        summary=None,
        entities=(),
        topics=(),
        hidden=False,
        library=True,
        url=None,
        published_from=None,
        scope="personal",
    ) -> dict:
        """One stored mail, with its Library row."""
        self.uid += 1
        sid, external = self.of(user), f"100:{self.uid}"
        signal_id = str(uuid.uuid4())
        self.ms.execute(
            "INSERT INTO signals (signal_id, user_id, source_id, title, url, content_summary, "
            "entities, topics, from_display, sender_hidden, category, extra_labels, notified, "
            "scope, published_from) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, "
            "%s, 'admin', '{school}', TRUE, %s, %s)",
            (
                signal_id,
                user,
                sid,
                title,
                url or f"imap://{sid}/100/{self.uid}",
                title[:500] if summary is None else summary,
                json.dumps(list(entities)),
                json.dumps(list(topics)),
                sender,
                hidden,
                scope,
                published_from,
            ),
        )
        path = f"paperless://{sid}/documents/{external}"
        if library:
            name = f"Paperless document {external}" if library is True else library
            self.ms.execute(
                "INSERT INTO external_documents (user_id, source_id, external_kind, external_id, "
                "content_hash, logical_path) VALUES (%s, %s, 'email', %s, 'h', %s)",
                (user, sid, external, path),
            )
            self.ms.execute(
                "INSERT INTO file_index (file_path, file_hash, file_type, user_id, display_name, "
                "updated_at) VALUES (%s, 'h', '', %s, %s, %s)",
                (path, user, name, _OLD),
            )
        return {"id": signal_id, "path": path, "external": external, "source": sid}


def _row(ms, mail: dict) -> dict:
    return ms.fetch_one("SELECT * FROM signals WHERE signal_id = %s::uuid", (mail["id"],))


def _name(ms, mail: dict) -> str:
    return ms.fetch_one(
        "SELECT display_name FROM file_index WHERE file_path = %s", (mail["path"],)
    )["display_name"]


def _everything(ms) -> list:
    return [
        ms.fetch_all(f"SELECT * FROM {table} ORDER BY 1")
        for table in ("signals", "file_index", "email_unsubscribe_target")
    ]


def test_stored_mail_is_repaired_once(ms, monkeypatch, caplog):
    monkeypatch.setattr(mail_text_repair, "_BLOCK", 2)
    caplog.set_level(logging.INFO)
    box = _Mailboxes(ms)
    entry = lambda name: {"name": name, "type": "ORG"}  # noqa: E731

    main = box.add(
        sender=_b(SENDER),
        entities=[entry(JUNK), entry("Ruderclub"), entry("Bootshaus")],
        topics=[JUNK.lower(), "rowing"],
    )
    written = box.add(summary="An invitation to row.")
    quoting = box.add(summary=f"A mail titled {CODED}.")
    windows = box.add(
        title="=?Windows-1252?Q?Gr=FC=DFe?=",
        entities=[entry("Windows")],
    )
    hidden = box.add(hidden=True)
    chosen = box.add(library="My own name")
    other = box.add(user="u2", title=_b("Müll"))
    shared = box.add(published_from=main["id"], scope="shared", library=False)
    feed = box.add(url="https://example.com/feed/1", library=False)
    undecodable = box.add(title="=?no-such-charset?q?=FF?=")
    junk = box.add(title="=?utf-8?B?!!!!?=")
    for user in ("u1", "u2"):
        ms.execute(
            "INSERT INTO email_unsubscribe_target (user_id, source_id, from_addr, from_display) "
            "VALUES (%s, %s, 'j@example.com', %s)",
            (user, box.of(user), _b(SENDER)),
        )
    untouched = {m["id"]: _row(ms, m) for m in (feed, undecodable, junk)}

    counts = mail_text_repair.repair_stored_mail_text()

    assert counts == {"mails": 8, "library_names": 5, "subscriptions": 2, "failed": 0}
    row = _row(ms, main)
    assert (row["title"], row["from_display"], row["content_summary"]) == (SUBJECT, SENDER, SUBJECT)
    assert [e["name"] for e in row["entities"]] == ["Ruderclub", "Bootshaus"]
    assert row["topics"] == ["rowing"]
    assert (row["category"], row["extra_labels"], row["notified"]) == ("admin", ["school"], True)
    assert _row(ms, written)["content_summary"] == "An invitation to row."
    assert _row(ms, quoting)["content_summary"] == f"A mail titled {SUBJECT}."
    assert _row(ms, windows)["entities"] == [entry("Windows")]
    assert _row(ms, windows)["title"] == "Grüße"
    assert _row(ms, hidden)["title"] == _row(ms, shared)["title"] == SUBJECT
    assert _row(ms, other)["title"] == "Müll"
    assert {m["id"]: _row(ms, m) for m in (feed, undecodable, junk)} == untouched

    assert _name(ms, main) == SUBJECT
    assert _name(ms, other) == "Müll"
    assert _name(ms, hidden) == f"Paperless document {hidden['external']}"
    assert _name(ms, chosen) == "My own name"
    stamps = ms.fetch_all("SELECT DISTINCT updated_at FROM file_index")
    assert [s["updated_at"].isoformat() for s in stamps] == [_OLD]
    names = ms.fetch_all("SELECT from_display FROM email_unsubscribe_target")
    assert [n["from_display"] for n in names] == [SENDER, SENDER]

    before = _everything(ms)
    again = mail_text_repair.repair_stored_mail_text()
    assert again == {"mails": 0, "library_names": 0, "subscriptions": 0, "failed": 0}
    assert _everything(ms) == before

    for secret in ("Grüße", "Müller", "Müll", "j@example.com", "=?"):
        assert secret not in caplog.text


def test_an_entry_that_the_readable_subject_holds_is_kept(ms):
    ruderclub = {"name": "Ruderclub", "type": "ORG"}
    mail = _Mailboxes(ms).add(
        title="=?utf-8?Q?Gr=C3=BC=C3=9Fe_vom_Ruderclub?=",
        entities=[ruderclub],
        topics=["Ruderclub"],
    )

    mail_text_repair.repair_stored_mail_text()

    row = _row(ms, mail)
    assert row["title"] == "Grüße vom Ruderclub"
    assert (row["entities"], row["topics"]) == ([ruderclub], ["Ruderclub"])


def test_a_short_word_found_in_the_base64_by_chance_is_kept(ms):
    box = _Mailboxes(ms)
    chance = box.add(title="=?utf-8?B?RENTIEdyw7zDn2U=?=", topics=["rent"])
    coded = box.add(title=_b("Grüße"), topics=["R3LDvMOf…"])

    mail_text_repair.repair_stored_mail_text()

    assert (_row(ms, chance)["title"], _row(ms, chance)["topics"]) == ("DCS Grüße", ["rent"])
    assert _row(ms, coded)["topics"] == []


def test_a_shared_copy_of_a_mail_names_nothing_in_the_library(ms):
    # Only the copy still looks encoded; the Library row of its url is the owner's.
    box = _Mailboxes(ms)
    original = box.add(title=SUBJECT, library=False)
    copy = box.add(published_from=original["id"], scope="shared")

    counts = mail_text_repair.repair_stored_mail_text()

    assert (counts["mails"], counts["library_names"]) == (1, 0)
    assert _row(ms, copy)["title"] == SUBJECT
    assert _name(ms, copy) == f"Paperless document {copy['external']}"


def test_a_shared_library_row_keeps_its_name(ms):
    mail = _Mailboxes(ms).add()
    old = f"Paperless document {mail['external']}"
    ms.execute(
        "INSERT INTO file_index (file_path, file_hash, file_type, user_id, display_name, "
        "scope, published_from) SELECT file_path, file_hash, file_type, user_id, display_name, "
        "'shared', id FROM file_index WHERE file_path = %s",
        (mail["path"],),
    )

    mail_text_repair.repair_stored_mail_text()

    rows = ms.fetch_all("SELECT scope, display_name FROM file_index ORDER BY scope")
    assert [(r["scope"], r["display_name"]) for r in rows] == [
        ("personal", SUBJECT),
        ("shared", old),
    ]


def test_a_twice_encoded_subject_is_repaired_in_one_start(ms):
    mail = _Mailboxes(ms).add(title=_b(_b(SUBJECT)))

    assert mail_text_repair.repair_stored_mail_text()["mails"] == 1
    assert _row(ms, mail)["title"] == _name(ms, mail) == SUBJECT
    assert mail_text_repair.repair_stored_mail_text()["mails"] == 0


def test_a_row_that_always_fails_does_not_stop_the_others(ms, monkeypatch, caplog):
    monkeypatch.setattr(mail_text_repair, "_BLOCK", 2)
    box = _Mailboxes(ms)
    mails = [box.add(title=_b(f"Grüße {n}")) for n in range(5)]
    bad = sorted(mails, key=lambda m: m["id"])[0]
    # The database refuses this one row, after the statement has started.
    ms.execute(
        f"ALTER TABLE signals ADD CONSTRAINT refuse CHECK (signal_id <> '{bad['id']}' "
        "OR title LIKE '=?%%')"
    )

    counts = mail_text_repair.repair_stored_mail_text()

    assert (counts["mails"], counts["failed"]) == (4, 1)
    assert all(_row(ms, m)["title"].startswith("Grüße") for m in mails if m is not bad)
    assert _row(ms, bad)["title"].startswith("=?")
    assert "Grüße" not in caplog.text


def test_a_row_changed_meanwhile_is_left_alone(ms, monkeypatch):
    mail = _Mailboxes(ms).add()
    real = ms.transaction

    def changed_first():
        ms.execute("UPDATE signals SET title = 'Newer' WHERE signal_id = %s::uuid", (mail["id"],))
        return real()

    monkeypatch.setattr(ms, "transaction", changed_first)

    assert mail_text_repair.repair_stored_mail_text()["mails"] == 0
    assert _row(ms, mail)["title"] == "Newer"
    assert _name(ms, mail) == f"Paperless document {mail['external']}"


def test_search_finds_a_repaired_mail(ms):
    # A summary without the words, so only the subject and the sender name hold them.
    mail = _Mailboxes(ms).add(sender=_b(SENDER), summary="An invitation to row.", library=False)
    user = UserContext(user_id="u1", allows_shared=True)

    def found(q):
        hits = email_search.search_email(user, q, fields="all", source_id=None, limit=10)["hits"]
        return [str(h["signal_id"]) for h in hits]

    assert found("Grüße") == found("Müller") == []
    mail_text_repair.repair_stored_mail_text()
    assert found("Grüße") == found("Müller") == [mail["id"]]
