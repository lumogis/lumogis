# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""One member's mailbox stays closed to another: real Postgres, real schema.

Alice owns a mailbox with one mail in it; Bob is a second member. Each path
that can reach that mailbox is run for both. The ownership check is never
stubbed. Looking up mailbox credentials and opening a socket, IMAP or SMTP
connection are replaced by a tripwire: it must fire for Alice (the path does go
to the mailbox) and must never fire for Bob.
"""

# ruff: noqa: F811  (fixtures imported from _fresh_db are used as test parameters)

from __future__ import annotations

import imaplib
import smtplib
import socket
import uuid
from pathlib import Path
from types import SimpleNamespace

import db_migrations
import pytest
from actions.errors import PermanentActionError
from actions.handlers import imap_writeback
from actions.handlers import smtp_send
from actions.registry import get_action
from adapters.postgres_store import PostgresStore
from auth import UserContext
from fastapi import HTTPException
from routes.api_v1 import email_send
from routes.api_v1 import email_signature as signature_routes
from tests._fresh_db import _conn_kwargs
from tests._fresh_db import fresh_db  # noqa: F401 — fixture
from tests._fresh_db import superuser  # noqa: F401 — fixture

import config
from services import email_attachment_ingest
from services import email_classifier
from services import email_credentials
from services import email_organize
from services import email_quote
from services import email_reply_draft
from services import local_llm_task

_MIGRATIONS = Path(__file__).resolve().parents[3] / "postgres" / "migrations"
_OWNER = "alice"
_OTHER = "bob"


@pytest.fixture
def store(fresh_db, monkeypatch):
    kwargs = _conn_kwargs(fresh_db())
    monkeypatch.setenv("POSTGRES_DB", kwargs["dbname"])
    monkeypatch.setenv("LUMOGIS_MIGRATIONS_DIR", str(_MIGRATIONS))
    assert db_migrations.main([]) == 0
    s = PostgresStore(**{k: kwargs[k] for k in ("host", "port", "user", "password", "dbname")})
    monkeypatch.setattr(config, "get_metadata_store", lambda: s)
    yield s
    s.close()


@pytest.fixture
def mail(store):
    """Alice's mailbox with one mail in it."""
    source_id, signal_id = str(uuid.uuid4()), str(uuid.uuid4())
    store.execute(
        "INSERT INTO sources (id, user_id, name, source_type, url, category) "
        "VALUES (%s, %s, 'Mail', 'imap', 'imap://imap.example.com:993/alice', 'email')",
        (source_id, _OWNER),
    )
    store.execute(
        "INSERT INTO signals (signal_id, user_id, source_id, title, url, from_addr) "
        "VALUES (%s, %s, %s, 'Sports day', %s, 'carol@example.com')",
        (signal_id, _OWNER, source_id, f"imap://{source_id}/100/1"),
    )
    return SimpleNamespace(source_id=source_id, signal_id=signal_id)


class _Reached(Exception):
    pass


@pytest.fixture
def reached(store, monkeypatch):
    """Every attempt to get at a mailbox. A list, because some paths swallow errors."""
    attempts: list[str] = []

    def tripwire(name):
        def stop(*args, **kwargs):
            attempts.append(name)
            raise _Reached(name)

        return stop

    monkeypatch.setattr(email_credentials, "load_connection", tripwire("imap credentials"))
    monkeypatch.setattr(email_credentials, "load_smtp_connection", tripwire("smtp credentials"))
    monkeypatch.setattr(imaplib.IMAP4, "__init__", tripwire("imap"))
    monkeypatch.setattr(smtplib.SMTP, "__init__", tripwire("smtp"))
    # libpq does not use Python sockets, so Postgres is not affected.
    monkeypatch.setattr(socket.socket, "connect", tripwire("socket"))
    monkeypatch.setattr(socket, "create_connection", tripwire("socket"))
    monkeypatch.setattr(email_classifier, "require_local_model", lambda *a, **k: "local")
    monkeypatch.setattr(local_llm_task, "run_bounded_completion", lambda *a, **k: "Sure.")
    return attempts


def _request(user_id):
    return SimpleNamespace(state=SimpleNamespace(user=UserContext(user_id=user_id)))


def _assert_404(call):
    with pytest.raises(HTTPException) as exc:
        call()
    assert exc.value.status_code == 404


def _assert_refused(call):
    with pytest.raises(PermanentActionError) as exc:
        call()
    assert exc.value.code == "not_found"


def test_load_owned_source_is_for_the_owner_only(mail):
    source = imap_writeback._load_owned_source(mail.source_id, _OWNER)
    assert (source.id, source.user_id) == (mail.source_id, _OWNER)

    _assert_refused(lambda: imap_writeback._load_owned_source(mail.source_id, _OTHER))


@pytest.mark.parametrize(
    ("route", "model"),
    [
        (email_send.body, email_send.BodyRequest),
        (email_send.reply_draft, email_send.ReplyDraftRequest),
        (email_send.quote, email_send.QuoteRequest),
        (email_send.reply_all, email_send.ReplyAllRequest),
    ],
    ids=["body", "reply-draft", "quote", "reply-all"],
)
def test_reading_routes_refuse_another_member(mail, reached, route, model):
    request = model(signal_id=mail.signal_id)

    _assert_404(lambda: route(request, _request(_OTHER)))
    assert reached == []

    route(request, _request(_OWNER))
    assert reached


@pytest.mark.parametrize(
    "service",
    [email_reply_draft.suggest_reply_draft, email_quote.build_quote],
    ids=["draft", "quote"],
)
def test_draft_and_quote_services_answer_empty_to_another_member(mail, reached, service):
    assert service(mail.signal_id, user_id=_OTHER) == ""
    assert reached == []

    service(mail.signal_id, user_id=_OWNER)
    assert reached


def test_another_member_cannot_send_a_reply(mail, reached):
    payload = {"signal_id": mail.signal_id, "body": "Yes"}

    _assert_refused(lambda: smtp_send._email_reply(payload, user_id=_OTHER))
    assert reached == []

    with pytest.raises(_Reached):
        smtp_send._email_reply(payload, user_id=_OWNER)


def test_another_member_cannot_move_the_mail(mail, reached):
    move = get_action("imap_move").handler
    payload = {"signal_id": mail.signal_id, "target": "Archive"}

    _assert_refused(lambda: move(payload, user_id=_OTHER))
    assert reached == []

    with pytest.raises(_Reached):
        move(payload, user_id=_OWNER)


@pytest.mark.parametrize(
    "adapter_for",
    [email_attachment_ingest._adapter_for, email_organize._adapter_for],
    ids=["attachment-filing", "organize"],
)
def test_background_jobs_get_no_adapter_for_another_member(mail, reached, adapter_for):
    _assert_refused(lambda: adapter_for(mail.source_id, _OTHER))
    assert reached == []

    with pytest.raises(_Reached):
        adapter_for(mail.source_id, _OWNER)


def test_signature_routes_refuse_another_member(mail):
    def read(user_id):
        return signature_routes.read_signature(_request(user_id), mail.source_id).signature

    def write(user_id, text):
        body = signature_routes.SignatureIn(signature=text)
        signature_routes.write_signature(_request(user_id), mail.source_id, body)

    write(_OWNER, "Alice")

    _assert_404(lambda: read(_OTHER))
    _assert_404(lambda: write(_OTHER, "Bob was here"))
    assert read(_OWNER) == "Alice"
