# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A new mailbox switched to full messages gets the chosen period, not its whole inbox.

Real adapter and real poll loops; the IMAP client and the database are stood in for.
"""

from __future__ import annotations

from datetime import date
from datetime import timedelta

import pytest
from signals import feed_monitor as fm
from tests.test_email_poll_renumbered import _url
from tests.test_email_receive_faults import _Bodies
from tests.test_email_receive_faults import _Mail

import config

_READ_IMPORT_ROW = fm._fetch_import_row
_CONNECT_OUTCOME = fm._record_connect_outcome
_OLD, _RECENT = date.today() - timedelta(days=60), date.today() - timedelta(days=2)


class _Dated(_Bodies):
    """An inbox whose mails 1 to 35 are old and 36 to 40 from this week."""

    def __init__(self):
        super().__init__()
        self.uids = list(range(1, 41))
        self.dates = {u: _OLD if u <= 35 else _RECENT for u in self.uids}

    def search(self, criteria):
        if criteria[1].endswith(":*"):
            return super().search(criteria)
        low, high = (int(n) for n in criteria[1].split(":"))
        since = criteria[criteria.index("SINCE") + 1]
        return [u for u in self.uids if low <= u <= high and self.dates.get(u, _RECENT) >= since]


class _Switched:
    """A mailbox on full messages with the import columns of its ``sources`` row."""

    def __init__(self, monkeypatch, row, cursor, method="imap_full_ingest"):
        m = _Mail(monkeypatch, method, cursor)
        m.client, self.mail, self.row, self.text = _Dated(), m, row, {}

        def process(raw, user_id=None):
            m.stored.append(raw.url)
            self.text[fm._email_uid_from_url(raw.url)] = raw.raw_content.strip()

        def start(sid, *, since, max_uid, uidvalidity):
            row.update(
                import_state="backfilling",
                import_since=since,
                backfill_cursor=0,
                backfill_max_uid=max_uid,
                backfill_uidvalidity=uidvalidity,
            )

        monkeypatch.setattr(fm, "process_signal", process)
        monkeypatch.setattr(fm, "_stored_as_hidden", lambda user_id, url, signal: True)
        monkeypatch.setattr(fm, "_record_poll_health", lambda sid, ok, error_code=None: None)
        monkeypatch.setattr(fm, "_fetch_import_row", lambda sid: dict(row))
        monkeypatch.setattr(fm, "_set_import_state", lambda sid, s: row.update(import_state=s))
        monkeypatch.setattr(fm, "_start_backfill", start)
        monkeypatch.setattr(
            fm, "_persist_backfill_cursor", lambda sid, uid: row.update(backfill_cursor=uid)
        )


def _new(state):
    row = {"import_scope": "last_7d", "import_state": state}
    if state == "backfilling":
        row.update(
            import_since=date.today() - timedelta(days=7),
            backfill_cursor=0,
            backfill_max_uid=40,
            backfill_uidvalidity=200,
        )
    return row


@pytest.mark.parametrize("state, cursor", [("pending", None), ("backfilling", "200:40")])
def test_mail_that_arrives_during_the_import_has_its_text(monkeypatch, state, cursor):
    box = _Switched(monkeypatch, _new(state), cursor)
    m = box.mail

    m.check()
    assert m.stored == [_url(u) for u in range(36, 41)]
    m.client.arrive(41)  # while the import runs
    m.check()
    assert (box.row["import_state"], m.cursor) == ("done", "200:41")
    assert (box.text[41], m.client.body_fetches) == ("text 41", [[41]])

    m.client.arrive(42)
    m.check()
    assert m.stored == [_url(u) for u in range(36, 43)]
    assert (m.cursor, box.text[42]) == ("200:42", "text 42")


def _grow(client, last, first_recent):
    """Mails 1 to ``last``, those from ``first_recent`` on from this week."""
    client.uids, client.uidnext = list(range(1, last + 1)), last + 1
    client.dates = {u: _OLD if u < first_recent else _RECENT for u in client.uids}


def test_an_import_of_several_slices_leaves_new_mail_its_text(monkeypatch):
    box = _Switched(monkeypatch, _new("pending"), None)
    m = box.mail
    _grow(m.client, 485, first_recent=36)  # 450 mails in the period, 200 to a slice

    m.check()
    new = []
    for uid in range(486, 492):
        if box.row["import_state"] == "done":
            break
        m.client.arrive(uid)
        new.append(uid)
        m.check()

    assert box.row["import_state"] == "done"
    assert new == [486, 487, 488]
    assert sorted(m.stored) == sorted(_url(u) for u in range(36, 489))
    assert {u: box.text[u] for u in new} == {u: f"text {u}" for u in new}
    assert m.client.body_fetches == [[u] for u in new]


@pytest.mark.parametrize("importing", [False, True])
def test_text_that_cannot_be_read_shows_its_fault_at_once_and_keeps_it(monkeypatch, importing):
    box = _Switched(monkeypatch, _new("backfilling") if importing else {}, "200:40")
    m = box.mail
    health, while_handled = [], []
    process = fm.process_signal

    def spy(raw, user_id=None):
        while_handled.append(health[-1])
        process(raw, user_id=user_id)

    monkeypatch.setattr(fm, "process_signal", spy)
    # The real outcome record, so that the slice's good connection counts.
    monkeypatch.setattr(fm, "_record_connect_outcome", _CONNECT_OUTCOME)
    monkeypatch.setattr(
        fm,
        "_record_poll_health",
        lambda sid, ok, error_code=None: health.append(None if ok else error_code),
    )
    m.client.arrive(41)
    m.client.arrive(42)
    m.client.broken = {42}

    m.check()
    sliced = [_url(u) for u in range(36, 41)] if importing else []
    assert m.stored == [_url(41), *sliced]
    assert m.cursor == "200:41"  # 42 is held
    assert box.row.get("backfill_cursor") == (40 if importing else None)
    assert (while_handled[0], health[-1]) == ("network", "network")


def test_a_mailbox_left_with_its_position_in_old_mail_ends_its_import(monkeypatch):
    box = _Switched(monkeypatch, _new("pending"), "200:100")
    m = box.mail
    _grow(m.client, 500, first_recent=481)

    m.check()  # sets the import going: sender and subject
    assert m.client.body_fetches == []
    m.check()
    assert (box.row["import_state"], m.cursor) == ("done", "200:500")
    assert sorted(m.stored) == sorted(_url(u) for u in range(101, 501))
    assert {u for u, t in box.text.items() if t.startswith("text ")} == set(range(301, 481))


def test_without_an_import_the_full_way_is_taken_at_once(monkeypatch):
    box = _Switched(monkeypatch, {}, "200:40")
    box.mail.client.arrive(41)
    box.mail.check()
    assert box.text == {41: "text 41"}


@pytest.mark.parametrize("method", ["imap_full_ingest", "imap_metadata"])
def test_nothing_is_read_while_the_import_row_cannot_be_read(monkeypatch, method):
    box = _Switched(monkeypatch, {}, "200:40", method)
    m = box.mail
    m.client.arrive(41)

    def down():
        raise RuntimeError("database down")

    with monkeypatch.context() as broken:
        broken.setattr(fm, "_fetch_import_row", _READ_IMPORT_ROW)
        broken.setattr(config, "get_metadata_store", down)
        m.check()
    assert (m.stored, m.cursor, m.client.body_fetches) == ([], "200:40", [])

    m.check()
    assert (m.stored, m.cursor) == ([_url(41)], "200:41")
