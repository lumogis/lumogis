# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Mail taken back with "Undo this cleanup" stays in the inbox while folder sorting is on.

The whole sequence through the real poll, clean-up and sorting code against a fully
migrated throwaway Postgres and a small IMAP server that, like a real one, gives a
moved message a new UID, so the next check reads it as new mail.
"""

# ruff: noqa: F811  (fixtures imported from _fresh_db are used as test parameters)

from __future__ import annotations

import uuid
from datetime import datetime
from datetime import timezone
from pathlib import Path
from types import SimpleNamespace

import db_migrations
import pytest
from adapters.email_imap_source import EmailImapSource
from adapters.postgres_store import PostgresStore
from auth import UserContext
from signals import feed_monitor as fm
from tests._fresh_db import _conn_kwargs
from tests._fresh_db import fresh_db  # noqa: F401 — fixture
from tests._fresh_db import superuser  # noqa: F401 — fixture

import config
from services import email_cleanup as ec
from services import email_credentials
from services import email_organize as eo
from services import signal_processor

_MIGRATIONS = Path(__file__).resolve().parent.parent.parent / "postgres" / "migrations"
_ME = "u1"


class _Server:
    def __init__(self):
        self.folders = {n: {"next": 1, "mail": {}} for n in ("INBOX", "Trash")}

    def add(self, folder, mid):
        box = self.folders[folder]
        box["mail"][box["next"]] = {"mid": mid, "flags": set()}
        box["next"] += 1

    def ids(self, folder):
        return sorted(m["mid"] for m in self.folders.get(folder, {"mail": {}})["mail"].values())


class _Client:
    def __init__(self, server):
        self.server, self.selected = server, None

    def _mail(self):
        return self.server.folders[self.selected]["mail"]

    def select_folder(self, name, readonly=False):
        self.selected = name
        return {
            b"UIDVALIDITY": 100,
            b"UIDNEXT": self.server.folders[name]["next"],
            b"MESSAGES": len(self._mail()),
            b"PERMANENTFLAGS": (b"\\*",),
        }

    def search(self, criteria):
        mail = self._mail()
        if criteria[0] == "HEADER":
            return [u for u, m in mail.items() if m["mid"] == criteria[2]]
        low, high = criteria[1].split(":")
        if high == "*":
            return [u for u in mail if u >= int(low)] or ([max(mail)] if mail else [])
        return [u for u in mail if int(low) <= u <= int(high)]

    def fetch(self, uids, keys):
        out = {}
        for uid in uids:
            if uid not in self._mail():
                continue
            headers = (
                f"Message-ID: {self._mail()[uid]['mid']}\r\nSubject: 50% off sale\r\n"
                "From: offers@shop.example\r\nPrecedence: bulk\r\n"
                "List-Unsubscribe: <mailto:u@shop.example>\r\n\r\n"
            ).encode()
            if "BODY.PEEK[]" in keys[0]:
                out[uid] = {b"BODY[]": headers + b"Half price today."}
            elif "(MESSAGE-ID)" in keys[0]:
                out[uid] = {b"BODY[HEADER.FIELDS (MESSAGE-ID)]": headers}
            else:
                out[uid] = {b"BODY[HEADER.FIELDS (SUBJECT)]": headers}
        return out

    def capabilities(self):
        return (b"MOVE", b"UIDPLUS")

    def move(self, uids, target):
        for uid in uids:
            self.server.add(target, self._mail().pop(uid)["mid"])

    def list_folders(self):
        flags = {"Trash": (b"\\Trash",)}
        return [(flags.get(n, ()), b"/", n) for n in self.server.folders]

    def folder_exists(self, name):
        return name in self.server.folders

    def create_folder(self, name):
        self.server.folders[name] = {"next": 1, "mail": {}}

    def logout(self):
        pass


@pytest.fixture
def ms(fresh_db, monkeypatch):
    kwargs = _conn_kwargs(fresh_db())
    monkeypatch.setenv("POSTGRES_DB", kwargs["dbname"])
    monkeypatch.setenv("LUMOGIS_MIGRATIONS_DIR", str(_MIGRATIONS))
    assert db_migrations.main([]) == 0
    store = PostgresStore(**{k: kwargs[k] for k in ("host", "port", "user", "password", "dbname")})
    monkeypatch.setattr(config, "get_metadata_store", lambda: store)
    return store


@pytest.mark.parametrize("mode", ["imap_metadata", "imap_full_ingest"])
def test_mail_an_undone_cleanup_put_back_is_not_sorted_again(ms, monkeypatch, mode):
    server = _Server()
    old = ["<a@x>", "<b@x>", "<c@x>"]
    for mid in old:
        server.add("INBOX", mid)
    monkeypatch.setenv("EMAIL_FULL_INGEST_ENABLED", "true")
    monkeypatch.setattr(
        email_credentials,
        "load_connection",
        lambda user_id, instance: SimpleNamespace(host="h", port=993),
    )
    monkeypatch.setattr(EmailImapSource, "_connect", lambda self, timeout=None: _Client(server))
    monkeypatch.setattr(EmailImapSource, "_connect_writeback", lambda self: _Client(server))
    monkeypatch.setattr(signal_processor, "_call_llm", lambda *a, **k: {})
    monkeypatch.setattr("services.ingest.ingest_external_document", lambda **kw: None)
    sid = str(uuid.uuid4())
    ms.execute(
        "INSERT INTO sources (id, user_id, name, source_type, url, extraction_method, "
        "poll_cursor, organize_folder_enabled, organize_folder_categories, organize_since) "
        "VALUES (%s, %s, 'Mail', 'imap', %s, %s, '100:3', TRUE, "
        "'[\"promotional_bulk\"]'::jsonb, %s)",
        (sid, _ME, f"imap://mail.example:993/{sid}", mode, datetime.now(timezone.utc)),
    )
    source = fm._row_to_source(ms.fetch_one("SELECT * FROM sources WHERE id::text = %s", (sid,)))

    def check(times=1):
        for _ in range(times):
            eo._opt_in_cache.clear()
            fm._poll_email_dispatch(source)

    def sorted_away():
        return [mid for f in server.folders if f == "Offers" for mid in server.ids(f)]

    job = ec.start_job(sid, _ME, None, None)["job_id"]
    check(3)
    ec.approve(job, _ME, sid, [{"category": "promotional_bulk", "move": True}], True)
    check(3)
    assert sorted(sorted_away()) == old

    ec.undo_job(job, _ME, sid, [])
    check(4)
    assert server.ids("INBOX") == old

    server.add("INBOX", "<new@x>")  # sorting itself is still on
    check(2)
    assert sorted_away() == ["<new@x>"]
    assert server.ids("INBOX") == old

    # Choosing "Also apply to existing mail" afterwards sorts them after all.
    from routes.signals import EmailOrganizeUpdate
    from routes.signals import set_email_organize

    set_email_organize(
        sid,
        EmailOrganizeUpdate(
            organize_folder=True,
            organize_folder_categories=["promotional_bulk"],
            apply_to_existing=True,
            acknowledge_external_consumer=True,
        ),
        UserContext(user_id=_ME, allows_shared=True),
    )
    check(2)
    assert server.ids("INBOX") == []
