# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The mail server numbers the mailbox afresh: real IMAP adapter and real poll loop.

The fault lay between the two, so only the IMAP client and the database are stood in for.
"""

from __future__ import annotations

import pytest
from models.signals import SourceConfig
from signals import feed_monitor as fm

import config
from services import email_credentials

_READ_CURSOR = fm._fetch_poll_cursor


class _Client:
    """INBOX as the server shows it. ``late`` arrives between SELECT and SEARCH."""

    def __init__(self) -> None:
        self.uidvalidity, self.uidnext, self.uids = 200, 41, []
        self.late: int | None = None

    def arrive(self, uid: int) -> None:
        self.uids.append(uid)
        self.uidnext = max(self.uidnext or 0, uid + 1) if self.uidnext else self.uidnext

    def select_folder(self, folder, readonly=False):
        info = {b"UIDVALIDITY": self.uidvalidity}
        if self.uidnext:
            info[b"UIDNEXT"] = self.uidnext
        return info

    def search(self, criteria):
        if self.late is not None:
            self.arrive(self.late)
            self.late = None
        low = int(criteria[1].split(":", 1)[0])
        matches = [u for u in sorted(self.uids) if u >= low]
        # `n:*` collapses to the highest number when nothing is that high (RFC 3501).
        return matches or sorted(self.uids)[-1:]

    def fetch(self, uids, keys):
        from adapters import email_imap_source as eis

        return {
            u: {eis._HEADER_RESP_KEY: f"From: a@example.com\r\nSubject: m{u}\r\n\r\n".encode()}
            for u in uids
        }

    def logout(self):
        pass


class _Mail:
    """One mailbox polled by one of the two loops."""

    def __init__(self, monkeypatch, method, cursor):
        self.client, self.cursor, self.stored, self.broken = _Client(), cursor, [], set()
        conn = email_credentials.ImapConnection(
            host="imap.example.com",
            port=993,
            username="me@example.com",
            use_ssl=True,
            auth_type="app_password",
            password="app-pw",
        )
        monkeypatch.setattr(email_credentials, "load_connection", lambda user_id, *, instance: conn)
        monkeypatch.setattr("services.imap_transport.connect", lambda c, timeout=None: self.client)
        monkeypatch.setenv("EMAIL_FULL_INGEST_ENABLED", "true")
        monkeypatch.setattr(fm, "_fetch_poll_cursor", lambda sid: self.cursor)
        monkeypatch.setattr(fm, "_persist_poll_cursor", self._persist)
        monkeypatch.setattr(fm, "_fetch_import_row", lambda sid: {})
        monkeypatch.setattr(fm, "_record_connect_outcome", lambda sid, exc: None)
        monkeypatch.setattr(fm, "_update_poll_timestamp", lambda s: None)
        monkeypatch.setattr(fm, "mailbox_removed", lambda sid: False)
        monkeypatch.setattr(fm, "_is_duplicate", lambda url, user_id: url in self.stored)
        monkeypatch.setattr(fm, "_came_back", lambda source, adapter, raw: False)
        monkeypatch.setattr(fm, "process_signal", self._process)
        for tick in ("_run_organize_tick", "_run_cleanup_tick", "_run_label_ideas_tick"):
            monkeypatch.setattr(fm, tick, lambda s, **kw: None)
        self.source = SourceConfig(
            id="src-1",
            name="mail",
            source_type="imap",
            url="imap://imap.example.com:993/p",
            category="",
            active=True,
            poll_interval=900,
            extraction_method=method,
            css_selector_override=None,
            last_polled_at=None,
            last_signal_at=None,
            poll_cursor=cursor,
            user_id="u1",
        )

    def _persist(self, sid, cursor):
        self.cursor = cursor

    def _process(self, raw, user_id=None):
        if raw.url in self.broken:
            raise RuntimeError("database down")
        self.stored.append(raw.url)

    def check(self):
        fm._poll_email_dispatch(self.source)


def _url(uid):
    return f"imap://src-1/200/{uid}"


@pytest.fixture(params=["imap_metadata", "imap_full_ingest"])
def mail(request, monkeypatch):
    return lambda cursor: _Mail(monkeypatch, request.param, cursor)


def test_a_renumbered_mailbox_starts_at_the_newest_mail(mail):
    m = mail("100:5000")
    m.client.uids = [1, 40]
    m.check()
    assert (m.stored, m.cursor) == ([], "200:40")

    m.client.arrive(41)
    m.check()
    assert (m.stored, m.cursor) == ([_url(41)], "200:41")


def test_mail_that_arrives_during_the_first_check_comes_in_once(mail):
    m = mail("100:5000")
    m.client.uids = [40]
    m.client.late = 41
    m.check()
    m.check()
    assert (m.stored, m.cursor) == ([_url(41)], "200:41")


def test_a_position_already_above_the_mailbox_is_healed(mail):
    m = mail("200:5000")
    m.client.uids, m.client.uidnext = [41], 42
    m.check()
    assert m.cursor == "200:41"

    m.client.arrive(42)
    m.check()
    assert (m.stored, m.cursor) == ([_url(42)], "200:42")


def test_without_uidnext_the_position_is_kept(mail):
    m = mail("200:5000")
    m.client.uids, m.client.uidnext = [41], 0
    m.check()
    assert (m.stored, m.cursor) == ([], "200:5000")


def test_the_first_mail_that_fails_to_save_is_tried_again(mail):
    m = mail("100:5000")
    m.client.uids = [40]
    m.client.late = 41
    m.broken = {_url(41)}
    m.check()
    assert (m.stored, m.cursor) == ([], "200:40")

    m.broken = set()
    m.check()
    assert (m.stored, m.cursor) == ([_url(41)], "200:41")


def test_a_position_that_cannot_be_read_stops_the_check(mail, monkeypatch):
    m = mail("200:40")
    m.client.uids, m.client.uidnext = [1, 40, 41], 42
    with monkeypatch.context() as broken:

        def down():
            raise RuntimeError("database down")

        broken.setattr(fm, "_fetch_poll_cursor", _READ_CURSOR)
        broken.setattr(config, "get_metadata_store", down)
        m.check()
    assert (m.stored, m.cursor) == ([], "200:40")

    m.check()
    assert (m.stored, m.cursor) == ([_url(41)], "200:41")


def test_a_paperless_position_that_cannot_be_read_counts_as_none(monkeypatch):
    def down():
        raise RuntimeError("database down")

    monkeypatch.setattr(config, "get_metadata_store", down)
    assert fm._paperless_cursor("src-1") is None
