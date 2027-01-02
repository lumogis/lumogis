# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A mail whose text could not be filed for document search: real Postgres, real storing.

The IMAP client, the models and the vector store are stood in for.
"""

# ruff: noqa: F811  (fixtures imported from _fresh_db are used as test parameters)

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest
from adapters.email_imap_source import EmailImapSource
from signals import feed_monitor as fm
from tests._fresh_db import fresh_db  # noqa: F401
from tests._fresh_db import superuser  # noqa: F401
from tests.conftest import MockEmbedder
from tests.conftest import MockVectorStore
from tests.integration.test_email_release_and_reply_to_live import store  # noqa: F401
from tests.test_email_receive_faults import _Bodies
from tests.test_email_receive_faults import _Mail

import config
from services import email_organize
from services import email_sender_rules
from services import email_sorter
from services import external_consumer_guard
from services import ingest
from services import mail_filing
from services import signal_processor

# The real ones: `_Mail` stands these in.
_REAL = {
    name: getattr(fm, name)
    for name in (
        "_fetch_poll_cursor",
        "_persist_poll_cursor",
        "_fetch_import_row",
        "_record_connect_outcome",
        "_update_poll_timestamp",
        "_is_duplicate",
        "_came_back",
        "mailbox_removed",
        "process_signal",
    )
}


class _Vectors(MockVectorStore):
    """Refuses document writes: the next ``failing`` ones, and every one of the mails in
    ``broken``. A mail in ``half`` gets its first passage written only. Its errors
    repeat the text, as a real client's can."""

    failing = 0

    def __init__(self):
        super().__init__()
        self.broken: set[int] = set()
        self.tried: list[int] = []
        self.half: set[int] = set()

    def upsert(self, collection, id, vector, payload):
        if collection == "documents":
            uid = int(payload["file_path"].rsplit(":", 1)[1])
            self.tried.append(uid)
            second = uid in self.half and payload["chunk_index"] > 0
            if self.failing or uid in self.broken or second:
                self.failing = max(0, self.failing - 1)
                raise ConnectionError(f"could not write {payload['text']}")
        super().upsert(collection, id, vector, payload)


class _Box:
    def __init__(self, store, monkeypatch, user_id="u1"):
        self.store = store
        self.sid = str(
            store.fetch_one(
                "INSERT INTO sources (user_id, name, source_type, url, extraction_method, "
                "import_state, poll_cursor) VALUES (%s, 'mail', 'imap', "
                "'imap://imap.example.com:993/p', 'imap_full_ingest', 'done', '200:40') "
                "RETURNING id",
                (user_id,),
            )["id"]
        )
        m = self.mail = _Mail(monkeypatch, "imap_full_ingest", "200:40")
        self.client = m.client = _Bodies()
        m.source = replace(m.source, id=self.sid, user_id=user_id)
        for name, real in _REAL.items():
            monkeypatch.setattr(fm, name, real)
        self.vectors = _Vectors()
        monkeypatch.setattr(config, "get_vector_store", lambda: self.vectors)
        monkeypatch.setattr(config, "get_embedder", lambda: MockEmbedder())

    def arrive(self, *uids):
        for uid in uids:
            self.client.arrive(uid)

    def check(self):
        self.mail.check()

    def cursor(self):
        return self.store.fetch_one("SELECT poll_cursor FROM sources WHERE id = %s", (self.sid,))[
            "poll_cursor"
        ]

    def filed(self) -> list[int]:
        """The mails whose text document search holds."""
        return sorted(
            {
                int(p["payload"]["file_path"].rsplit(":", 1)[1])
                for p in self.vectors._collections.get("documents", [])
                if p["payload"]["file_path"].startswith(f"paperless://{self.sid}/")
            }
        )

    def name(self, uid) -> str:
        """The mail's name in the Library."""
        return self.store.fetch_one(
            "SELECT display_name FROM file_index WHERE file_path = %s",
            (f"paperless://{self.sid}/documents/200:{uid}",),
        )["display_name"]

    def rows(self) -> dict[int, str]:
        """``external_documents``: the mail's number and whether it still waits."""
        return {
            int(r["external_id"].split(":")[1]): (
                "waiting" if r["content_hash"].startswith("waiting:") else r["content_hash"]
            )
            for r in self.store.fetch_all(
                "SELECT external_id, content_hash FROM external_documents WHERE source_id = %s",
                (self.sid,),
            )
        }


@pytest.fixture
def quiet(monkeypatch):
    """No model answers, nothing is notified."""
    monkeypatch.setattr(signal_processor.hooks, "fire_background", lambda *a, **k: None)
    monkeypatch.setattr(signal_processor, "_email_llm_data", lambda *a, **k: {})
    monkeypatch.setattr(signal_processor, "_call_llm", lambda *a, **k: {})
    monkeypatch.setattr(signal_processor, "_input_budget", lambda *a: 1000)
    monkeypatch.setattr(email_sorter, "_ask_model", lambda *a, **k: None)
    monkeypatch.setattr(external_consumer_guard, "has_external_consumer", lambda uid: False)
    monkeypatch.setattr("services.entities.extract_entities", lambda *a, **k: [])


@pytest.fixture
def box(store, quiet, monkeypatch):
    return _Box(store, monkeypatch)


def test_a_mail_that_could_not_be_filed_is_filed_at_the_next_check(box):
    box.arrive(41)
    box.vectors.failing = 1
    box.check()
    assert (box.filed(), box.cursor()) == ([], "200:40")

    box.check()
    assert box.filed() == [41]
    assert box.cursor() == "200:41"
    assert box.rows()[41] not in ("", "waiting")
    assert box.name(41) == "m41"


def _fail_once(box, *uids):
    box.arrive(*(uids or (41,)))
    box.vectors.failing = 1
    box.check()
    assert box.filed() == []


def test_a_mail_that_left_the_inbox_meanwhile_is_still_filed(box):
    _fail_once(box)
    box.client.uids.remove(41)
    box.check()
    assert box.filed() == [41]


def test_waiting_mail_is_filed_while_the_server_is_down(box, monkeypatch):
    _fail_once(box)

    def down(criteria):
        raise OSError("connection reset")

    monkeypatch.setattr(box.client, "search", down)
    box.check()
    assert box.filed() == [41]


def test_a_failed_hidden_lookup_ends_the_loop_not_the_check(box, monkeypatch):
    swept: list[str] = []
    monkeypatch.setattr(fm, "_run_organize_tick", lambda s: swept.append(s.id))
    real = fm._stored_as_hidden

    def fail(*a):
        raise ConnectionError("database down")

    monkeypatch.setattr(fm, "_stored_as_hidden", fail)
    box.arrive(41)
    box.check()
    assert (box.filed(), box.cursor(), swept) == ([], "200:40", [box.sid])
    assert box.rows() == {41: "waiting"}

    monkeypatch.setattr(fm, "_stored_as_hidden", real)
    box.check()
    assert (box.filed(), box.cursor()) == ([41], "200:41")


def test_a_hidden_senders_mail_leaves_no_row(box):
    email_sender_rules.set_rule("u1", box.sid, "a@example.com")
    box.arrive(41)
    box.check()
    box.check()
    assert (box.filed(), box.rows(), box.cursor()) == ([], {}, "200:41")


@pytest.mark.parametrize("how", ["sender", "mail"])
def test_a_mail_hidden_after_the_failure_is_not_filed(box, how):
    _fail_once(box)
    if how == "sender":  # a rule leaves the mail that is there unmarked
        email_sender_rules.set_rule("u1", box.sid, "a@example.com")
    else:
        box.store.execute("UPDATE signals SET sender_hidden = TRUE")
    box.vectors.tried.clear()
    box.check()
    box.check()
    assert (box.filed(), box.vectors.tried, box.cursor()) == ([], [], "200:41")


def test_a_mail_that_always_fails_holds_up_no_other(box):
    box.vectors.broken = {41, 42}
    box.arrive(41, 42, 43)
    box.check()
    box.check()  # 42 is new and fails too
    assert (box.filed(), box.cursor()) == ([], "200:41")

    box.vectors.broken = {41}
    box.check()
    assert (box.filed(), box.cursor()) == ([42, 43], "200:43")
    assert box.rows()[41] == "waiting"


def test_a_check_gives_up_after_three_failures_and_starts_with_the_others_next(box):
    box.vectors.broken = {41, 42, 43, 44}
    box.arrive(41, 42, 43, 44)
    for _ in range(4):
        box.check()
    assert box.cursor() == "200:43"

    box.vectors.tried.clear()
    box.check()
    assert box.vectors.tried == [41, 42, 43]
    box.vectors.tried.clear()
    box.check()
    assert box.vectors.tried == [44, 41, 42]


def test_a_mail_whose_mark_cannot_be_written_is_not_saved(box, monkeypatch):
    real = box.store.execute

    def execute(q, params=None):
        if q.startswith("INSERT INTO external_documents") and "waiting:" in params:
            raise ConnectionError("database down")
        return real(q, params)

    monkeypatch.setattr(box.store, "execute", execute)
    box.arrive(41, 42)
    box.check()
    assert box.store.fetch_all("SELECT url FROM signals") == []
    assert (box.filed(), box.cursor()) == ([], "200:40")

    monkeypatch.setattr(box.store, "execute", real)
    box.check()
    assert (box.filed(), box.cursor()) == ([41, 42], "200:42")


@pytest.mark.parametrize(
    "change",
    ["created_at = NOW() - INTERVAL '8 days'", "purged_at = NOW()"],
    ids=["older_than_seven_days", "deleted_by_the_member"],
)
def test_a_mail_that_is_no_longer_due_is_not_filed(box, change):
    _fail_once(box)
    box.store.execute(f"UPDATE external_documents SET {change}")
    box.vectors.tried.clear()
    box.check()
    assert (box.filed(), box.vectors.tried) == ([], [])


def test_filing_waiting_mail_leaves_the_position(box):
    _fail_once(box)
    mail_filing.file_waiting("u1", box.sid, fm._mail_name)
    assert (box.filed(), box.cursor()) == ([41], "200:40")


@pytest.mark.parametrize("fails_first", [False, True], ids=["on_arrival", "when_tried_again"])
def test_partly_blocked_text_is_not_tried_again(box, monkeypatch, fails_first):
    real, read = ingest.sanitise_at_ingest, []

    def block(text, **kwargs):
        outcome = real(text, **kwargs)
        if "text 41" in text:
            read.append(text)
            outcome = {**outcome, "blocked_high": True}
        return outcome

    if fails_first:
        _fail_once(box)
    else:
        box.arrive(41)
    monkeypatch.setattr(ingest, "sanitise_at_ingest", block)
    for _ in range(3):
        box.check()
    assert (len(read), box.rows(), box.cursor()) == (1, {41: ""}, "200:41")


def _waiting_elsewhere(store, user_id):
    """A mail that waits in another mailbox."""
    sid = str(
        store.fetch_one(
            "INSERT INTO sources (user_id, name, source_type, url) "
            "VALUES (%s, 'other', 'imap', 'imap://imap.example.com:993/o') RETURNING id",
            (user_id,),
        )["id"]
    )
    adapter = EmailImapSource.__new__(EmailImapSource)
    adapter.source = SimpleNamespace(id=sid, user_id=user_id)
    raw = adapter._build_signal(41, 200, {"From": "b@example.com", "Subject": "theirs"})
    raw.raw_content = "their text"
    mail_filing.mark_waiting(user_id, sid, "200:41", raw.signal_id)
    fm.process_signal(raw, user_id=user_id)
    return sid


def test_other_mailboxes_and_members_are_left_alone(box):
    _fail_once(box)
    others = [_waiting_elsewhere(box.store, user) for user in ("u1", "u2")]
    before = "SELECT * FROM external_documents WHERE source_id = ANY(%s::uuid[]) ORDER BY id"
    rows = box.store.fetch_all(before, (others,))
    box.vectors.tried.clear()

    box.check()
    assert box.vectors.tried == [41]
    assert box.filed() == [41]
    assert box.store.fetch_all(before, (others,)) == rows


def test_nothing_personal_is_logged(box, caplog):
    caplog.set_level("DEBUG")
    box.vectors.broken = {41}
    box.arrive(41)
    box.check()
    box.check()
    assert "email_ingest_failed" in caplog.text and "email_refile_failed" in caplog.text
    for personal in ("text 41", "m41", "a@example.com"):
        assert personal not in caplog.text


class _Ids(_Bodies):
    """Every mail has a Message-ID, the same one; no other folder holds anything."""

    def fetch(self, uids, keys):
        data = super().fetch(uids, keys)
        if keys != ["BODY.PEEK[]"]:
            for mail in data.values():
                for key, block in mail.items():
                    mail[key] = block.replace(b"\r\n\r\n", b"\r\nMessage-ID: <1@x>\r\n\r\n")
        return data

    def folder_exists(self, folder):
        return False


def _url(box, uid):
    return f"imap://{box.sid}/200/{uid}"


def test_a_waiting_mail_that_comes_back_under_a_new_number_is_filed_once(box):
    box.client = box.mail.client = _Ids()
    box.vectors.broken = {41}
    box.arrive(41)
    box.check()
    box.store.execute(
        "INSERT INTO email_organize_log (user_id, source_id, signal_url, op, target, "
        "reverse_token) VALUES ('u1', %s, %s, 'move', 'Kept', '{}'::jsonb)",
        (box.sid, _url(box, 41)),
    )
    box.client.uids.remove(41)
    box.arrive(42)
    box.check()
    assert box.store.fetch_all("SELECT url FROM signals") == [{"url": _url(box, 42)}]

    box.vectors.broken = set()
    box.vectors.tried.clear()
    box.check()
    box.check()
    assert (box.filed(), box.vectors.tried, box.cursor()) == ([41], [41], "200:42")
    assert box.rows()[41] not in ("", "waiting")


def test_a_waiting_mail_is_filed_after_it_is_rekeyed(box):
    _fail_once(box)
    email_organize.rekey(box.store, "u1", _url(box, 41), _url(box, 77))
    mail_filing.file_waiting("u1", box.sid, fm._mail_name)
    assert box.filed() == [41]


def _marks(box):
    return box.store.fetch_all(
        "SELECT content_hash, created_at > NOW() - INTERVAL '1 day' AS new "
        "FROM external_documents WHERE source_id = %s",
        (box.sid,),
    )


def test_marking_again_replaces_a_waiting_mark_only(box):
    mail_filing.mark_waiting("u1", box.sid, "200:41", "first")
    box.store.execute("UPDATE external_documents SET created_at = NOW() - INTERVAL '8 days'")
    mail_filing.mark_waiting("u1", box.sid, "200:41", "second")
    assert _marks(box) == [{"content_hash": "waiting:second", "new": True}]

    for other in ("", "0a1b"):
        box.store.execute("UPDATE external_documents SET content_hash = %s", (other,))
        mail_filing.mark_waiting("u1", box.sid, "200:41", "third")
        assert _marks(box)[0]["content_hash"] == other


def test_the_mark_names_the_saved_mail(box):
    _fail_once(box)
    signal = box.store.fetch_one("SELECT signal_id::text AS id FROM signals")["id"]
    assert _marks(box)[0]["content_hash"] == f"waiting:{signal}"


def test_a_sender_hidden_while_the_check_files_stops_the_next_mail(box, monkeypatch):
    box.vectors.broken = {41, 42}
    box.arrive(41, 42)
    box.check()
    box.check()
    assert box.rows() == {41: "waiting", 42: "waiting"}

    box.vectors.broken = set()
    box.vectors.tried.clear()
    real = box.vectors.upsert

    def upsert(collection, id, vector, payload):
        real(collection, id, vector, payload)
        if collection == "documents":
            email_sender_rules.set_rule("u1", box.sid, "a@example.com")

    monkeypatch.setattr(box.vectors, "upsert", upsert)
    mail_filing.file_waiting("u1", box.sid, fm._mail_name)
    assert (box.filed(), box.vectors.tried) == ([41], [41])


class _Nul(_Bodies):
    def fetch(self, uids, keys):
        data = super().fetch(uids, keys)
        if keys == ["BODY.PEEK[]"]:
            for mail in data.values():
                mail[b"BODY[]"] = mail[b"BODY[]"].replace(b"text", b"te\x00xt")
        return data


def test_text_with_a_nul_character_is_saved_and_filed(box):
    box.client = box.mail.client = _Nul()
    box.arrive(41)
    box.check()
    saved = box.store.fetch_all("SELECT text FROM email_body_text")
    assert [r["text"].strip() for r in saved] == ["text 41"]
    assert (box.filed(), box.cursor()) == ([41], "200:41")


def test_only_the_owners_own_copy_is_filed(box):
    # The mark names the personal row, so this state is made by hand.
    _fail_once(box)
    box.store.execute("UPDATE signals SET scope = 'shared'")
    mail_filing.file_waiting("u1", box.sid, fm._mail_name)
    assert box.filed() == []


def test_a_sender_hidden_in_another_mailbox_does_not_count(box):
    _fail_once(box)
    other = _waiting_elsewhere(box.store, "u1")
    email_sender_rules.set_rule("u1", other, "a@example.com")
    mail_filing.file_waiting("u1", box.sid, fm._mail_name)
    assert box.filed() == [41]


def test_a_hidden_senders_address_is_compared_without_case_or_spaces(box):
    _fail_once(box)
    # Arrival stores the address bare and lower case; an older row need not be.
    box.store.execute("UPDATE signals SET from_addr = ' A@Example.com '")
    email_sender_rules.set_rule("u1", box.sid, "a@example.com")
    mail_filing.file_waiting("u1", box.sid, fm._mail_name)
    assert box.filed() == []


def test_the_library_backfill_skips_a_waiting_mail(box, caplog):
    from scripts import backfill_external_file_index as backfill

    _fail_once(box)
    caplog.set_level("INFO")
    backfill.run(dry_run=True)
    assert "would write 0 row(s)" in caplog.text
    # A query that fails is only logged, and would write 0 rows too.
    assert "paperless ledger: 0 candidate row(s)" in caplog.text
    assert "unreadable" not in caplog.text


class _Long(_Bodies):
    """Mail 41 is long enough for several passages."""

    def fetch(self, uids, keys):
        data = super().fetch(uids, keys)
        if keys == ["BODY.PEEK[]"] and 41 in data:
            text = "\r\n\r\n".join(f"part {i} " + "word " * 100 for i in range(30))
            data[41][b"BODY[]"] += text.encode()
        return data


def _half_filed(box):
    """Mail 42 is filed; of mail 41 only the first passage, and it waits."""
    box.client = box.mail.client = _Long()
    box.vectors.half = {41}
    box.arrive(41, 42)
    box.check()
    box.check()  # a check stops at a mail that fails, so 42 is read by the second
    assert (box.filed(), box.rows()[41]) == ([41, 42], "waiting")


def _age(box, days):
    box.store.execute(
        "UPDATE external_documents SET created_at = NOW() - make_interval(days => %s) "
        "WHERE content_hash LIKE 'waiting:%%'",
        (days,),
    )


def test_a_younger_mail_keeps_waiting_when_tries_fail(box):
    _half_filed(box)
    _age(box, 6)
    box.vectors.tried.clear()
    box.check()
    assert box.vectors.tried == [41, 41]  # the first passage, then the failure
    assert (box.filed(), box.rows()[41]) == ([41, 42], "waiting")


@pytest.mark.parametrize("hidden", [False, True], ids=["shown", "sender_hidden"])
def test_the_passages_of_a_given_up_mail_are_removed(box, caplog, hidden):
    _half_filed(box)
    others = _waiting_elsewhere(box.store, "u2")
    _age(box, 8)
    if hidden:
        email_sender_rules.set_rule("u1", box.sid, "a@example.com")
    theirs = "SELECT * FROM external_documents WHERE source_id = %s"
    before = box.store.fetch_all(theirs, (others,))
    caplog.set_level("INFO")
    box.check()

    assert box.filed() == [42]
    assert 41 not in box.rows()
    assert box.store.fetch_all(theirs, (others,)) == before
    assert box.store.fetch_one("SELECT 1 AS x FROM signals WHERE url = %s", (_url(box, 41),))
    assert f"email_refile_given_up source_id={box.sid} count=1" in caplog.text


def test_a_given_up_mail_waits_until_its_passages_could_be_removed(box, monkeypatch):
    _half_filed(box)
    _age(box, 8)
    real = box.vectors.delete_where

    def down(**kwargs):
        raise ConnectionError("vector store down")

    monkeypatch.setattr(box.vectors, "delete_where", down)
    box.check()
    assert (box.filed(), box.rows()[41]) == ([41, 42], "waiting")

    monkeypatch.setattr(box.vectors, "delete_where", real)
    box.check()
    assert box.filed() == [42]
    assert 41 not in box.rows()


def test_a_mail_never_saved_gets_a_new_mark_after_a_give_up(box):
    mail_filing.mark_waiting("u1", box.sid, "200:41", "00000000-0000-0000-0000-000000000000")
    _age(box, 8)
    box.check()
    assert box.rows() == {}

    _fail_once(box)
    box.check()
    assert box.filed() == [41]


def test_the_record_of_a_deleted_mail_is_kept(box):
    _half_filed(box)
    _age(box, 8)
    box.store.execute(
        "UPDATE external_documents SET purged_at = NOW() WHERE content_hash LIKE 'waiting:%%'"
    )
    box.check()
    assert box.rows()[41] == "waiting"
