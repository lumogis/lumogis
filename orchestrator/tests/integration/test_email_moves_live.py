# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Moving mail to another category and undoing it: the real service, routes, mail check
and adapter against a migrated Postgres and the small IMAP server of the mailbox tests.
Skips without a server.
"""

# ruff: noqa: F811  (fixtures imported from the mailbox tests are used as parameters)

from __future__ import annotations

import imaplib
import json
import shutil
import uuid
from datetime import datetime
from datetime import timezone

import db_migrations
import pytest
from adapters import email_imap_source
from adapters.email_imap_source import EmailImapSource
from adapters.postgres_store import PostgresStore
from fastapi import HTTPException
from fastapi.testclient import TestClient
from models.email_taxonomy import RuleItem
from models.email_taxonomy import TaxonomyPatch
from models.signals import Signal
from routes import signals as routes
from signals import feed_monitor as fm
from tests._fresh_db import _conn_kwargs
from tests._fresh_db import fresh_db  # noqa: F401 — fixture
from tests._fresh_db import superuser  # noqa: F401 — fixture
from tests.integration.test_email_mailbox_live import _ME
from tests.integration.test_email_mailbox_live import _MIGRATIONS
from tests.integration.test_email_mailbox_live import _USER
from tests.integration.test_email_mailbox_live import _Client
from tests.integration.test_email_mailbox_live import world  # noqa: F401 — fixture

import config
from services import email_classifier
from services import email_cleanup as ec
from services import email_folders
from services import email_moves as moves
from services import email_organize as eo
from services import email_taxonomy as tax
from services import imap_transport

_BULK = "promotional_bulk"
_PEOPLE = "family_personal"


@pytest.fixture(autouse=True)
def _queued(monkeypatch):
    queued: list[str] = []
    monkeypatch.setattr(fm, "enqueue_sync_now", lambda sid, uid: queued.append(sid))
    return queued


@pytest.fixture
def opened(monkeypatch, world):
    """How often the mailbox was opened for writing."""
    count: list[int] = []

    def connect(self):
        count.append(1)
        return _Client(world.server)

    monkeypatch.setattr(EmailImapSource, "_connect_writeback", connect)
    return count


def _sid(world, mid) -> str:
    return str(
        world.ms.fetch_one(
            "SELECT signal_id FROM signals WHERE email_message_id = %s AND scope = 'personal' "
            "ORDER BY created_at LIMIT 1",
            (mid,),
        )["signal_id"]
    )


def _mail(world, mid, category, *extra, sender="office@school.example", **kw):
    url = world.mail(mid, category, *extra, **kw)
    world.ms.execute("UPDATE signals SET from_addr = %s WHERE url = %s", (sender, url))
    return url


def _move(world, to, *mids, **kw):
    return moves.move(_ME, [_sid(world, m) for m in mids], to, **kw)


def _check(world):
    eo._opt_in_cache.clear()
    moves.steps_tick(world.source)


def _state(world, mid):
    """What the user sees: the mailbox and Lumogis's category."""
    row = world.ms.fetch_one(
        "SELECT category, extra_labels FROM signals WHERE signal_id = %s", (_sid(world, mid),)
    )
    mail = [m for m in world.server.mail if m["mid"] == mid]
    return (
        row["category"],
        sorted(row["extra_labels"]),
        world.server.places(mid),
        sorted(f for m in mail for f in m["flags"]),
    )


def _items(world, step_id):
    return [
        r["state"]
        for r in world.ms.fetch_all(
            "SELECT state FROM email_sort_step_item WHERE step_id = %s ORDER BY signal_id",
            (step_id,),
        )
    ]


def _step(world, step_id):
    return world.ms.fetch_one("SELECT * FROM email_sort_step WHERE id = %s", (step_id,))


def _status(call):
    with pytest.raises(HTTPException) as exc:
        call()
    return exc.value.status_code, exc.value.detail["code"]


# ---- rules ----------------------------------------------------------------


def _rule(rule_id, category, priority=50, **match):
    return RuleItem(rule_id=rule_id, category=category, priority=priority, match=match)


def _rules(user=_ME):
    return {
        r["rule_id"]: (r["category"], {k: v for k, v in r["match"].items() if v})
        for r in tax.list_rules(user)
    }


def test_a_sender_rule_replaces_the_old_place_and_leaves_other_rules(world):
    tax.put_rules(
        _ME,
        [
            _rule("only", _BULK, sender=["a@x.example"]),
            _rule("two", _BULK, sender=["a@x.example", "b@x.example"]),
            _rule("subject", _BULK, sender=["a@x.example"], subject_contains=["sale"]),
        ],
    )
    company = tax.add_sender_rule(_ME, domain="x.example", slug="updates")
    first = tax.add_sender_rule(_ME, sender="A@x.example ", slug="school")
    again = tax.add_sender_rule(_ME, sender="a@x.example", slug="admin")

    assert first == again != company
    assert _rules() == {
        "two": (_BULK, {"sender": ["b@x.example"]}),
        "subject": (_BULK, {"sender": ["a@x.example"], "subject_contains": ["sale"]}),
        company: ("updates", {"sender_domain": ["x.example"]}),
        first: ("admin", {"sender": ["a@x.example"]}),
    }
    # The address beats its company, also when the company's rule came first.
    matched = [
        r["category"]
        for r in tax.load_rules(_ME)
        if tax.match_rule(r["match"], title="", headers={}, sender="a@x.example")
    ]
    assert matched == ["admin", "updates"]

    assert tax.switch_rule(_ME, first, False) is True
    assert first not in {r["rule_id"] for r in tax.load_rules(_ME)}
    assert tax.switch_rule("someone-else", first, True) is False


def test_there_is_a_most_of_rules(world, monkeypatch):
    monkeypatch.setattr(tax, "_MAX_RULES", 2)
    tax.add_sender_rule(_ME, sender="a@x.example", slug="updates")
    tax.add_sender_rule(_ME, sender="b@x.example", slug="updates")
    tax.add_sender_rule(_ME, sender="a@x.example", slug=_BULK)  # replacing is fine
    assert _status(lambda: tax.add_sender_rule(_ME, sender="c@x.example", slug="updates")) == (
        422,
        "too_many_rules",
    )


# ---- what a move does -----------------------------------------------------


@pytest.mark.parametrize("gmail", [True, False])
def test_filed_mail_stays_filed_and_goes_back_to_the_inbox_for_people(world, gmail, _queued):
    world.server.gmail = gmail
    _mail(world, "<a>", _BULK)
    _mail(world, "<b>", _BULK)
    world.choose(_BULK)
    world.sweep()

    step = _move(world, "school", "<a>")["steps"][0]
    _move(world, _PEOPLE, "<b>")
    assert _queued == [world.sid, world.sid]
    _check(world)

    assert world.server.places("<a>") == ["Admin/School"]
    assert world.server.places("<b>") == ["INBOX"]
    assert (_items(world, step), _step(world, step)["state"]) == (["done"], "done")


# ---- a mail that is there twice -------------------------------------------


def _filed_twice(world, mid, *extra, text=None):
    """One ledger line, two mails in the folder: what an earlier version could leave."""
    _mail(world, mid, _BULK, *extra)
    world.choose(_BULK)
    world.sweep()
    world.server.add(mid, "Offers")
    if text:
        world.server.mail[-1]["text"] = text


def test_two_copies_move_together_and_back(world):
    _filed_twice(world, "<a>")

    step = _move(world, "school", "<a>")["steps"][0]
    _check(world)
    assert world.server.places("<a>") == ["Admin/School", "Admin/School"]
    assert (_items(world, step), _step(world, step)["state"]) == (["done"], "done")

    moves.undo(_ME, step)
    _check(world)
    assert world.server.places("<a>") == ["Offers", "Offers"]


@pytest.mark.parametrize("case", ["longer text", "same size", "no MOVE"])
def test_two_that_cannot_be_moved_together_stay(world, case):
    text = {"longer text": "Full price today, sorry.", "same size": "Half price later."}
    _filed_twice(world, "<a>", text=text.get(case))
    if case == "no MOVE":
        world.server.caps = {"UIDPLUS"}

    step = _move(world, "school", "<a>")["steps"][0]
    _check(world)

    assert world.server.places("<a>") == ["Offers", "Offers"]
    assert _items(world, step) == ["left"]


def test_the_labels_of_two_copies_change_together(world):
    _mail(world, "<a>", _BULK)
    world.choose(labels=True)
    world.sweep()
    world.server.add("<a>")
    world.server.mail[-1]["flags"] = set(world.server.mail[0]["flags"])

    _move(world, "updates", "<a>")
    _check(world)

    assert [m["flags"] for m in world.server.mail] == [{"Lumogis_updates"}] * 2


@pytest.mark.parametrize("gmail", [True, False])
def test_from_the_inbox_it_is_filed_only_as_the_choices_say(world, gmail, opened):
    world.server.gmail = gmail
    for mid in ("<at-once>", "<done>", "<not-done>", "<unchosen>"):
        _mail(world, mid, _PEOPLE)
    world.choose("updates", "school", existing=False)
    world.mark("<done>")

    _move(world, "updates", "<at-once>")
    _move(world, "school", "<done>", "<not-done>")
    _check(world)
    assert world.server.places("<at-once>") == ["Updates"]
    assert world.server.places("<done>") == ["Admin/School"]
    assert world.server.places("<not-done>") == ["INBOX"]

    opened.clear()
    out = _move(world, "bills_finance", "<unchosen>")
    _check(world)
    assert (opened, _items(world, out["steps"][0])) == ([], ["done"])
    assert world.server.places("<unchosen>") == ["INBOX"]


@pytest.mark.parametrize("gmail", [True, False])
def test_labels_follow_the_move(world, gmail):
    world.server.gmail = gmail
    _mail(world, "<a>", _BULK)
    world.choose(labels=True)
    world.sweep()
    _move(world, "updates", "<a>")
    _check(world)

    if gmail:
        assert world.server.places("<a>") == ["INBOX", "Updates"]
    else:
        assert world.server.flags("<a>") == {"Lumogis_updates"}
    assert [r["op"] for r in world.ledger()] == ["label"]


def test_several_over_two_mailboxes_the_copy_follows_and_foreign_mail_is_skipped(world):
    _mail(world, "<a>", _BULK)
    world.household_copy("<a>")
    _mail(world, "<hidden>", _BULK)
    world.ms.execute("UPDATE signals SET sender_hidden = TRUE WHERE title = '<hidden>'")
    _mail(world, "<there>", "updates")

    second = str(uuid.uuid4())
    world.ms.execute(
        "INSERT INTO sources (id, user_id, name, source_type, url, extraction_method) "
        "VALUES (%s, %s, 'Two', 'imap', %s, 'imap_metadata')",
        (second, _ME, f"imap://two/{second}"),
    )
    theirs, gone, other = (str(uuid.uuid4()) for _ in range(3))
    for signal_id, user, source, scope in (
        (other, _ME, second, "personal"),
        (theirs, "u2", second, "shared"),
        (gone, _ME, str(uuid.uuid4()), "personal"),
    ):
        world.ms.execute(
            "INSERT INTO signals (signal_id, user_id, source_id, title, url, category, scope) "
            "VALUES (%s, %s, %s, 't', %s, %s, %s)",
            (signal_id, user, source, f"imap://{source}/100/{signal_id[:4]}", _BULK, scope),
        )
    copy = world.ms.fetch_one(
        "SELECT signal_id::text AS id FROM signals WHERE scope = 'shared' AND user_id = %s", (_ME,)
    )["id"]
    hidden = _sid(world, "<hidden>")

    out = moves.move(_ME, [copy, other, theirs, gone, hidden, _sid(world, "<there>")], "updates")

    assert (len(out["steps"]), out["moved"]) == (2, 2)
    assert sorted(out["skipped"]) == sorted([theirs, gone, hidden])
    cats = world.ms.fetch_all("SELECT category FROM signals WHERE title = '<a>'")
    assert [c["category"] for c in cats] == ["updates", "updates"]
    assert _status(lambda: moves.move(_ME, [other], "other")) == (422, "unknown_category")
    assert _status(lambda: moves.move(_ME, [other], _BULK, after_step=out["steps"][0])) == (
        404,
        "not_found",
    )


# ---- undo -----------------------------------------------------------------


@pytest.mark.parametrize("gmail", [True, False])
@pytest.mark.parametrize(
    "labels, folders, done, start, to",
    [
        (False, (_BULK,), False, _BULK, "school"),  # filed to another folder
        (False, (_BULK,), False, _BULK, _PEOPLE),  # filed to the inbox
        (False, ("updates",), False, _PEOPLE, "updates"),  # filed at once
        (False, ("school",), True, _PEOPLE, "school"),  # filed as it is Done
        (True, (), False, _BULK, "updates"),  # labels only
        (True, (_BULK,), False, _BULK, "school"),  # filed and labelled
        (True, ("updates",), False, _PEOPLE, "updates"),  # labelled, then filed
    ],
)
def test_undo_gives_exactly_the_state_from_before(world, gmail, labels, folders, done, start, to):
    world.server.gmail = gmail
    _mail(world, "<a>", start)
    world.choose(*folders, labels=labels, existing=False)
    if labels or start == _BULK:
        world.choose(*folders, labels=labels)
    if done:
        world.mark("<a>", "needs_you")
    world.sweep()
    if done:
        world.mark("<a>")
    before = _state(world, "<a>")

    step = _move(world, to, "<a>")["steps"][0]
    _check(world)
    assert _items(world, step) == ["done"]
    assert _state(world, "<a>") != before

    out = moves.undo(_ME, step)
    _check(world)

    assert (out["undone"], out["kept"]) == (1, 0)
    assert _state(world, "<a>") == before
    assert _step(world, step)["state"] == "undone"
    assert _status(lambda: moves.undo(_ME, step)) == (409, "already_undone")
    world.sweep()
    assert _state(world, "<a>") == before


def test_undo_keeps_what_was_moved_on_and_an_open_step_is_put_back(world):
    _mail(world, "<a>", _PEOPLE)
    _mail(world, "<b>", _PEOPLE)
    world.choose("updates", _BULK, existing=False)
    step = _move(world, "updates", "<a>", "<b>")["steps"][0]
    _check(world)
    _move(world, _BULK, "<b>")
    _check(world)

    out = moves.undo(_ME, step)
    _check(world)
    assert (out["undone"], out["kept"]) == (1, 1)
    assert world.server.places("<a>") == ["INBOX"]
    assert world.server.places("<b>") == ["Offers"]
    assert _state(world, "<b>")[0] == _BULK

    _mail(world, "<c>", _PEOPLE)
    step = _move(world, "updates", "<c>")["steps"][0]
    assert _step(world, step)["state"] == "open"
    moves.undo(_ME, step)
    _check(world)
    assert world.server.places("<c>") == ["INBOX"]
    assert _step(world, step)["state"] == "undone"
    assert _status(lambda: moves.undo("someone-else", step)) == (404, "not_found")


def test_two_moves_before_the_mailbox_follows_undone_one_after_the_other(world):
    _mail(world, "<a>", "school")
    world.choose("updates", _BULK, existing=False)
    first = _move(world, "updates", "<a>")["steps"][0]
    second = _move(world, _BULK, "<a>")["steps"][0]
    assert (_items(world, first), _items(world, second)) == (["done"], ["open"])

    moves.undo(_ME, second)
    assert _state(world, "<a>")[0] == "updates"
    moves.undo(_ME, first)
    _check(world)

    assert _state(world, "<a>")[:3] == ("school", [], ["INBOX"])
    assert {_step(world, s)["state"] for s in (first, second)} == {"undone"}


def test_on_gmail_the_folder_a_mail_is_in_keeps_its_label(world):
    world.server.gmail = True
    _mail(world, "<a>", _BULK)
    world.choose(_BULK, "updates", labels=True)
    world.sweep()
    assert world.server.places("<a>") == ["Offers"]

    step = _move(world, "updates", "<a>")["steps"][0]
    _check(world)
    assert world.server.places("<a>") == ["Updates"]
    moves.undo(_ME, step)
    _check(world)
    assert world.server.places("<a>") == ["Offers"]

    # Its labels change: the folder it is in stays.
    world.ms.execute(
        "UPDATE signals SET category = %s, extra_labels = %s", ("school", ["bills_finance"])
    )
    step = _move(world, "insurance_renewal", "<a>")["steps"][0]
    _check(world)
    assert world.server.places("<a>") == [
        "Admin/Bills & finance",
        "Admin/Insurance & renewals",
    ]
    moves.undo(_ME, step)
    _check(world)
    assert "Admin/School" in world.server.places("<a>")


# ---- automatic steps ------------------------------------------------------


def test_what_ran_by_itself_is_one_line_a_day_and_undoes_with_its_rule(world):
    rule = tax.add_sender_rule(_ME, sender="shop@x.example", slug=_BULK)
    for i in range(8):
        _mail(world, f"<{i}>", _BULK, sender="shop@x.example")
    world.ms.execute("UPDATE signals SET sort_rule_id = %s", (rule,))
    world.choose(_BULK)
    world.sweep()

    [line] = moves.recent(_ME)
    assert (line["kind"], line["mails"], line["to"]) == ("auto", 8, _BULK)

    world.ms.execute("UPDATE email_sort_step SET created_at = NOW() - INTERVAL '25 hours'")
    _mail(world, "<next>", _BULK)
    world.sweep()
    assert [e["mails"] for e in moves.recent(_ME)] == [1, 8]

    out = moves.undo(_ME, line["id"])
    _check(world)
    assert (out["undone"], out["kept"]) == (8, 0)
    assert [r["rule_id"] for r in out["rules"]] == [rule]
    assert world.server.places("<0>") == ["INBOX"]
    assert world.server.places("<next>") == ["Offers"]
    assert _state(world, "<0>")[0] == _BULK  # the category stays
    world.sweep()
    assert world.server.places("<0>") == ["INBOX"]
    assert [e["state"] for e in moves.recent(_ME)] == ["done", "undone"]

    tax.switch_rule(_ME, rule, False)
    assert tax.load_rules(_ME) == []


# ---- clean-up -------------------------------------------------------------


@pytest.mark.parametrize("state", ["ready", "backfilling"])
def test_a_moved_mail_leaves_the_open_clean_up_and_apply_keeps_it(world, state):
    _mail(world, "<a>", _BULK)
    _mail(world, "<b>", _BULK)
    jid = world.job(("<a>", _BULK), ("<b>", _BULK))
    world.ms.execute("UPDATE email_cleanup_job SET state = %s", (state,))

    _move(world, "updates", "<a>")
    world.ms.execute("UPDATE email_cleanup_job SET state = 'ready'")
    if state == "backfilling":  # the check read it before the move
        world.ms.execute(
            "INSERT INTO email_cleanup_item (job_id, signal_url, category) VALUES (%s, %s, %s)",
            (jid, world.url("<a>"), _BULK),
        )
    world.apply(jid, (_BULK, False, True), ("updates", False, False))
    world.tick()

    assert _state(world, "<a>")[0] == "updates"
    assert world.server.places("<a>") == ["INBOX"]
    assert world.server.places("<b>") == ["Offers"]

    [clean] = [e for e in moves.recent(_ME) if e["kind"] == "cleanup"]
    assert (clean["job_id"], clean["mails"], clean["state"]) == (jid, 1, "done")
    ec.undo_job(jid, _ME, world.sid, [])
    world.tick()
    world.tick()
    assert world.server.places("<b>") == ["INBOX"]


def test_a_clean_up_that_reads_later_proposes_the_users_place(world, monkeypatch):
    url = _mail(world, "<a>", _BULK)
    _move(world, "school", "<a>")
    _inbox_reader(monkeypatch, world)
    job = ec.start_job(world.sid, _ME, None, None)
    ec.run_cleanup_tick(world.source)

    item = world.ms.fetch_one("SELECT category, reason FROM email_cleanup_item")
    assert (item["category"], item["reason"]) == ("school", "moved")
    assert job["state"] == "backfilling" and url == world.url("<a>")
    assert tax.reclassify(_ME, "school")["scanned"] == 0


# ---- mail that comes back -------------------------------------------------


def _raw(world, mid, uid, sender="office@school.example"):
    return Signal(
        signal_id=str(uuid.uuid4()),
        source_id=world.sid,
        title=mid,
        url=f"imap://{world.sid}/100/{uid}",
        published_at=None,
        content_summary="",
        raw_content="",
        entities=[],
        topics=[],
        importance_score=0.0,
        relevance_score=0.0,
        notified=False,
        created_at=datetime.now(timezone.utc),
        user_id=_ME,
        source_type="imap",
        category="",
        headers={"Message-ID": mid, "From": sender},
    )


def _inbox(world):
    return sorted((m["at"]["INBOX"], m["mid"]) for m in world.server.mail if "INBOX" in m["at"])


def _inbox_reader(monkeypatch, world):
    """Every read of the inbox, and new mail stored without sorting."""

    def raws(after=0):
        return [_raw(world, mid, uid) for uid, mid in _inbox(world) if uid > after]

    def top():
        return max([uid for uid, _mid in _inbox(world)], default=0)

    def poll(self, since=None, **_kw):
        self.result_cursor = f"100:{top()}"
        return raws(int(since.split(":")[1]) if since else 0)

    def backfill(self, *, since, before, after_uid, max_uid):
        found = raws(after_uid)
        return 100, found, top(), not found

    def store(raw, user_id="default", **_kw):
        world.ms.execute(
            "INSERT INTO signals (signal_id, user_id, source_id, title, url, category, "
            "email_message_id) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                raw.signal_id,
                user_id,
                raw.source_id,
                raw.title,
                raw.url,
                _BULK,
                raw.headers["Message-ID"],
            ),
        )
        world.ms.execute(
            "UPDATE signals SET from_addr = %s WHERE signal_id = %s",
            (raw.headers["From"], raw.signal_id),
        )
        return raw

    monkeypatch.setattr(EmailImapSource, "poll", poll)
    monkeypatch.setattr(EmailImapSource, "backfill_slice", backfill)
    monkeypatch.setattr(EmailImapSource, "inbox_seed", lambda self: (100, top()))
    monkeypatch.setattr(EmailImapSource, "fetch_bodies_and_attachments", lambda self, uids: {})
    monkeypatch.setattr(fm, "process_signal", store)
    monkeypatch.setattr(fm, "_run_organize_tick", lambda source: None)
    monkeypatch.setattr(fm, "_run_cleanup_tick", lambda source, **kw: None)


def _import(world, path):
    world.ms.execute("UPDATE sources SET poll_cursor = NULL, import_state = NULL")
    if path == "live":
        fm._poll_email_source(world.source)
    elif path == "full":
        fm._poll_email_ingest_source(world.source)
    elif path == "history":
        adapter = EmailImapSource(world.source)
        imp = {"import_since": "2000-01-01", "backfill_max_uid": 10_000}
        fm._run_backfill_slice(world.source, adapter, imp)
    else:  # a clean-up reading
        world.ms.execute("DELETE FROM email_cleanup_job")
        ec.start_job(world.sid, _ME, None, None)
        ec.run_cleanup_tick(world.source)


def _entries(world, mid):
    return world.ms.fetch_all(
        "SELECT signal_id::text AS id, url FROM signals WHERE email_message_id = %s ORDER BY url",
        (mid,),
    )


_PATHS = ["live", "full", "history", "clean-up"]


@pytest.mark.parametrize("path", _PATHS)
@pytest.mark.parametrize("gmail", [True, False])
def test_mail_that_comes_back_keeps_its_one_entry(world, monkeypatch, gmail, path):
    world.server.gmail = gmail
    old = _mail(world, "<a>", _PEOPLE)
    world.choose("updates", existing=False)
    step = _move(world, "updates", "<a>")["steps"][0]
    _check(world)
    signal_id = _sid(world, "<a>")

    # The user drags it back in their own mail app.
    client = _Client(world.server)
    client.select_folder("Updates")
    client.move(client.search(["HEADER", "Message-ID", "<a>"]), "INBOX")
    _inbox_reader(monkeypatch, world)
    _import(world, path)

    [entry] = _entries(world, "<a>")
    assert entry["id"] == signal_id and entry["url"] != old
    assert world.ledger() == []
    world.sweep()
    assert world.server.places("<a>") == ["INBOX"]  # not filed again
    assert moves.undo(_ME, step)["undone"] == 1


@pytest.mark.parametrize("path", _PATHS)
def test_a_second_copy_is_its_own_mail_and_the_first_stays_undoable(world, monkeypatch, path):
    _mail(world, "<a>", _PEOPLE)
    world.choose("updates", existing=False)
    step = _move(world, "updates", "<a>")["steps"][0]
    _check(world)
    world.server.add("<a>")
    _inbox_reader(monkeypatch, world)

    _import(world, path)
    assert len(_entries(world, "<a>")) == 2
    assert [r["op"] for r in world.ledger()] == ["move"]

    moves.undo(_ME, step)
    _check(world)
    assert [m["mid"] for m in world.server.mail if "INBOX" in m["at"]] == ["<a>", "<a>"]


def test_two_mails_with_one_message_id_that_never_moved_stay_two(world, monkeypatch):
    _mail(world, "<a>", _PEOPLE)
    world.server.add("<a>")
    _inbox_reader(monkeypatch, world)
    _import(world, "live")
    assert len(_entries(world, "<a>")) == 2


@pytest.mark.parametrize("how", ["move", "clean-up", "mailbox"])
def test_after_an_undo_the_entry_has_the_new_address_and_moves_again(world, monkeypatch, how):
    old = _mail(world, "<a>", _BULK)
    if how == "move":
        world.choose("updates", existing=False)
        step = _move(world, "updates", "<a>")["steps"][0]
        _check(world)
        moves.undo(_ME, step)
        _check(world)
    elif how == "clean-up":
        jid = world.job(("<a>", _BULK))
        world.apply(jid, (_BULK, False, True))
        world.tick()
        ec.undo_job(jid, _ME, world.sid, [])
        world.tick()
    else:
        world.choose(_BULK)
        world.sweep()
        world.undo()
    assert world.url("<a>") != old
    _inbox_reader(monkeypatch, world)
    _import(world, "live")

    assert len(_entries(world, "<a>")) == 1
    world.choose("school", existing=False)
    world.mark("<a>")
    _move(world, "school", "<a>")
    _check(world)
    assert world.server.places("<a>") == ["Admin/School"]


def test_the_import_stops_at_a_mail_the_mailbox_cannot_be_asked_about(world, monkeypatch):
    _mail(world, "<a>", _PEOPLE)
    world.choose("updates", existing=False)
    _move(world, "updates", "<a>")
    _check(world)
    world.server.add("<a>")
    _inbox_reader(monkeypatch, world)

    def broken(self, folder, message_id):
        raise OSError("gone")

    monkeypatch.setattr(EmailImapSource, "holds", broken)
    _import(world, "live")
    assert len(_entries(world, "<a>")) == 1


# ---- when it goes wrong ---------------------------------------------------


def test_broken_off_after_the_move_and_before_the_ledger_it_finishes(world, monkeypatch):
    _mail(world, "<a>", _BULK)
    world.choose(_BULK)
    world.sweep()
    step = _move(world, "updates", "<a>")["steps"][0]
    real = eo._retarget

    def broken(*a):
        raise RuntimeError("stopped")

    monkeypatch.setattr(eo, "_retarget", broken)
    _check(world)
    assert world.server.places("<a>") == ["Updates"]
    monkeypatch.setattr(eo, "_retarget", real)
    _check(world)

    assert world.server.places("<a>") == ["Updates"]
    assert (_items(world, step), world.ledger()[0]["target"]) == (["done"], "Updates")


def test_three_failures_leave_the_mail(world, monkeypatch):
    _mail(world, "<a>", _BULK)
    world.choose(_BULK)
    world.sweep()
    step = _move(world, "updates", "<a>")["steps"][0]

    def fails(*a):
        raise imaplib.IMAP4.error("NO")

    monkeypatch.setattr(_Client, "move", fails)
    _check(world)
    _check(world)
    assert _items(world, step) == ["open"]
    _check(world)
    assert (_items(world, step), _step(world, step)["state"]) == (["left"], "done")
    assert moves.recent(_ME)[0]["left"] == 1


@pytest.mark.parametrize("where", ["at the start", "in the middle"])
def test_a_lost_connection_uses_no_try(world, monkeypatch, where):
    _mail(world, "<a>", _BULK)
    world.choose(_BULK)
    world.sweep()
    step = _move(world, "updates", "<a>")["steps"][0]

    def lost(*a):
        raise imaplib.IMAP4.abort("gone")

    if where == "at the start":
        monkeypatch.setattr(EmailImapSource, "_connect_writeback", lost)
        with pytest.raises(imaplib.IMAP4.abort):
            _check(world)
    else:
        monkeypatch.setattr(_Client, "move", lost)
        _check(world)

    tries = world.ms.fetch_one("SELECT tries_left, state FROM email_sort_step_item")
    assert (tries["tries_left"], tries["state"], _step(world, step)["state"]) == (3, "open", "open")


@pytest.mark.parametrize("answered", [True, False])
def test_a_folder_question_is_waited_for_seven_days(world, answered):
    world.server.folders["Updates"] = ()
    _mail(world, "<a>", _PEOPLE)
    world.choose("updates", existing=False)
    step = _move(world, "updates", "<a>")["steps"][0]
    _check(world)
    _check(world)
    assert (_items(world, step), moves.recent(_ME)[0]["waiting"]) == (["open"], 1)
    world.sweep()
    assert world.server.places("<a>") == ["INBOX"]

    if answered:
        world.answer("updates", "Updates")
    else:
        world.ms.execute("UPDATE email_sort_step SET created_at = NOW() - INTERVAL '8 days'")
    _check(world)

    assert _items(world, step) == ["done" if answered else "left"]
    assert world.server.places("<a>") == (["Updates"] if answered else ["INBOX"])


def test_an_undo_between_reading_and_writing_is_not_closed_as_done(world, monkeypatch):
    _mail(world, "<a>", _PEOPLE)
    world.choose("updates", existing=False)
    step = _move(world, "updates", "<a>")["steps"][0]
    real = EmailImapSource.apply_organize

    def apply(self, **kw):
        moves.undo(_ME, step)
        return real(self, **kw)

    monkeypatch.setattr(EmailImapSource, "apply_organize", apply)
    _check(world)
    assert _items(world, step) == ["open"]
    monkeypatch.setattr(EmailImapSource, "apply_organize", real)
    _check(world)

    assert world.server.places("<a>") == ["INBOX"]
    assert _step(world, step)["state"] == "undone"


def test_to_people_while_a_check_files_it_brings_it_back(world, monkeypatch):
    _mail(world, "<a>", _PEOPLE)
    world.choose("updates", existing=False)
    _move(world, "updates", "<a>")
    real = EmailImapSource.apply_organize
    second = []

    def apply(self, **kw):  # the user moves again while this check is writing
        second.extend(_move(world, _PEOPLE, "<a>")["steps"])
        return real(self, **kw)

    monkeypatch.setattr(EmailImapSource, "apply_organize", apply)
    _check(world)
    assert world.server.places("<a>") == ["Updates"]
    assert [r["op"] for r in world.ledger()] == ["move"]
    monkeypatch.setattr(EmailImapSource, "apply_organize", real)
    _check(world)

    assert world.server.places("<a>") == ["INBOX"]
    assert (_items(world, second[0]), world.ledger()) == (["done"], [])


def test_undoing_all_sorting_closes_what_still_waits(world):
    _mail(world, "<a>", _PEOPLE)
    _mail(world, "<b>", _BULK)
    world.choose("updates", _BULK)
    world.sweep()
    step = _move(world, "updates", "<a>")["steps"][0]
    world.undo()
    fm._run_organize_tick(world.source)

    assert (_items(world, step), _step(world, step)["state"]) == (["done"], "done")
    assert world.server.places("<a>") == world.server.places("<b>") == ["INBOX"]


def test_steps_wait_while_the_whole_mailbox_is_being_undone(world):
    _mail(world, "<b>", _BULK)
    world.choose("updates", _BULK)
    world.sweep()
    _mail(world, "<a>", _PEOPLE)
    step = _move(world, "updates", "<a>")["steps"][0]
    world.ms.execute("UPDATE sources SET organize_undo_scope = 'all'")
    fm._run_organize_tick(world.source)
    assert _items(world, step) == ["open"]


# ---- broken off, own folders, later steps ---------------------------------


@pytest.mark.parametrize("gmail", [True, False])
def test_broken_off_between_the_move_out_of_the_inbox_and_the_ledger_it_is_found(
    world, monkeypatch, gmail
):
    world.server.gmail = gmail
    _mail(world, "<a>", _PEOPLE)
    world.choose("updates", existing=False)
    step = _move(world, "updates", "<a>")["steps"][0]
    real = EmailImapSource.apply_organize

    def apply(self, **kw):
        real(self, **kw)
        raise imaplib.IMAP4.abort("gone")

    monkeypatch.setattr(EmailImapSource, "apply_organize", apply)
    _check(world)
    assert (world.server.places("<a>"), world.ledger()) == (["Updates"], [])
    monkeypatch.setattr(EmailImapSource, "apply_organize", real)
    _check(world)

    assert (_items(world, step), [r["target"] for r in world.ledger()]) == (["done"], ["Updates"])
    moves.undo(_ME, step)
    _check(world)
    assert world.server.places("<a>") == ["INBOX"]


def test_a_mail_gone_from_the_inbox_and_not_in_the_folder_is_left(world):
    _mail(world, "<a>", _PEOPLE)
    world.choose("updates", existing=False)
    next(m for m in world.server.mail if m["mid"] == "<a>")["at"].clear()
    step = _move(world, "updates", "<a>")["steps"][0]
    _check(world)
    assert (_items(world, step), world.ledger()) == (["left"], [])


def _own_folder(world, mid, folder="Family"):
    """The user filed the mail in their own mail app."""
    client = _Client(world.server)
    client.select_folder("INBOX")
    world.server.folders.setdefault(folder, ())
    client.move(client.search(["HEADER", "Message-ID", mid]), folder)
    world.ms.execute(
        "UPDATE signals SET own_folder = %s WHERE email_message_id = %s", (folder, mid)
    )


@pytest.mark.parametrize("labels", [False, True])
@pytest.mark.parametrize("gmail", [True, False])
def test_mail_in_the_users_own_folder_moves_from_there_and_back(world, gmail, labels):
    world.server.gmail = gmail
    _mail(world, "<a>", _BULK)
    _own_folder(world, "<a>")
    world.choose(labels=labels, existing=False)
    before = _state(world, "<a>")

    step = _move(world, "school", "<a>")["steps"][0]
    _check(world)
    assert _items(world, step) == ["done"]
    assert "Admin/School" in world.server.places("<a>")
    assert "Family" not in world.server.places("<a>")

    moves.undo(_ME, step)
    _check(world)
    assert (_items(world, step), _state(world, "<a>")) == (["done"], before)


def test_to_people_it_stays_in_the_users_folder(world, opened):
    _mail(world, "<a>", _BULK)
    _own_folder(world, "<a>")
    step = _move(world, _PEOPLE, "<a>")["steps"][0]
    _check(world)
    assert (opened, _items(world, step)) == ([], ["done"])
    assert world.server.places("<a>") == ["Family"]


def test_undoing_all_sorting_leaves_the_users_folder_alone(world):
    _mail(world, "<a>", _BULK)
    _own_folder(world, "<a>")
    _move(world, "school", "<a>")
    _check(world)
    world.undo()
    assert world.server.places("<a>") == ["Family"]


def test_the_sweeps_leave_mail_in_the_users_folder(world):
    _mail(world, "<a>", _BULK)
    _own_folder(world, "<a>")
    world.choose(_BULK, labels=True)
    world.sweep()
    assert (world.server.places("<a>"), world.ledger()) == (["Family"], [])


def _drag_to_inbox(world, mid, source):
    client = _Client(world.server)
    client.select_folder(source)
    client.move(client.search(["HEADER", "Message-ID", mid]), "INBOX")


@pytest.mark.parametrize("moved", [False, True])
def test_dragged_back_from_the_users_folder_it_is_one_entry(world, monkeypatch, moved):
    _mail(world, "<a>", _BULK)
    _own_folder(world, "<a>")
    source = "Family"
    if moved:  # there and back by Lumogis first
        step = _move(world, "school", "<a>")["steps"][0]
        _check(world)
        moves.undo(_ME, step)
        _check(world)
    signal_id = _sid(world, "<a>")
    _drag_to_inbox(world, "<a>", source)
    _inbox_reader(monkeypatch, world)
    _import(world, "live")

    [entry] = _entries(world, "<a>")
    assert entry["id"] == signal_id
    assert world.ms.fetch_one("SELECT own_folder FROM signals")["own_folder"] is None


def _filed_by_user_and_dragged_back(world, monkeypatch, category, folder):
    _mail(world, "<a>", category)
    world.server.folders.setdefault(folder, ())
    world.answer(category, folder)  # Lumogis's folder for the category
    _own_folder(world, "<a>", folder)
    _drag_to_inbox(world, "<a>", folder)
    _inbox_reader(monkeypatch, world)
    _import(world, "live")


@pytest.mark.parametrize("gmail", [True, False])
def test_dragged_back_to_the_inbox_it_is_not_filed_again(world, monkeypatch, client, gmail):
    world.server.gmail = gmail
    world.choose("updates", _BULK, existing=False)
    _filed_by_user_and_dragged_back(world, monkeypatch, "updates", "Updates")
    world.sweep()

    assert world.server.places("<a>") == ["INBOX"]
    assert (world.ledger(), moves.recent(_ME)) == ([], [])
    log = client.get(f"/me/email-sources/{world.sid}/organize/log").json()
    assert log["entries"] == []

    _move(world, _BULK, "<a>")  # by hand in Lumogis it is filed as ever
    _check(world)
    assert world.server.places("<a>") == ["Offers"]


def test_dragged_back_and_then_done_it_is_filed_as_before(world, monkeypatch):
    world.choose("school", existing=False)
    _filed_by_user_and_dragged_back(world, monkeypatch, "school", "Admin/School")
    world.sweep()
    assert world.server.places("<a>") == ["INBOX"]

    world.mark("<a>")
    world.sweep()
    assert world.server.places("<a>") == ["Admin/School"]


def test_a_copy_while_the_first_is_in_the_users_folder_is_its_own_mail(world, monkeypatch):
    _mail(world, "<a>", _BULK)
    _own_folder(world, "<a>")
    world.server.add("<a>")
    _inbox_reader(monkeypatch, world)
    _import(world, "live")
    assert len(_entries(world, "<a>")) == 2


def test_the_same_message_id_from_another_sender_is_another_mail(world, monkeypatch):
    _mail(world, "<a>", _PEOPLE)
    world.choose("updates", existing=False)
    _move(world, "updates", "<a>")
    _check(world)
    next(m for m in world.server.mail if m["mid"] == "<a>")["at"].clear()
    world.server.add("<a>")
    _inbox_reader(monkeypatch, world)
    monkeypatch.setattr(
        EmailImapSource,
        "poll",
        lambda self, since=None, **_kw: [
            _raw(world, "<a>", u, "x@evil.example") for u, _ in _inbox(world)
        ],
    )
    _import(world, "live")
    assert len(_entries(world, "<a>")) == 2


def test_undoing_a_spam_clean_up_leaves_an_inbox_mail_of_the_same_number(world):
    url = _mail(world, "<inbox>", _BULK)
    number = int(url.rsplit("/", 1)[1])
    world.server.folders["Junk"] = (b"\\Junk",)
    world.server.mail.append(
        {"mid": "<spam>", "at": {"Trash": number + 50}, "flags": set(), "date": None}
    )
    jid = world.job()
    token = {"op": "move", "mailbox": "Junk", "message_id": "<spam>", "target": "Trash"}
    world.ms.execute(
        "INSERT INTO email_organize_log (user_id, source_id, signal_url, op, target, "
        "reverse_token, cleanup_job_id) VALUES (%s, %s, %s, 'trash', 'Trash', %s::jsonb, %s)",
        (_ME, world.sid, url, json.dumps(token), jid),
    )
    ec.undo_job(jid, _ME, world.sid, [])
    world.tick()

    assert world.server.places("<spam>") == ["Junk"]
    assert world.url("<inbox>") == url


def test_undoing_the_second_of_two_moves_keeps_the_first_protected(world):
    _mail(world, "<a>", _BULK)
    _move(world, "updates", "<a>")
    second = _move(world, "school", "<a>")["steps"][0]
    moves.undo(_ME, second)
    assert world.ms.fetch_one("SELECT sorted_by_user FROM signals")["sorted_by_user"] is True
    assert tax.reclassify(_ME, "updates")["scanned"] == 0


def test_the_sweep_leaves_mail_moved_before_it_alone(world):
    world.choose(_BULK, labels=True, existing=False)
    _mail(world, "<a>", _BULK)
    _move(world, _PEOPLE, "<a>")
    world.sweep()
    assert (world.server.places("<a>"), world.ledger()) == (["INBOX"], [])


def test_waiting_mail_does_not_hold_the_others(world, monkeypatch):
    world.server.folders["Updates"] = ()
    monkeypatch.setattr(moves, "_TICK_LIMIT", 2)
    for i in range(3):
        _mail(world, f"<{i}>", _PEOPLE)
    _mail(world, "<other>", _PEOPLE)
    world.choose("updates", _BULK, existing=False)
    _move(world, "updates", "<0>", "<1>", "<2>")
    _move(world, _BULK, "<other>")
    for _ in range(40):  # in random order: two of four each time
        _check(world)
    assert world.server.places("<other>") == ["Offers"]


def test_filing_on_done_after_a_move_is_a_step_of_its_own(world):
    world.choose("school", existing=False)
    _mail(world, "<earlier>", "school")
    world.mark("<earlier>")
    world.sweep()
    _mail(world, "<a>", _BULK)
    move = _move(world, "school", "<a>")["steps"][0]
    _check(world)
    world.mark("<a>")
    world.sweep()
    lines = [e for e in moves.recent(_ME) if e["kind"] == "auto"]
    assert [e["mails"] for e in lines] == [1, 1] and lines[0]["id"] > move

    out = moves.undo(_ME, lines[0]["id"])
    _check(world)
    assert (out["undone"], out["kept"]) == (1, 0)
    assert world.server.places("<a>") == ["INBOX"]


def test_a_rehomed_mails_label_row_does_not_claim_the_new_folders_label(world):
    world.server.gmail = True
    _mail(world, "<a>", "school", "bills_finance")
    world.choose("school", labels=True)
    world.mark("<a>")
    world.sweep()
    world.sweep()
    row = world.ms.fetch_one(
        "SELECT id, signal_url, target, reverse_token FROM email_organize_log WHERE op = 'move'"
    )
    new = "Admin/Bills & finance"
    assert world.server.places("<a>") == [new, "Admin/School"]  # Lumogis put both on

    adapter = eo._adapter_for(world.sid, _ME)
    eo._rehome_one(world.ms, adapter, adapter.organize_session(), row, new)

    tokens = {r["op"]: r["reverse_token"] for r in world.ledger()}
    assert tokens["move"]["added"] == [new]
    assert tokens["label"]["added"] == []


# ---- the offer ------------------------------------------------------------


def test_the_offer_lists_other_mail_still_in_the_inbox(world):
    _mail(world, "<a>", _BULK)
    _mail(world, "<same>", _BULK, age="1 hour")
    _mail(world, "<company>", _BULK, sender="head@mail.school.example", age="2 hours")
    _mail(world, "<else>", _BULK, sender="x@other.example")
    _mail(world, "<there>", "school")
    _mail(world, "<hidden>", _BULK)
    world.ms.execute("UPDATE signals SET sender_hidden = TRUE WHERE title = '<hidden>'")
    _mail(world, "<gone>", _BULK)
    next(m for m in world.server.mail if m["mid"] == "<gone>")["at"].clear()
    _mail(world, "<filed>", _BULK, places=("INBOX",))
    world.choose("school", existing=False)
    world.ms.execute(
        "INSERT INTO email_organize_log (user_id, source_id, signal_url, op, target, "
        "reverse_token) VALUES (%s, %s, %s, 'move', 'Offers', '{}'::jsonb)",
        (_ME, world.sid, world.url("<filed>")),
    )
    world.mark("<same>")
    _mail(world, "<own>", _BULK)
    world.ms.execute("UPDATE signals SET own_folder = 'Family' WHERE title = '<own>'")
    step = _move(world, "school", "<a>")["steps"][0]
    # Read later than "<company>", but it came earlier.
    for mid, day in (("<same>", 2), ("<company>", 3)):
        next(m for m in world.server.mail if m["mid"] == mid)["date"] = datetime(2026, 1, day)

    one = moves.like(_ME, step)
    assert [m["title"] for m in one["mails"]] == ["<same>"]
    assert one["mails"][0]["date"].startswith("2026-01-0")
    out = moves.like(_ME, step, "domain")

    assert [(m["title"], m["files"]) for m in out["mails"]] == [
        ("<company>", False),
        ("<same>", True),
    ]
    assert (out["sender"], out["domain"], out["future"], out["folder"]) == (
        "office@school.example",
        "school.example",
        True,
        "Admin/School",
    )
    assert (out["more"], out["checked"]) == (False, True)

    older = _move(world, "school", "<same>", after_step=step)["steps"][0]
    assert (_step(world, older)["kind"], _step(world, older)["sender"]) == ("older", out["sender"])

    rule = moves.make_rule(_ME, step, "domain")
    assert _rules()[rule] == ("school", {"sender_domain": ["school.example"]})
    assert _step(world, step)["rule_id"] == rule
    assert moves.like(_ME, step)["future"] is False
    assert moves.like(_ME, step, "domain")["future"] is False


def test_a_rule_for_the_address_leaves_the_company_to_be_offered(world):
    _mail(world, "<a>", _BULK)
    step = _move(world, "school", "<a>")["steps"][0]
    moves.make_rule(_ME, step, "sender")
    assert moves.like(_ME, step)["future"] is False
    assert moves.like(_ME, step, "domain")["future"] is True


def test_the_offer_without_a_mailbox_and_without_a_company_or_one_sender(world, monkeypatch):
    _mail(world, "<a>", _BULK, sender="mum@gmail.com")
    _mail(world, "<b>", _BULK, sender="mum@gmail.com")
    _mail(world, "<c>", _BULK, sender="x@other.example")

    def broken(self, *a, **kw):
        raise OSError("gone")

    monkeypatch.setattr(EmailImapSource, "uids_in_inbox", broken)
    step = _move(world, "school", "<a>")["steps"][0]
    out = moves.like(_ME, step)
    assert (out["domain"], out["checked"], [m["title"] for m in out["mails"]]) == (
        None,
        False,
        ["<b>"],
    )
    assert _status(lambda: moves.make_rule(_ME, step, "domain")) == (422, "no_rule_possible")

    two = _move(world, "updates", "<b>", "<c>")["steps"][0]
    out = moves.like(_ME, two)
    assert (out["sender"], out["mails"], out["future"]) == ("", [], False)
    assert _status(lambda: moves.make_rule(_ME, two, "sender")) == (422, "no_rule_possible")


# ---- routes ---------------------------------------------------------------


@pytest.fixture
def client(world, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    import main
    from auth import UserContext
    from authz import require_user
    from routes.api_v1 import email_moves as route

    route.limiter._store.clear()
    main.app.dependency_overrides[require_user] = lambda: UserContext(user_id=_USER.user_id)
    yield TestClient(main.app)
    main.app.dependency_overrides.pop(require_user, None)


def test_routes_answer_valid_invalid_and_foreign_input(world, client):
    _mail(world, "<a>", _BULK)
    base = "/api/v1/me/email/moves"
    body = {"signal_ids": [_sid(world, "<a>")], "to": "school"}

    assert client.post(base, json={**body, "extra": 1}).status_code == 422
    assert client.post(base, json={**body, "signal_ids": []}).status_code == 422
    assert client.post(base, json={**body, "signal_ids": ["x"]}).status_code == 422
    assert client.post(base, json={**body, "to": "nowhere"}).json()["detail"] == {
        "code": "unknown_category"
    }
    moved = client.post(base, json=body)
    assert (moved.status_code, moved.json()["moved"]) == (200, 1)
    step = moved.json()["steps"][0]

    recent = client.get(f"{base}/recent").json()["steps"]
    assert (recent[0]["id"], recent[0]["titles"]) == (step, ["<a>"])
    assert client.get(f"{base}/{step}/like").status_code == 200
    assert client.get(f"{base}/{step}/like?by=domain").status_code == 200
    assert client.get(f"{base}/{step}/like?by=all").status_code == 422
    rule = client.post(f"{base}/{step}/rule", json={"like": "sender"}).json()["rule_id"]
    switched = client.patch(
        f"/api/v1/me/email-classification-rules/{rule}", json={"enabled": False}
    )
    assert switched.json()["rules"][0]["enabled"] is False
    assert (
        client.patch("/api/v1/me/email-classification-rules/no", json={"enabled": True})
    ).status_code == 404
    assert client.post(f"{base}/{step}/dismiss").status_code == 204
    undone = client.post(f"{base}/{step}/undo")
    assert (undone.status_code, undone.json()["undone"]) == (202, 1)
    assert client.post(f"{base}/{step}/undo").status_code == 409

    world.ms.execute("UPDATE email_sort_step SET user_id = 'someone-else'")
    for call in (
        client.get(f"{base}/{step}/like"),
        client.post(f"{base}/{step}/rule", json={"like": "sender"}),
        client.post(f"{base}/{step}/undo"),
        client.post(f"{base}/{step}/dismiss"),
    ):
        assert call.status_code == 404

    world.ms.execute("UPDATE email_sort_step SET user_id = %s, kind = 'app'", (_ME,))
    assert client.post(f"{base}/{step}/undo").json()["detail"] == {"code": "no_undo"}

    codes = {client.get(f"{base}/recent").status_code for _ in range(60)}
    assert codes == {200, 429}


# ---- migration, export, deletion ------------------------------------------


def test_migration_on_a_filled_schema_runs_twice(fresh_db, monkeypatch, tmp_path):
    folder = tmp_path / "migrations"
    shutil.copytree(_MIGRATIONS, folder, ignore=shutil.ignore_patterns("122-*"))
    shutil.copy(_MIGRATIONS.parent / "init.sql", tmp_path)
    kwargs = _conn_kwargs(fresh_db())
    monkeypatch.setenv("POSTGRES_DB", kwargs["dbname"])
    monkeypatch.setenv("LUMOGIS_MIGRATIONS_DIR", str(folder))
    assert db_migrations.main([]) == 0
    ms = PostgresStore(**{k: kwargs[k] for k in ("host", "port", "user", "password", "dbname")})
    ms.execute(
        "INSERT INTO signals (signal_id, user_id, source_id, title, url, email_message_id) "
        "VALUES (%s, 'u', 's', 't', 'imap://s/1/1', E'\\r\\n <a>')",
        (str(uuid.uuid4()),),
    )
    shutil.copy(_MIGRATIONS / "122-email-sort-steps.sql", folder)
    assert db_migrations.main([]) == 0
    ms.execute((folder / "122-email-sort-steps.sql").read_text("utf-8"))

    row = ms.fetch_one("SELECT email_message_id, sorted_by_user FROM signals")
    assert (row["email_message_id"].strip(), row["sorted_by_user"]) == ("<a>", False)
    ms.close()


def test_old_steps_go_and_their_ledger_rows_stay(world):
    _mail(world, "<a>", _BULK)
    world.choose(_BULK)
    world.sweep()
    world.ms.execute("UPDATE email_sort_step SET created_at = NOW() - INTERVAL '31 days'")
    assert moves.recent(_ME) == []
    _check(world)
    assert world.ms.fetch_one("SELECT COUNT(*) AS n FROM email_sort_step")["n"] == 0
    assert [r["op"] for r in world.ledger()] == ["move"]


def test_export_keeps_every_ledger_row_and_import_drops_the_step(world):
    from services import user_export

    _mail(world, "<a>", _BULK)
    world.choose(_BULK)
    world.sweep()
    rows = world.ms.fetch_all("SELECT * FROM email_organize_log")
    assert rows[0]["step_id"] is not None
    assert "email_sort_step" not in user_export._USER_EXPORT_TABLES

    world.ms.execute("DELETE FROM email_organize_log")
    world.ms.execute("DELETE FROM email_sort_step")
    taken = rows[0]["id"]
    rows = json.loads(json.dumps(rows, default=str))  # as an archive holds them
    inserted, skipped = user_export._insert_rows_for_table(world.ms, "email_organize_log", rows)
    assert (inserted, skipped) == (1, 0)
    # A new id from this install's own count, so later rows can't collide with it.
    assert world.ms.fetch_one("SELECT id FROM email_organize_log")["id"] != taken
    _move(world, "updates", "<a>")
    _check(world)
    assert world.server.places("<a>") == ["Updates"]


def test_import_keeps_the_classification_rules(world):
    from services import user_export

    tax.add_sender_rule(_ME, sender="a@x.example", slug="updates")
    rows = world.ms.fetch_all("SELECT * FROM email_classification_rule")
    world.ms.execute("DELETE FROM email_classification_rule")
    rows = json.loads(json.dumps(rows, default=str))
    inserted, skipped = user_export._insert_rows_for_table(
        world.ms, "email_classification_rule", rows
    )
    assert (inserted, skipped) == (1, 0)
    assert list(_rules().values()) == [("updates", {"sender": ["a@x.example"]})]


def test_deleting_the_member_takes_the_steps_and_items(world):
    from services import user_erasure

    _mail(world, "<a>", _BULK)
    _move(world, "updates", "<a>")
    with world.ms.transaction():
        user_erasure._delete_rows(world.ms, _ME)
    for table in ("email_sort_step", "email_sort_step_item"):
        assert world.ms.fetch_one(f"SELECT COUNT(*) AS n FROM {table}")["n"] == 0


# ---- moves in the user's own mail app -------------------------------------


def _notice(world):
    eo._opt_in_cache.clear()
    moves.noticed_tick(world.source)


def _folders(world, *slugs, look=True):
    """Folders Lumogis has, after its first look into them."""
    adapter = eo._adapter_for(world.sid, _ME)
    client = adapter.organize_session()
    for slug in slugs:
        email_folders.folder_for(world.ms, adapter, client, world.sid, _ME, slug)
    if look:
        _notice(world)


def _app_steps(world):
    return [e for e in moves.recent(_ME) if e["kind"] == "app"]


def _own(world, mid):
    return world.ms.fetch_one(
        "SELECT own_folder, sorted_by_user FROM signals WHERE signal_id = %s", (_sid(world, mid),)
    )


@pytest.mark.parametrize("gmail", [True, False])
def test_a_mail_moved_in_the_mail_app_is_sorted_so_and_asked_about(world, gmail):
    world.server.gmail = gmail
    _mail(world, "<a>", _BULK)
    _mail(world, "<b>", _BULK)
    world.household_copy("<a>")
    _folders(world, "school")
    world.server.drag("<a>", "INBOX", "Admin/School")
    world.server.drag("<b>", "INBOX", "Admin/School")
    _notice(world)

    assert _state(world, "<a>")[0] == "school"
    cats = world.ms.fetch_all("SELECT category FROM signals WHERE title = '<a>'")
    assert [c["category"] for c in cats] == ["school", "school"]
    assert dict(_own(world, "<a>")) == {"own_folder": "Admin/School", "sorted_by_user": True}
    assert world.ledger() == []
    [line] = _app_steps(world)
    assert (line["mails"], line["ask"], line["to"], line["sender"]) == (
        2,
        True,
        "school",
        "office@school.example",
    )
    assert tax.list_rules(_ME) == []  # a move never makes a rule by itself

    _notice(world)
    assert len(_app_steps(world)) == 1


def test_a_filed_mail_moved_on_in_the_mail_app_has_its_ledger_row_corrected(world):
    world.server.gmail = True
    _mail(world, "<a>", _BULK)
    world.choose(_BULK)
    world.sweep()
    _folders(world, "school")
    world.server.drag("<a>", "Offers", "Admin/School")
    _notice(world)

    assert _state(world, "<a>")[0] == "school"
    [row] = world.ledger()
    assert (row["target"], row["reverse_token"]["added"]) == ("Admin/School", [])
    assert _own(world, "<a>")["own_folder"] is None
    world.undo()
    assert "INBOX" in world.server.places("<a>")


def test_the_first_look_into_a_folder_does_nothing(world):
    _folders(world, "school", look=False)
    _mail(world, "<a>", _BULK, places=("Admin/School",))
    _notice(world)

    assert _state(world, "<a>")[0] == _BULK
    assert moves.recent(_ME) == []
    _notice(world)
    assert _state(world, "<a>")[0] == _BULK


@pytest.mark.parametrize("gmail", [True, False])
def test_lumogis_own_move_and_labels_are_not_taken_for_the_users(world, gmail):
    world.server.gmail = gmail
    _mail(world, "<a>", _BULK, "school")
    _mail(world, "<b>", _PEOPLE)
    _folders(world, _BULK, "school", "updates")
    world.choose(_BULK, labels=True)
    world.sweep()
    _move(world, "updates", "<b>")
    _check(world)
    _notice(world)

    assert _state(world, "<a>")[0] == _BULK
    assert _state(world, "<b>")[0] == "updates"
    assert _app_steps(world) == []


def test_a_mail_put_back_into_the_users_folder_is_not_noticed(world):
    _mail(world, "<a>", _BULK)
    _folders(world, "school")
    world.server.drag("<a>", "INBOX", "Admin/School")
    _notice(world)
    # To People it stays in the user's folder; the next move takes it out and back.
    _move(world, _PEOPLE, "<a>")
    step = _move(world, "updates", "<a>")["steps"][0]
    _check(world)
    moves.undo(_ME, step)
    _check(world)
    _notice(world)

    assert world.server.places("<a>") == ["Admin/School"]
    assert _state(world, "<a>")[0] == _PEOPLE
    assert len(_app_steps(world)) == 1


def test_a_gmail_label_on_a_mail_in_the_inbox_is_not_a_move(world):
    world.server.gmail = True
    _mail(world, "<a>", _BULK)
    _folders(world, "school")
    world.server.put(world.server.mail[-1], "Admin/School")
    _notice(world)

    assert _state(world, "<a>")[0] == _BULK
    assert moves.recent(_ME) == []


@pytest.mark.parametrize("why", ["rule", "asked"])
def test_the_question_is_asked_once_and_not_when_a_rule_does_it(world, why):
    for mid in ("<a>", "<b>"):
        _mail(world, mid, _BULK)
    _folders(world, "school")
    if why == "rule":
        tax.add_sender_rule(_ME, sender="office@school.example", slug="school")
    world.server.drag("<a>", "INBOX", "Admin/School")
    _notice(world)
    if why == "asked":
        moves.dismiss(_ME, _app_steps(world)[0]["id"])
    world.server.drag("<b>", "INBOX", "Admin/School")
    _notice(world)

    assert [e["ask"] for e in _app_steps(world)] == [False, False]


def test_a_new_uidvalidity_or_another_folder_starts_the_look_afresh(world):
    _mail(world, "<a>", _BULK)
    _folders(world, "school")
    world.server.drag("<a>", "INBOX", "Admin/School")
    world.server.uidvalidity = 101
    _notice(world)
    assert _state(world, "<a>")[0] == _BULK

    world.server.folders["School things"] = ()
    world.answer("school", "School things")
    row = world.ms.fetch_one("SELECT seen_uid FROM email_mailbox_folder WHERE slug = 'school'")
    assert row["seen_uid"] is None


def test_dragged_into_its_own_category_it_is_only_known_where_it_is(world):
    _mail(world, "<a>", "school")
    _folders(world, "school")
    world.server.drag("<a>", "INBOX", "Admin/School")
    _notice(world)

    assert _own(world, "<a>")["own_folder"] == "Admin/School"
    assert moves.recent(_ME) == []
    _move(world, "updates", "<a>")
    _check(world)
    assert world.server.places("<a>") == ["Updates"]


def test_people_a_mail_with_an_open_step_and_a_hidden_one_are_left_alone(world):
    _mail(world, "<a>", _BULK)
    _mail(world, "<hidden>", _BULK)
    world.ms.execute("UPDATE signals SET sender_hidden = TRUE WHERE title = '<hidden>'")
    _folders(world, _PEOPLE, "school", "updates")
    world.server.drag("<a>", "INBOX", "Family & personal")
    world.server.drag("<hidden>", "INBOX", "Admin/School")
    _notice(world)
    assert _state(world, "<a>")[0] == _BULK

    world.choose("updates", existing=False)
    _move(world, "updates", "<a>")
    world.server.drag("<a>", "Family & personal", "Admin/School")
    _notice(world)
    assert _state(world, "<a>")[0] == "updates"
    assert _app_steps(world) == []


def test_the_mail_check_notices_without_any_standing_choice(world):
    _mail(world, "<a>", _BULK)
    _folders(world, "school")
    world.server.drag("<a>", "INBOX", "Admin/School")
    fm._run_organize_tick(world.source)
    assert _state(world, "<a>")[0] == "school"


# ---- repairs --------------------------------------------------------------


@pytest.mark.parametrize("gmail", [True, False])
def test_the_standing_sort_finds_a_move_that_broke_off_before_its_row(world, gmail):
    world.server.gmail = gmail
    _mail(world, "<a>", _BULK)
    world.choose(_BULK)
    world.sweep()
    world.ms.execute("DELETE FROM email_organize_log")  # as if the row was never written

    assert world.sweep()["moved"] == 1
    assert [(r["op"], r["target"]) for r in world.ledger()] == [("move", "Offers")]
    world.undo()
    assert "INBOX" in world.server.places("<a>")


def test_a_second_copy_that_is_gone_is_not_given_the_first_ones_move(world):
    _mail(world, "<a>", _BULK)
    world.choose(_BULK)
    world.sweep()
    uid = world.server.add("<a>")
    world.ms.execute(
        "INSERT INTO signals (signal_id, user_id, source_id, title, url, category, "
        "email_message_id) VALUES (%s, %s, %s, 'copy', %s, %s, '<a>')",
        (str(uuid.uuid4()), _ME, world.sid, f"imap://{world.sid}/100/{uid}", _BULK),
    )
    world.server.mail.pop()
    world.sweep()

    assert len(world.ledger()) == 1


@pytest.mark.parametrize("how", ["fails", "waits"])
def test_no_move_while_a_label_is_still_due(world, monkeypatch, how):
    _mail(world, "<a>", _BULK)
    world.choose(_BULK, labels=True)

    def fail(self, uids, flags):
        raise imaplib.IMAP4.error("NO")

    if how == "fails":
        monkeypatch.setattr(_Client, "add_flags", fail)
        world.sweep()
    else:  # more waiting than one sweep takes
        _mail(world, "<b>", _BULK)
        world.sweep(limit=1)

    mails = ("<a>",) if how == "fails" else ("<a>", "<b>")
    # Whatever has left the inbox got its label first.
    assert all(world.server.flags(m) or world.server.places(m) == ["INBOX"] for m in mails)
    if how == "fails":
        assert (world.server.flags("<a>"), world.server.places("<a>")) == (set(), ["INBOX"])


def test_a_server_without_labels_still_moves(world, monkeypatch):
    for mid in ("<a>", "<b>"):
        _mail(world, mid, _BULK)
    world.choose(_BULK, labels=True)
    monkeypatch.setattr(EmailImapSource, "_supports_keywords", staticmethod(lambda info: False))
    for _ in range(4):
        world.sweep(limit=1)
    assert [world.server.places(m) for m in ("<a>", "<b>")] == [["Offers"], ["Offers"]]


def test_three_mails_that_always_fail_do_not_end_a_clean_up_for_the_rest(world, monkeypatch):
    bad = [f"<bad{i}>" for i in range(3)]
    good = [f"<ok{i:02}>" for i in range(27)]
    # The bad ones have the lowest addresses: numbers 1, 10 and 11.
    for mid in [bad[0], *good[:8], *bad[1:], *good[8:]]:
        _mail(world, mid, _BULK)
    real = _Client.move

    def move(self, uids, target):
        if self._here()[uids[0]]["mid"] in bad:
            raise imaplib.IMAP4.error("NO")
        real(self, uids, target)

    monkeypatch.setattr(_Client, "move", move)
    jid = world.job(*[(m, _BULK) for m in bad + good])
    world.apply(jid, (_BULK, False, True))
    for _ in range(3):
        world.tick()

    assert [m for m in good if world.server.places(m) != ["Offers"]] == []


@pytest.mark.parametrize("gmail", [True, False])
def test_relabelling_that_fails_keeps_the_old_label(world, monkeypatch, gmail):
    world.server.gmail = gmail
    _mail(world, "<a>", _BULK)
    world.apply(world.job(("<a>", _BULK)), (_BULK, True, False))
    world.tick()
    old = _state(world, "<a>")

    def fail(self, uids, labels):
        raise imaplib.IMAP4.error("NO")

    monkeypatch.setattr(_Client, "add_gmail_labels" if gmail else "add_flags", fail)
    world.ms.execute("UPDATE email_cleanup_job SET created_at = NOW() - INTERVAL '1 day'")
    jid = world.job(("<a>", "school"))
    world.apply(jid, ("school", True, False))
    for _ in range(3):
        world.tick()
    assert _state(world, "<a>")[2:] == old[2:]
    assert [r["op"] for r in world.ledger()] == ["label"]


def test_relabelling_swaps_the_label_and_the_new_clean_up_can_undo_it(world):
    _mail(world, "<a>", _BULK)
    world.apply(world.job(("<a>", _BULK)), (_BULK, True, False))
    world.tick()
    world.ms.execute("UPDATE email_cleanup_job SET created_at = NOW() - INTERVAL '1 day'")
    jid = world.job(("<a>", "school"))
    world.apply(jid, ("school", True, False))
    world.tick()
    assert world.server.flags("<a>") == {"Lumogis_school"}

    ec.undo_job(jid, _ME, world.sid, ["label"])
    world.tick()
    assert world.server.flags("<a>") == set()


def test_apply_drops_further_labels_switched_off_since_the_read(world):
    _mail(world, "<a>", _BULK)
    jid = world.job(("<a>", _BULK, "school", "bills_finance"))
    world.ms.execute(
        "INSERT INTO email_category_taxonomy (user_id, slug, label, enabled, sort) "
        "VALUES (%s, 'school', 'School', FALSE, 1)",
        (_ME,),
    )
    config.invalidate_email_taxonomy_cache()
    world.apply(jid, (_BULK, True, False))

    row = world.ms.fetch_one("SELECT extra_labels FROM signals")
    assert row["extra_labels"] == ["bills_finance"]


def test_deleting_a_label_forgets_its_folder_and_question(world):
    tax.put_taxonomy(_ME, TaxonomyPatch(categories=[{"slug": "club", "label": "Club"}]))
    world.server.folders["Admin"] = ()
    _mail(world, "<a>", "club")
    world.choose("club")
    world.mark("<a>")
    world.sweep()
    world.ms.execute(
        "INSERT INTO email_mailbox_folder (source_id, user_id, slug, path, status) "
        "VALUES (%s, %s, 'club', 'Club', 'ask')",
        (world.sid, _ME),
    )
    tax.put_taxonomy(_ME, TaxonomyPatch(categories=[], deletes=["club"]))

    assert "club" not in world.folders()


@pytest.mark.parametrize("flag", [b"\\Trash", b"\\TRASH", b"\\junk"])
def test_folder_marks_are_read_in_any_capitals(flag):
    assert imap_transport._role_for((flag,))[1] is True


def test_folder_list_has_a_time_limit(world, monkeypatch):
    asked = []

    def connect(self, timeout=None):
        asked.append(timeout)
        return _Client(world.server)

    monkeypatch.setattr(EmailImapSource, "_connect", connect)
    routes.get_email_folders_available(world.sid, _USER)
    assert asked == [30]


def test_list_headers_are_read(world):
    assert "LIST-ID PRECEDENCE" in email_imap_source._HEADER_FETCH_KEY
    adapter = eo._adapter_for(world.sid, _ME)
    for header in (b"List-Id: <news.example>", b"Precedence: bulk"):
        data = {b"BODY[HEADER.FIELDS (X)]": header + b"\r\n\r\n"}
        assert email_classifier._has_bulk_header(adapter._parse_headers(data))


# ---- review findings ------------------------------------------------------


def _no_keywords(monkeypatch):
    monkeypatch.setattr(EmailImapSource, "_supports_keywords", staticmethod(lambda info: False))


def test_gmail_move_to_inbox_that_keeps_the_label_is_one_entry(world, monkeypatch):
    world.server.gmail = True
    _mail(world, "<a>", _BULK)
    world.choose(_BULK)
    world.sweep()
    signal_id = _sid(world, "<a>")
    # "Move to inbox" in the Gmail app adds Inbox and keeps the folder's label.
    world.server.put(next(m for m in world.server.mail if m["mid"] == "<a>"), "INBOX")
    _inbox_reader(monkeypatch, world)
    _import(world, "live")

    assert [e["id"] for e in _entries(world, "<a>")] == [signal_id]
    world.sweep()
    assert world.server.places("<a>") == ["INBOX", "Offers"]
    assert world.ledger() == []


def test_gmail_mail_only_labelled_and_archived_is_not_recorded_as_moved(world):
    world.server.gmail = True
    _mail(world, "<a>", "school")
    world.choose("school", labels=True)
    world.sweep()
    next(m for m in world.server.mail if m["mid"] == "<a>")["at"].pop("INBOX")
    world.mark("<a>")
    world.sweep()

    assert [r["op"] for r in world.ledger()] == ["label"]


def test_dragged_into_its_categorys_folder_while_the_row_names_an_older_one(world):
    _mail(world, "<a>", _BULK)
    world.choose(_BULK)
    world.sweep()
    world.server.folders["Deals"] = ()
    world.answer(_BULK, "Deals")
    _notice(world)
    world.server.drag("<a>", "Offers", "Deals")
    _notice(world)

    assert [r["target"] for r in world.ledger()] == ["Deals"]


def test_dragged_back_into_the_users_folder_after_a_move_is_followed(world):
    _mail(world, "<a>", _BULK)
    _folders(world, "school", "updates")
    world.server.drag("<a>", "INBOX", "Admin/School")
    _notice(world)
    _move(world, "updates", "<a>")
    _check(world)
    _notice(world)
    world.server.drag("<a>", "Updates", "Admin/School")
    _notice(world)

    assert _state(world, "<a>")[0] == "school"
    assert world.ledger() == []
    assert _own(world, "<a>")["own_folder"] == "Admin/School"
    _move(world, "updates", "<a>")
    _check(world)
    assert world.server.places("<a>") == ["Updates"]


def test_refused_labels_do_not_hold_up_a_move(world, monkeypatch):
    world.choose(_BULK, labels=True)
    for i in range(60):  # never filed, and their label is refused at every check
        _mail(world, f"<old{i}>", "updates")
    _mail(world, "<a>", _BULK)
    _no_keywords(monkeypatch)
    world.sweep(limit=1)

    assert world.server.places("<a>") == ["Offers"]


def test_a_move_on_a_server_without_labels_is_done(world, monkeypatch):
    _mail(world, "<a>", _PEOPLE)
    world.choose("updates", labels=True, existing=False)
    _no_keywords(monkeypatch)
    step = _move(world, "updates", "<a>")["steps"][0]
    _check(world)

    assert world.server.places("<a>") == ["Updates"]
    assert _items(world, step) == ["done"]


def _move_the_other_during_the_first_write(world, monkeypatch):
    """The user moves the second mail to People while the check works on the first."""
    real, moved = eo._safe_apply, []

    def apply(adapter, **kw):
        if not moved:
            moved.append("<b>" if kw["signal_url"] == world.url("<a>") else "<a>")
            _move(world, _PEOPLE, moved[0])
        return real(adapter, **kw)

    monkeypatch.setattr(eo, "_safe_apply", apply)
    return moved


def test_a_mail_moved_while_the_sweep_works_is_not_filed_the_old_way(world, monkeypatch):
    _mail(world, "<a>", _BULK)
    _mail(world, "<b>", _BULK)
    world.choose(_BULK)
    moved = _move_the_other_during_the_first_write(world, monkeypatch)
    world.sweep()

    assert world.server.places(moved[0]) == ["INBOX"]
    assert [r["target"] for r in world.ledger()] == ["Offers"]


def test_a_mail_moved_while_a_clean_up_works_is_not_filed_the_old_way(world, monkeypatch):
    _mail(world, "<a>", _BULK)
    _mail(world, "<b>", _BULK)
    jid = world.job(("<a>", _BULK), ("<b>", _BULK))
    world.apply(jid, (_BULK, False, True))
    moved = _move_the_other_during_the_first_write(world, monkeypatch)
    summary = world.tick()

    assert world.server.places(moved[0]) == ["INBOX"]
    assert [r["target"] for r in world.ledger()] == ["Offers"]
    assert summary["not_changed"] == 0


def test_an_undo_with_nothing_to_undo_is_not_used_up(world):
    _mail(world, "<a>", _BULK)
    first = _move(world, "school", "<a>")["steps"][0]
    second = _move(world, "updates", "<a>")["steps"][0]

    out = moves.undo(_ME, first)
    assert (out["undone"], out["kept"]) == (0, 1)
    assert _step(world, first)["state"] == "done"
    moves.undo(_ME, second)
    assert moves.undo(_ME, first)["undone"] == 1
    assert _state(world, "<a>")[0] == _BULK


def test_an_automatic_step_with_nothing_to_undo_can_be_undone_later(world):
    _mail(world, "<a>", _BULK)
    world.choose(_BULK)
    world.sweep()
    [line] = moves.recent(_ME)
    later = _move(world, "updates", "<a>")["steps"][0]
    _check(world)

    assert moves.undo(_ME, line["id"])["undone"] == 0
    assert _items(world, line["id"]) == []
    moves.undo(_ME, later)
    _check(world)
    assert moves.undo(_ME, line["id"])["undone"] == 1
    _check(world)
    assert world.server.places("<a>") == ["INBOX"]


def test_another_members_ledger_rows_are_not_used(world):
    url = _mail(world, "<a>", _PEOPLE)
    for op in ("move", "label"):
        world.ms.execute(
            "INSERT INTO email_organize_log (user_id, source_id, signal_url, op, target, "
            "reverse_token) VALUES ('u2', %s, %s, %s, 'Theirs', '{}'::jsonb)",
            (world.sid, url, op),
        )

    assert moves._active_move(world.ms, url, _ME) is None
    assert ec._active_label(world.ms, url, _ME) is None


def test_import_takes_ledger_and_folder_rows_of_the_members_own_mailboxes_only(
    world, monkeypatch, tmp_path
):
    import io
    import zipfile
    from unittest.mock import MagicMock

    from services import user_export

    monkeypatch.setattr(config, "get_vector_store", MagicMock)
    monkeypatch.setattr(config, "get_embedder", MagicMock)
    monkeypatch.setattr(user_export, "_USER_EXPORT_DIR", tmp_path)
    url = _mail(world, "<a>", _BULK)
    world.choose(_BULK)
    world.sweep()
    data, _name = user_export.export_user(_ME)

    theirs = str(uuid.uuid4())
    world.ms.execute("DELETE FROM sources")
    world.ms.execute("DELETE FROM signals")
    world.ms.execute(
        "INSERT INTO sources (id, user_id, name, source_type, url, extraction_method) "
        "VALUES (%s, 'u2', 'Theirs', 'imap', 'imap://theirs', 'imap_metadata')",
        (theirs,),
    )

    def forged(table, rows):
        first = rows[0]
        if table == "email_mailbox_folder":
            return rows + [{**first, "source_id": theirs}]
        return rows + [
            {**first, "source_id": theirs, "signal_url": f"imap://{theirs}/100/1"},
            {**first, "signal_url": f"imap://{theirs}/100/2"},
        ]

    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as old, zipfile.ZipFile(out, "w") as new:
        manifest = json.loads(old.read("manifest.json"))
        for name in old.namelist():
            content = old.read(name)
            table = name.removeprefix("postgres/").removesuffix(".json")
            if table in ("email_mailbox_folder", "email_organize_log"):
                rows = forged(table, json.loads(content))
                content = json.dumps(rows)
                next(s for s in manifest["sections"] if s["name"] == name)["row_count"] = len(rows)
            if name != "manifest.json":
                new.writestr(name, content)
        new.writestr("manifest.json", json.dumps(manifest))
    archive = tmp_path / "forged.zip"
    archive.write_bytes(out.getvalue())

    receipt = user_export.import_user(archive, "new@home.lan", "correct-horse-battery-1")

    for table in ("email_organize_log", "email_mailbox_folder"):
        rows = world.ms.fetch_all(f"SELECT source_id::text AS source_id FROM {table}")
        assert [r["source_id"] for r in rows] == [world.sid], table
    assert world.ledger()[0]["target"] == "Offers"
    source = world.ms.fetch_one("SELECT * FROM sources WHERE user_id <> 'u2'")
    assert source["organize_folder_categories"] == [_BULK]  # the mailbox came with its choices
    assert world.ms.fetch_one("SELECT signal_url FROM email_organize_log")["signal_url"] == url
    assert receipt.leaf_pk_collisions_per_table["email_organize_log"] == 2


@pytest.mark.parametrize("senders", [1, 2])
def test_older_mail_of_a_company_keeps_its_own_sender(world, senders):
    _mail(world, "<a>", _BULK)
    _mail(world, "<b>", _BULK, sender="head@school.example")
    _mail(world, "<c>", _BULK, sender="head@school.example" if senders == 1 else "x@school.example")
    step = _move(world, "school", "<a>")["steps"][0]
    older = _move(world, "school", "<b>", "<c>", after_step=step)["steps"][0]

    assert _step(world, older)["sender"] == ("head@school.example" if senders == 1 else "")
