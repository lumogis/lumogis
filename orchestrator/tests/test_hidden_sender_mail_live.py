# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Mail from a hidden sender is stored, found by search, and shown nowhere else (LUM-824).

Runs the real queries against a fully migrated throwaway Postgres, because the
promise is about what each surface's SQL returns, which a fake store cannot say.
Each surface is asked twice: while the sender is hidden, and after the rule is
cleared. The second answer proves the first was not empty for another reason.
"""

# ruff: noqa: F811  (fixtures imported from _fresh_db are used as test parameters)

from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pathlib import Path
from types import SimpleNamespace

import db_migrations
import pytest
from adapters.postgres_store import PostgresStore
from auth import UserContext
from models.signals import Signal
from services.email_attachments import AttachmentMeta
from tests._fresh_db import _conn_kwargs
from tests._fresh_db import fresh_db  # noqa: F401 — fixture
from tests._fresh_db import superuser  # noqa: F401 — fixture

import config
from services import email_attachment_ingest
from services import email_recipients
from services import email_sender_rules
from services import email_sorter
from services import signal_processor

_MIGRATIONS = Path(__file__).resolve().parent.parent.parent / "postgres" / "migrations"
_ME = "u1"
_SENDER = "shop@retailer.example"
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def ms(fresh_db, monkeypatch):
    kwargs = _conn_kwargs(fresh_db())
    monkeypatch.setenv("POSTGRES_DB", kwargs["dbname"])
    monkeypatch.setenv("LUMOGIS_MIGRATIONS_DIR", str(_MIGRATIONS))
    assert db_migrations.main([]) == 0
    store = PostgresStore(**{k: kwargs[k] for k in ("host", "port", "user", "password", "dbname")})
    monkeypatch.setattr(config, "get_metadata_store", lambda: store)
    monkeypatch.setattr(signal_processor.hooks, "fire_background", lambda *a, **k: None)
    monkeypatch.setattr(
        signal_processor, "_call_llm", lambda *a, **k: pytest.fail("hidden mail reached the model")
    )
    monkeypatch.setattr(
        email_sorter, "_ask_model", lambda *a: pytest.fail("hidden mail reached the model")
    )
    # Extractors register at app start, which a test never runs.
    monkeypatch.setattr(email_attachment_ingest, "ingestible_extensions", lambda: [".pdf"])
    email_sender_rules.invalidate_cache()
    yield store
    email_sender_rules.invalidate_cache()


@pytest.fixture
def source_id(ms):
    sid = str(uuid.uuid4())
    ms.execute(
        "INSERT INTO sources (id, user_id, name, source_type, url, extraction_method, "
        "attachment_ingest_enabled, attachment_ingest_since) "
        "VALUES (%s, %s, 'Mail', 'imap', 'imaps://mail.example', 'imap_full_ingest', TRUE, %s)",
        (sid, _ME, _EPOCH),
    )
    return sid


def _signal(source_id: str, *, uid: int = 1) -> Signal:
    return Signal(
        signal_id=str(uuid.uuid4()),
        source_id=source_id,
        title="Your invoice is overdue",
        url=f"imap://{source_id}/100/{uid}",
        published_at=None,
        content_summary="",
        raw_content="The washing machine warranty runs until March.",
        entities=[],
        topics=[],
        importance_score=0.0,
        relevance_score=0.0,
        notified=False,
        created_at=datetime.now(timezone.utc),
        source_type="imap",
        headers={"From": f"Retailer <{_SENDER}>", "Subject": "Your invoice is overdue"},
        attachments=[
            AttachmentMeta(
                part_index=1, filename="invoice.pdf", mime_type="application/pdf", size_bytes=9
            )
        ],
    )


def _ingest(source_id: str, *, uid: int = 1) -> str:
    signal = _signal(source_id, uid=uid)
    signal_processor.process_signal(signal, user_id=_ME)
    return signal.signal_id


def _surfaces(ms, source_id: str) -> dict[str, int]:
    """How many messages each surface shows."""
    from actions.handlers.smtp_send import _is_first_contact
    from routes.signals import list_signals
    from signals import digest

    from services import email_organize
    from services import triage_surfacing

    # Make the message important, so only the hidden mark can keep it out.
    ms.execute("UPDATE signals SET importance_score = 0.99, category = 'finance'")
    listing = list_signals(
        topic=None,
        entity=None,
        source_id=None,
        source_type="imap",
        min_relevance_score=None,
        scope=None,
        triaged=None,
        triaged_before=None,
        limit=20,
        user=UserContext(user_id=_ME, allows_shared=True),
    )
    since = datetime.now(timezone.utc) - timedelta(days=1)
    return {
        "lanes": len(listing["signals"]),
        "needs_you": triage_surfacing.count_needs_you_email(_ME),
        "digest_users": len(digest._fetch_active_user_ids(since)),
        "digest": len(digest._fetch_top_signals_for_user(_ME, since)),
        "organize": len(
            email_organize._pending_for_op(
                ms, source_id=source_id, op="move", since=_EPOCH, limit=10
            )
        ),
        "attachments": len(email_attachment_ingest.candidates_for_user(user_id=_ME)),
        "known_sender": int(not _is_first_contact(_ME, [_SENDER])),
        "recipients": len(email_recipients.suggest_recipients(_ME, "retailer")),
    }


def _search(q: str) -> list[dict]:
    from services import email_search

    user = UserContext(user_id=_ME, allows_shared=True)
    return email_search.search_email(user, q, fields="all", source_id=None, limit=10)["hits"]


def test_hidden_mail_is_searchable_unseen_and_comes_back(ms, source_id):
    email_sender_rules.set_rule(_ME, source_id, _SENDER)
    signal_id = _ingest(source_id)

    for query in ("overdue", _SENDER, "washing machine"):
        hits = _search(query)
        assert [(str(h["signal_id"]), h["sender_hidden"]) for h in hits] == [(signal_id, True)]
    hidden = _surfaces(ms, source_id)
    assert hidden == dict.fromkeys(hidden, 0)

    assert email_sender_rules.clear_rule(_ME, source_id, _SENDER) == 1

    shown = _surfaces(ms, source_id)
    assert shown == dict.fromkeys(shown, 1)
    assert _search("overdue")[0]["sender_hidden"] is False


def test_clearing_one_rule_leaves_other_hidden_mail_alone(ms, source_id):
    email_sender_rules.set_rule(_ME, source_id, _SENDER)
    email_sender_rules.set_rule(_ME, source_id, "other@x.example")
    _ingest(source_id)

    email_sender_rules.clear_rule(_ME, source_id, "other@x.example")

    assert _search("overdue")[0]["sender_hidden"] is True


def test_a_rule_cleared_behind_the_cache_does_not_strand_the_message(ms, source_id, monkeypatch):
    """Another process cleared the rule and this one still has it cached."""
    monkeypatch.setattr(email_sender_rules, "should_suppress", lambda *a: True)

    _ingest(source_id)

    assert _search("overdue")[0]["sender_hidden"] is False


@pytest.mark.parametrize("bulk", [False, True])
@pytest.mark.parametrize("status, still_hidden", [("needs_you", False), ("done", True)])
def test_asking_to_see_a_hidden_message_shows_that_one_only(
    ms, source_id, status, still_hidden, bulk
):
    from visibility import visible_filter

    from services import signal_triage

    email_sender_rules.set_rule(_ME, source_id, _SENDER)
    picked, other = _ingest(source_id, uid=1), _ingest(source_id, uid=2)

    if bulk:
        clause, params = visible_filter(UserContext(user_id=_ME, allows_shared=True))
        signal_triage.set_triage_bulk(
            _ME, [picked], status, None, visible_clause=clause, visible_params=tuple(params)
        )
    else:
        signal_triage.set_triage(_ME, picked, status, None)

    state = {str(h["signal_id"]): h["sender_hidden"] for h in _search("overdue")}
    assert state == {picked: still_hidden, other: True}


def test_mail_saved_while_hiding_is_being_stopped_is_not_stranded(ms, source_id):
    """The message is being written when the rule goes; it must not stay hidden."""
    email_sender_rules.set_rule(_ME, source_id, _SENDER)
    clearing = threading.Thread(
        target=email_sender_rules.clear_rule, args=(_ME, source_id, _SENDER)
    )

    with ms.transaction():
        _ingest(source_id)
        clearing.start()
        deadline = time.monotonic() + 10
        while clearing.is_alive() and time.monotonic() < deadline:
            if ms.fetch_one("SELECT 1 AS waiting FROM pg_locks WHERE NOT granted LIMIT 1"):
                break
            time.sleep(0.02)
    clearing.join(timeout=10)

    assert not clearing.is_alive()
    assert _search("overdue")[0]["sender_hidden"] is False


def _me() -> UserContext:
    return UserContext(user_id=_ME, allows_shared=True)


@pytest.fixture
def other_source(ms, monkeypatch):
    """A second mailbox, so each test can see that removal touches only one."""
    from services import document_purge

    monkeypatch.setattr(document_purge, "purge_source_documents", lambda **kw: (0, []))
    sid = str(uuid.uuid4())
    ms.execute(
        "INSERT INTO sources (id, user_id, name, source_type, url) "
        "VALUES (%s, %s, 'Other', 'imap', 'imaps://other.example')",
        (sid, _ME),
    )
    return sid


def _hidden_by_mailbox() -> dict[str, bool]:
    return {h["source_id"]: h["sender_hidden"] for h in _search("overdue")}


@pytest.mark.parametrize("choice", [{}, {"show_hidden_mail": True}])
def test_removing_a_mailbox_keeps_its_mail_hidden_unless_asked(ms, source_id, other_source, choice):
    from routes.signals import delete_source

    for sid in (source_id, other_source):
        email_sender_rules.set_rule(_ME, sid, _SENDER)
        _ingest(sid)

    delete_source(source_id, user=_me(), **choice)

    assert _hidden_by_mailbox() == {source_id: not choice, other_source: True}
    lanes = _surfaces(ms, source_id)["lanes"]
    assert lanes == (1 if choice else 0)


@pytest.mark.parametrize("choice", [{}, {"show_hidden_mail": True}])
def test_a_removed_mailbox_does_not_put_a_hidden_sender_in_the_composer(ms, source_id, choice):
    """The sender rules go with the mailbox, so only the mark on the message is left."""
    from routes.signals import delete_source

    email_sender_rules.set_rule(_ME, source_id, _SENDER)
    _ingest(source_id)

    delete_source(source_id, user=_me(), **choice)

    found = email_recipients.suggest_recipients(_ME, "retailer")
    assert [r.address for r in found] == ([_SENDER] if choice else [])


def test_hidden_mail_of_a_removed_mailbox_can_be_brought_back(ms, source_id, other_source):
    from routes.signals import delete_source

    for sid in (source_id, other_source):
        email_sender_rules.set_rule(_ME, sid, _SENDER)
    _ingest(source_id, uid=1)
    ms.execute("UPDATE sources SET name = 'Renamed' WHERE id = %s", (source_id,))
    _ingest(source_id, uid=2)
    _ingest(other_source)
    delete_source(source_id, user=_me())

    rows = {r["source_id"]: r for r in email_sender_rules.hidden_mail(_ME)}
    assert rows == {
        source_id: {"source_id": source_id, "name": "Renamed", "count": 2, "removed": True},
        other_source: {"source_id": other_source, "name": "Other", "count": 1, "removed": False},
    }
    assert email_sender_rules.hidden_mail("someone-else") == []

    # Neither another person nor a mailbox that still exists can be shown this way.
    assert email_sender_rules.show_mail_of_removed_mailbox("someone-else", source_id) == 0
    assert email_sender_rules.show_mail_of_removed_mailbox(_ME, other_source) == 0
    assert _hidden_by_mailbox() == {source_id: True, other_source: True}

    assert email_sender_rules.show_mail_of_removed_mailbox(_ME, source_id) == 2
    assert _hidden_by_mailbox() == {source_id: False, other_source: True}
    assert [r["source_id"] for r in email_sender_rules.hidden_mail(_ME)] == [other_source]


def test_mail_saved_while_its_mailbox_is_being_removed_stays_hidden(ms, source_id, other_source):
    """The removal is not committed yet, so the save still sees the mailbox and waits."""
    email_sender_rules.set_rule(_ME, source_id, _SENDER)
    assert email_sender_rules.should_suppress(_ME, source_id, _SENDER)  # cached, as in a poll
    saving = threading.Thread(target=_ingest, args=(source_id,))

    with ms.transaction():
        ms.execute("DELETE FROM sources WHERE id = %s", (source_id,))
        saving.start()
        waited = False
        deadline = time.monotonic() + 10
        while saving.is_alive() and not waited and time.monotonic() < deadline:
            waited = bool(ms.fetch_one("SELECT 1 AS w FROM pg_locks WHERE NOT granted LIMIT 1"))
            time.sleep(0.02)
    saving.join(timeout=10)

    assert waited and not saving.is_alive()
    assert _hidden_by_mailbox() == {source_id: True}


@pytest.mark.parametrize("sync", ["metadata", "full_ingest", "backfill", "clean_up"])
def test_a_running_sync_stops_when_its_mailbox_is_removed(ms, source_id, monkeypatch, sync):
    """The hide rules are gone by then, so the next message would be shown."""
    from adapters import email_imap_source
    from signals import feed_monitor

    from services import email_cleanup
    from services import ingest

    batch = [_signal(source_id, uid=uid) for uid in (1, 2)]
    adapter = SimpleNamespace(
        result_cursor="100:2",
        poll=lambda **kw: batch,
        fetch_bodies=lambda uids: {},
        backfill_slice=lambda **kw: (100, batch, None, False),
    )
    monkeypatch.setattr(email_imap_source, "EmailImapSource", lambda source: adapter)
    monkeypatch.setattr(email_cleanup.eo, "_adapter_for", lambda *a: adapter)
    monkeypatch.setattr(ingest, "ingest_external_document", lambda **kw: None)
    email_sender_rules.set_rule(_ME, source_id, _SENDER)
    save, saved = signal_processor.process_signal, []

    def save_then_remove_mailbox(raw, **kw):
        signal = save(raw, **kw)
        saved.append(raw.url)
        ms.execute("DELETE FROM sources WHERE id = %s", (source_id,))
        email_sender_rules.invalidate_cache()  # as when the cached rules expire
        return signal

    monkeypatch.setattr(feed_monitor, "process_signal", save_then_remove_mailbox)
    monkeypatch.setattr(signal_processor, "process_signal", save_then_remove_mailbox)
    source = SimpleNamespace(id=source_id, user_id=_ME, name="Mail")
    window = {"backfill_max_uid": 2, "backfill_uidvalidity": 100, "backfill_cursor": 0}

    if sync == "metadata":
        feed_monitor._poll_email_source(source)
    elif sync == "full_ingest":
        feed_monitor._poll_email_ingest_source(source)
    elif sync == "backfill":
        feed_monitor._run_backfill_slice(source, adapter, {"import_since": _EPOCH, **window})
    else:
        job = {"id": 1, "window_start": None, "window_end": None, **window}
        email_cleanup._run_window_backfill(ms, source, job)

    assert saved == [batch[0].url]
    assert [h["sender_hidden"] for h in _search("overdue")] == [True]


def test_weekly_review_leaves_hidden_mail_out(ms, source_id, monkeypatch, tmp_path):
    from services import routines

    monkeypatch.setattr(routines, "_OUTBOX", tmp_path)
    monkeypatch.setattr(routines.task_models, "resolve_task_model", lambda *a, **k: None)
    monkeypatch.setattr("services.privacy_mode.resolve_job_model", lambda *a, **k: None)

    def titles() -> list[str]:
        review = json.loads(Path(routines._run_weekly_review(user_id=_ME)).read_text())
        return [s["title"] for s in review["top_signals"]]

    email_sender_rules.set_rule(_ME, source_id, _SENDER)
    _ingest(source_id)
    assert titles() == []

    email_sender_rules.clear_rule(_ME, source_id, _SENDER)
    assert titles() == ["Your invoice is overdue"]


def test_clean_up_leaves_hidden_mail_out(ms, source_id, monkeypatch):
    from services import email_cleanup

    url = f"imap://{source_id}/100/1"
    # A subject no built-in rule fits, so only the model could sort it.
    raw = _signal(source_id)
    raw.title = raw.headers["Subject"] = "Hello"
    adapter = SimpleNamespace(backfill_slice=lambda **kw: (100, [raw], None, False))
    asked = []
    monkeypatch.setattr(
        "services.email_classifier.require_local_model", lambda *a, **k: "local-model"
    )
    monkeypatch.setattr(signal_processor, "_input_budget", lambda *a: 1000)
    monkeypatch.setattr(email_cleanup.eo, "_adapter_for", lambda *a: adapter)
    source = SimpleNamespace(id=source_id, user_id=_ME)

    def picked_up() -> list[str]:
        job = ms.fetch_one(
            "INSERT INTO email_cleanup_job (user_id, source_id, kind, state, "
            "backfill_max_uid, backfill_uidvalidity) "
            "VALUES (%s, %s, 'window', 'backfilling', 1, 100) RETURNING *",
            (_ME, source_id),
        )
        email_cleanup._run_window_backfill(ms, source, job)
        ms.execute("UPDATE email_cleanup_job SET state = 'done' WHERE id = %s", (job["id"],))
        rows = ms.fetch_all(
            "SELECT signal_url FROM email_cleanup_item WHERE job_id = %s", (job["id"],)
        )
        return [r["signal_url"] for r in rows]

    email_sender_rules.set_rule(_ME, source_id, _SENDER)
    _ingest(source_id)
    monkeypatch.setattr(signal_processor, "_call_llm", lambda *a, **k: asked.append(a) or {})
    # The mail is stored by now, so the model is only asked how to sort it.
    monkeypatch.setattr(email_sorter, "_ask_model", lambda *a: asked.append(a))
    assert picked_up() == []
    assert asked == []

    email_sender_rules.clear_rule(_ME, source_id, _SENDER)
    assert picked_up() == [url]
    assert len(asked) == 1


def _poll_full_ingest(source_id: str, monkeypatch) -> list[str]:
    """One full-messages poll of one message; returns what went into document search."""
    from adapters import email_imap_source
    from signals import feed_monitor

    from services import ingest

    raw = _signal(source_id)
    adapter = SimpleNamespace(
        result_cursor="100:1",
        poll=lambda **kw: [raw],
        fetch_bodies=lambda uids: {1: "The washing machine warranty runs until March."},
    )
    taken: list[str] = []
    monkeypatch.setattr(email_imap_source, "EmailImapSource", lambda source: adapter)
    monkeypatch.setattr(
        ingest, "ingest_external_document", lambda **kw: taken.append(kw["content"])
    )
    feed_monitor._poll_email_ingest_source(SimpleNamespace(id=source_id, user_id=_ME, name="Mail"))
    return taken


def test_hidden_mail_of_a_full_messages_mailbox_stays_out_of_document_search(
    ms, source_id, monkeypatch
):
    email_sender_rules.set_rule(_ME, source_id, _SENDER)

    assert _poll_full_ingest(source_id, monkeypatch) == []
    assert [h["sender_hidden"] for h in _search("washing machine")] == [True]


def test_a_rule_cleared_behind_the_cache_still_indexes_the_full_message(ms, source_id, monkeypatch):
    """The message is stored as not hidden, so it goes to document search like any other."""
    monkeypatch.setattr(email_sender_rules, "should_suppress", lambda *a: True)
    monkeypatch.setattr(signal_processor, "_call_llm", lambda *a, **k: {})

    assert len(_poll_full_ingest(source_id, monkeypatch)) == 1


def test_hidden_mail_sends_no_alert_hook_or_embedding(ms, source_id, monkeypatch):
    seen: list[str] = []
    monkeypatch.setenv("SIGNAL_RELEVANCE_THRESHOLD", "0")
    monkeypatch.setattr(signal_processor, "_call_llm", lambda *a, **k: {})
    monkeypatch.setattr(email_sorter, "_ask_model", lambda *a: None)
    monkeypatch.setattr(signal_processor, "_notify", lambda s: bool(seen.append("alert")))
    monkeypatch.setattr(
        signal_processor.hooks, "fire_background", lambda event, **k: seen.append(event)
    )
    monkeypatch.setattr(config, "get_embedder", lambda: SimpleNamespace(embed=lambda t: [0.0]))
    monkeypatch.setattr(
        config,
        "get_vector_store",
        lambda: SimpleNamespace(upsert=lambda **k: seen.append("embedding")),
    )

    email_sender_rules.set_rule(_ME, source_id, _SENDER)
    _ingest(source_id)
    assert seen == []

    # The control: once the rule is gone the same message does all three.
    email_sender_rules.clear_rule(_ME, source_id, _SENDER)
    _ingest(source_id, uid=2)
    assert seen == [
        "alert",
        signal_processor.Event.SIGNAL_RECEIVED,
        "embedding",
    ]
