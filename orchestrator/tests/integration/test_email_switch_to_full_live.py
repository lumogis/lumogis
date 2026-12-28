# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A new mailbox switched to full messages, with its row in a real Postgres."""

# ruff: noqa: F811  (fixtures imported from _fresh_db are used as test parameters)

from __future__ import annotations

from dataclasses import replace

from signals import feed_monitor as fm
from tests._fresh_db import fresh_db  # noqa: F401
from tests._fresh_db import superuser  # noqa: F401
from tests.integration.test_email_release_and_reply_to_live import store  # noqa: F401
from tests.test_email_receive_faults import _Mail
from tests.test_email_switch_to_full import _Dated

# The real ones: `_Mail` stands these in.
_DB = {
    name: getattr(fm, name)
    for name in (
        "_fetch_poll_cursor",
        "_persist_poll_cursor",
        "_fetch_import_row",
        "_record_connect_outcome",
        "_update_poll_timestamp",
    )
}


def test_mail_that_arrives_during_the_import_has_its_text(store, monkeypatch):
    sid = str(
        store.fetch_one(
            "INSERT INTO sources (user_id, name, source_type, url, extraction_method, "
            "import_scope, import_state) VALUES ('u1', 'mail', 'imap', "
            "'imap://imap.example.com:993/p', 'imap_full_ingest', 'last_7d', 'pending') "
            "RETURNING id",
        )["id"]
    )
    m = _Mail(monkeypatch, "imap_full_ingest", None)
    m.client = _Dated()
    m.source = replace(m.source, id=sid)
    for name, real in _DB.items():
        monkeypatch.setattr(fm, name, real)
    monkeypatch.setattr(fm, "_stored_as_hidden", lambda user_id, url, signal: True)
    text: dict[int, str] = {}

    def process(raw, user_id=None):
        m.stored.append(raw.url)
        text[fm._email_uid_from_url(raw.url)] = raw.raw_content.strip()

    monkeypatch.setattr(fm, "process_signal", process)

    def row():
        return store.fetch_one(
            "SELECT import_state, poll_cursor FROM sources WHERE id = %s", (sid,)
        )

    m.check()
    assert row() == {"import_state": "backfilling", "poll_cursor": "200:40"}
    m.client.arrive(41)
    m.check()
    assert row() == {"import_state": "done", "poll_cursor": "200:41"}
    assert (text[41], m.client.body_fetches) == ("text 41", [[41]])

    m.client.arrive(42)
    m.check()
    assert row()["poll_cursor"] == "200:42"
    assert [fm._email_uid_from_url(u) for u in m.stored] == list(range(36, 43))
    assert text[42] == "text 42"
