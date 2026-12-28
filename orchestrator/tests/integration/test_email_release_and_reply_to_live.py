# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Cancelled sends keep their files, and ``Reply-To`` is stored: real Postgres, real schema."""

# ruff: noqa: F811  (fixtures imported from _fresh_db are used as test parameters)

from __future__ import annotations

import uuid
from datetime import datetime
from datetime import timezone
from pathlib import Path

import db_migrations
import pytest
from adapters.postgres_store import PostgresStore
from auth import UserContext
from models.signals import Signal
from tests._fresh_db import _conn_kwargs
from tests._fresh_db import fresh_db  # noqa: F401 — fixture
from tests._fresh_db import superuser  # noqa: F401 — fixture

import config
from services import action_proposals
from services import email_attachment_staging as staging
from services import email_sorter
from services import external_consumer_guard
from services import signal_processor

_MIGRATIONS = Path(__file__).resolve().parents[3] / "postgres" / "migrations"
_ME = "alice"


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


# --- a cancelled send gives its files back ----------------------------------


@pytest.fixture
def staged(store, tmp_path, monkeypatch):
    monkeypatch.setattr(staging, "_staging_root", lambda: tmp_path)
    return staging.stage(_ME, "menu.pdf", "application/pdf", b"%PDF")


def _proposal(store) -> int:
    return int(
        store.fetch_one(
            "INSERT INTO action_proposals (user_id, action_name, payload) "
            "VALUES (%s, 'email_compose', '{}'::jsonb) RETURNING id",
            (_ME,),
        )["id"]
    )


def _file(store, staged_id):
    return store.fetch_one(
        "SELECT proposal_id, created_at > NOW() - INTERVAL '1 minute' AS new "
        "FROM email_attachment_staged WHERE id = %s",
        (staged_id,),
    )


def _age(store, staged_id, hours):
    store.execute(
        "UPDATE email_attachment_staged SET created_at = NOW() - (%s * INTERVAL '1 hour') "
        "WHERE id = %s",
        (hours, staged_id),
    )


def test_cancel_keeps_the_file_for_the_next_review(store, staged):
    first = _proposal(store)
    staging.bind_to_proposal(_ME, [staged.id], proposal_id=first)
    _age(store, staged.id, 48)

    action_proposals.cancel_proposal(first, user_id=_ME)

    assert _file(store, staged.id) == {"proposal_id": None, "new": True}
    assert staging.sweep() == 0
    assert staging.resolve_all(_ME, [staged.id])[0].path.read_bytes() == b"%PDF"

    second = _proposal(store)
    staging.bind_to_proposal(_ME, [staged.id], proposal_id=second)
    assert _file(store, staged.id)["proposal_id"] == second


def test_a_released_file_nobody_takes_again_is_swept_after_a_day(store, staged):
    pid = _proposal(store)
    staging.bind_to_proposal(_ME, [staged.id], proposal_id=pid)
    action_proposals.cancel_proposal(pid, user_id=_ME)

    _age(store, staged.id, 25)

    assert staging.sweep() == 1
    assert _file(store, staged.id) is None


def test_a_late_cancel_leaves_the_newer_proposals_file_alone(store, staged):
    old, new = _proposal(store), _proposal(store)
    staging.bind_to_proposal(_ME, [staged.id], proposal_id=old)
    staging.bind_to_proposal(_ME, [staged.id], proposal_id=new)
    _age(store, staged.id, 48)

    action_proposals.cancel_proposal(old, user_id=_ME)

    assert _file(store, staged.id) == {"proposal_id": new, "new": False}


# --- Reply-To ---------------------------------------------------------------


@pytest.fixture
def arrived(store, monkeypatch):
    """One stored mail that asks for replies elsewhere."""
    monkeypatch.setattr(config, "get_embedder", lambda: (_ for _ in ()).throw(OSError("off")))
    monkeypatch.setattr(signal_processor.hooks, "fire_background", lambda *a, **k: None)
    monkeypatch.setattr(signal_processor, "_email_llm_data", lambda *a, **k: {})
    monkeypatch.setattr(signal_processor, "_call_llm", lambda *a, **k: {})
    monkeypatch.setattr(signal_processor, "_input_budget", lambda *a: 1000)
    monkeypatch.setattr(email_sorter, "_ask_model", lambda *a, **k: None)
    monkeypatch.setattr(external_consumer_guard, "has_external_consumer", lambda uid: False)
    sid = str(uuid.uuid4())
    signal = Signal(
        signal_id=str(uuid.uuid4()),
        source_id=sid,
        title="Your invoice",
        url=f"imap://{sid}/100/1",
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
        headers={"From": "noreply@example.com", "Reply-To": "Billing <Billing@Example.com>"},
    )
    signal_processor.process_signal(signal, user_id=_ME)
    return signal


def test_reply_to_is_stored_listed_searched_and_copied(store, arrived, monkeypatch):
    from routes.signals import list_signals

    from services import email_search
    from services import projection

    me = UserContext(user_id=_ME, is_authenticated=True, role="user", allows_shared=True)
    listed = list_signals(
        topic=None,
        entity=None,
        source_id=None,
        source_type="imap",
        min_relevance_score=None,
        scope=None,
        triaged=None,
        triaged_before=None,
        limit=20,
        user=me,
    )
    assert [s["reply_to"] for s in listed["signals"]] == [["billing@example.com"]]

    found = email_search.search_email(me, "invoice")
    assert [h["reply_to"] for h in found["hits"]] == [["billing@example.com"]]

    monkeypatch.setattr(projection, "_embed_for_projection", lambda text: None)
    row = store.fetch_one("SELECT * FROM signals WHERE signal_id = %s", (arrived.signal_id,))
    for _ in range(2):  # the first copy, then the update of it
        copy = projection.project_signal(row, target_scope="shared", actor=me)
        assert copy["reply_to"] == ["billing@example.com"]
