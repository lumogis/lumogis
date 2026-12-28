# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A project's files in a chat turn, and the composer rules they stay out of (LUM-1040).

Real Postgres scratch database (see ``test_projects_service.py``). The vector store is the
fake of ``_chat_attachments_db`` keyed by owner, path and scope.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone

import pytest
from auth import UserContext
from tests._chat_attachments_db import FakeVectorStore
from tests._chat_attachments_db import prepare_env
from tests._chat_attachments_db import scratch_attachments_db

import config
from services import chat_attachments as svc
from services import projects

ANNA = UserContext(user_id="anna", is_authenticated=True, role="user", allows_shared=True)
BEN = UserContext(user_id="ben", is_authenticated=True, role="user", allows_shared=True)
BIG = 1_000_000


@pytest.fixture(scope="module")
def store():
    with scratch_attachments_db() as s:
        yield s


@pytest.fixture
def env(monkeypatch, tmp_path, store):
    prepare_env(monkeypatch, tmp_path, store, inline=True)
    store.execute(
        "TRUNCATE file_index, users, projects, web_conversations RESTART IDENTITY CASCADE"
    )
    store.execute("INSERT INTO users (id) VALUES ('anna'), ('ben')")
    vs = FakeVectorStore()
    monkeypatch.setitem(config._instances, "vector_store", vs)
    return vs


def _doc(store, vs, path, text="body", *, owner="anna", scope="personal", name=None, pf=None):
    doc = store.fetch_one(
        "INSERT INTO file_index (file_path, user_id, scope, chunk_count, display_name, "
        "file_type, published_from) VALUES (%s, %s, %s, 1, %s, '.pdf', %s) RETURNING id",
        (path, owner, scope, name, pf),
    )["id"]
    vs.put(owner, path, scope, [text])
    return doc


def _chat(store, user) -> str:
    cid = str(uuid.uuid4())
    store.execute(
        "INSERT INTO web_conversations (conversation_id, user_id, title) "
        "VALUES (%s::uuid, %s, 't')",
        (cid, user),
    )
    return cid


def _message(store, chat, user) -> str:
    msg = str(uuid.uuid4())
    store.execute(
        "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content) "
        "VALUES (%s::uuid, %s::uuid, %s, 'user', 'q')",
        (msg, chat, user),
    )
    return msg


def _earlier_library(store, user, chat, doc) -> str:
    """A Library row of the chat bound to a message (an earlier attachment)."""
    msg = _message(store, chat, user)
    row = svc.create_from_library(user=UserContext(user_id=user), document_id=doc)
    svc.bind_for_turn(
        ms=store, user_id=user, ids=[row.id], conversation_id=chat, user_message_id=msg
    )
    return msg


def _context(reader, chat, *, project_id, path=(), max_chars=BIG, current=()):
    return svc.context_attachments(
        user_id=reader.user_id,
        conversation_id=chat,
        current=list(current),
        path_message_ids=list(path),
        max_chars=max_chars,
        reader=reader,
        project_id=project_id,
    )


# ── composer rules ───────────────────────────────────────────────────────────


def test_project_rows_are_not_composer_rows(env, store):
    p = projects.create(ANNA, "P")
    d = _doc(store, env, "/u/a/a.pdf")
    f = projects.add_file(ANNA, p.project_id, d)
    row_id = f.id
    for call in (
        lambda: svc.get("anna", row_id),
        lambda: svc.delete_unsent("anna", row_id),
        lambda: svc.retry("anna", row_id),
    ):
        with pytest.raises(svc.AttachmentNotFound):
            call()
    chat = _chat(store, "anna")
    with pytest.raises(svc.AttachmentNotFound):
        svc.load_for_turn(user_id="anna", ids=[row_id], conversation_id=chat)
    msg = _message(store, chat, "anna")
    with pytest.raises(svc.AttachmentNotFound):
        svc.bind_for_turn(
            ms=store, user_id="anna", ids=[row_id], conversation_id=chat, user_message_id=msg
        )


def test_project_rows_not_pending_and_survive_the_sweep(env, store):
    p = projects.create(ANNA, "P")
    for i in range(20):
        projects.add_file(ANNA, p.project_id, _doc(store, env, f"/u/a/{i}.pdf"))
    extra = _doc(store, env, "/u/a/extra.pdf")
    svc.create_from_library(user=ANNA, document_id=extra)  # no TooManyPending
    store.execute("UPDATE chat_attachments SET created_at = NOW() - INTERVAL '3 days'")
    svc.sweep_chat_attachments(now=datetime.now(timezone.utc) + timedelta(days=2))
    n = store.fetch_one("SELECT COUNT(*) AS n FROM chat_attachments WHERE project_id IS NOT NULL")
    assert n["n"] == 20


# ── the turn's context ───────────────────────────────────────────────────────


def test_read_as_the_reader_and_only_through_a_visible_copy(env, store):
    p = projects.create(ANNA, "Shared")
    shared_src = _doc(store, env, "/u/a/shared.pdf", "SHARED TEXT")
    private = _doc(store, env, "/u/a/private.pdf", "PRIVATE TEXT")
    projects.add_file(ANNA, p.project_id, shared_src)
    projects.add_file(ANNA, p.project_id, private)
    projects.share(ANNA, p.project_id)
    chat = _chat(store, "ben")
    # nobody shared the document yet: Ben reads nothing
    assert _context(BEN, chat, project_id=p.project_id) == []
    _doc(store, env, "/u/a/shared.pdf", "SHARED TEXT", scope="shared", pf=shared_src)
    got = _context(BEN, chat, project_id=p.project_id)
    assert [a.text for a in got] == ["SHARED TEXT"]
    assert all(a.project_id == p.project_id for a in got)
    # Anna reads both, through her own rows
    anna_chat = _chat(store, "anna")
    assert {a.text for a in _context(ANNA, anna_chat, project_id=p.project_id)} == {
        "SHARED TEXT",
        "PRIVATE TEXT",
    }


def test_project_rows_rechecked_for_reader(env, store):
    p = projects.create(ANNA, "Personal")
    projects.add_file(ANNA, p.project_id, _doc(store, env, "/u/a/a.pdf"))
    assert _context(BEN, _chat(store, "ben"), project_id=p.project_id) == []


def test_unshared_document_stops_reading_and_a_reshare_restores_it(env, store):
    p = projects.create(ANNA, "Live")
    src = _doc(store, env, "/u/a/live.pdf", "LIVE")
    projects.add_file(ANNA, p.project_id, src)
    projects.share(ANNA, p.project_id)
    chat = _chat(store, "ben")
    first = _doc(store, env, "/u/a/live.pdf", "LIVE", scope="shared", pf=src)
    assert [a.text for a in _context(BEN, chat, project_id=p.project_id)] == ["LIVE"]
    store.execute("DELETE FROM file_index WHERE id = %s", (first,))
    assert _context(BEN, chat, project_id=p.project_id) == []
    _doc(store, env, "/u/a/live.pdf", "LIVE", scope="shared", pf=src)  # a new projection id
    assert [a.text for a in _context(BEN, chat, project_id=p.project_id)] == ["LIVE"]
    assert store.fetch_one("SELECT document_id FROM chat_attachments")["document_id"] == src


def test_real_share_and_unshare_drive_a_project_file(env, store, monkeypatch):
    """The flow the UI drives: the id the owner's Library lists, then the share job's own
    projection row and the unshare job's own delete (VERIFY-PLAN: the test above seeds the
    shared copy by hand; this one uses ``projection._project_file_row`` / ``unproject_file``).
    Their Qdrant and graph tear-downs are stubbed: the fake store keys chunks by scope."""
    from services import projection

    monkeypatch.setattr(projection, "_clear_searchable_text", lambda *a, **k: None)
    from services import document_entity_cascade

    monkeypatch.setattr(document_entity_cascade, "retract_document_entities", lambda **k: None)
    # The real schema's pieces the share statement names (the scratch table is minimal).
    store.execute("ALTER TABLE file_index ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ")
    store.execute("ALTER TABLE file_index ADD COLUMN IF NOT EXISTS folder_share TEXT")
    store.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS file_index_published_from_scope_uniq "
        "ON file_index (published_from, scope) WHERE published_from IS NOT NULL"
    )

    # The owner's picker lists the personal source row (the Library hides the owner's own
    # shared copy, LUM-157); this scratch schema has no ``list_documents`` columns.
    src = _doc(store, env, "/u/a/real.pdf", "REAL")
    env.put("anna", "/u/a/real.pdf", "shared", ["REAL"])  # the shared chunks a share mirrors
    p = projects.create(ANNA, "Real flow")
    projects.add_file(ANNA, p.project_id, src)
    projects.share(ANNA, p.project_id)
    chat = _chat(store, "ben")

    assert _context(BEN, chat, project_id=p.project_id) == []  # D not shared yet
    src_row = store.fetch_one("SELECT * FROM file_index WHERE id = %s", (src,))
    first = projection._project_file_row(src_row, target_scope="shared", actor=ANNA)["id"]
    assert [a.text for a in _context(BEN, chat, project_id=p.project_id)] == ["REAL"]
    files = projects.list_files(BEN, p.project_id)
    assert [(f.available, f.document_id) for f in files] == [(True, first)]

    assert projection.unproject_file(src) == 1
    assert _context(BEN, chat, project_id=p.project_id) == []
    second = projection._project_file_row(src_row, target_scope="shared", actor=ANNA)["id"]
    assert second != first  # a re-share is a new projection id
    assert [a.text for a in _context(BEN, chat, project_id=p.project_id)] == ["REAL"]
    # Anna reads her own copy at every step; the link row never changed.
    assert [a.text for a in _context(ANNA, _chat(store, "anna"), project_id=p.project_id)] == [
        "REAL"
    ]
    assert store.fetch_one("SELECT document_id FROM chat_attachments")["document_id"] == src


def test_project_rows_come_before_earlier_rows(env, store):
    p = projects.create(ANNA, "Order")
    projects.add_file(ANNA, p.project_id, _doc(store, env, "/u/a/p1.pdf", "P1"))
    projects.add_file(ANNA, p.project_id, _doc(store, env, "/u/a/p2.pdf", "P2"))
    chat = _chat(store, "anna")
    msgs = [
        _earlier_library(store, "anna", chat, _doc(store, env, f"/u/a/e{i}.pdf", f"E{i}"))
        for i in range(3)
    ]
    got = _context(ANNA, chat, project_id=p.project_id, path=msgs)
    assert [a.text for a in got][:2] == ["P1", "P2"]
    assert {a.text for a in got[2:]} == {"E0", "E1", "E2"}


def test_earlier_rows_keep_reserved_slots(env, store):
    p = projects.create(ANNA, "Twenty")
    for i in range(20):
        projects.add_file(ANNA, p.project_id, _doc(store, env, f"/u/a/p{i}.pdf", f"P{i}"))
    chat = _chat(store, "anna")
    msgs = [
        _earlier_library(store, "anna", chat, _doc(store, env, f"/u/a/e{i}.pdf", f"E{i}"))
        for i in range(12)
    ]
    got = _context(ANNA, chat, project_id=p.project_id, path=msgs)
    assert sum(1 for a in got if a.project_id) == 20
    assert sum(1 for a in got if not a.project_id) == 10  # EARLIER_RESERVE of the 30 slots


def test_one_large_project_file_does_not_starve_others(env, store):
    p = projects.create(ANNA, "Fair")
    projects.add_file(ANNA, p.project_id, _doc(store, env, "/u/a/big.pdf", "B" * 50_000))
    for i in range(4):
        projects.add_file(ANNA, p.project_id, _doc(store, env, f"/u/a/s{i}.pdf", f"small {i}"))
    chat = _chat(store, "anna")
    msgs = [
        _earlier_library(store, "anna", chat, _doc(store, env, f"/u/a/e{i}.pdf", f"early {i}"))
        for i in range(2)
    ]
    max_chars = 20_000
    got = _context(ANNA, chat, project_id=p.project_id, path=msgs, max_chars=max_chars)
    assert len(got) == 7 and all(a.text for a in got)
    big = next(a for a in got if a.text.startswith("B"))
    assert len(big.text) <= max(svc._LIBRARY_PROJECT_MIN_CHARS, max_chars // 10)
    # a single project file may read up to half of what a chat row would
    solo = projects.create(ANNA, "Solo")
    projects.add_file(ANNA, solo.project_id, _doc(store, env, "/u/a/solo.pdf", "S" * 50_000))
    (one,) = _context(ANNA, _chat(store, "anna"), project_id=solo.project_id, max_chars=max_chars)
    assert len(one.text) == max_chars // 2


def test_project_row_label_is_live_name(env, store):
    p = projects.create(ANNA, "Names")
    src = _doc(store, env, "/u/a/d.pdf", "x", name="Divorce settlement draft.pdf")
    projects.add_file(ANNA, p.project_id, src)
    projects.share(ANNA, p.project_id)
    _doc(store, env, "/u/a/d.pdf", "x", scope="shared", pf=src, name="Notes")
    (att,) = _context(BEN, _chat(store, "ben"), project_id=p.project_id)
    assert att.filename == "Notes"
    stored = store.fetch_one("SELECT original_filename FROM chat_attachments")
    assert stored["original_filename"] == "Divorce settlement draft.pdf"  # stored, never sent


def test_chat_and_project_copy_of_a_document_is_read_once(env, store):
    p = projects.create(ANNA, "Dedupe")
    d = _doc(store, env, "/u/a/same.pdf", "ONCE")
    projects.add_file(ANNA, p.project_id, d)
    chat = _chat(store, "anna")
    msg = _earlier_library(store, "anna", chat, d)
    got = _context(ANNA, chat, project_id=p.project_id, path=[msg])
    assert [a.text for a in got] == ["ONCE"]
    assert got[0].project_id == p.project_id  # the project row, read first, wins
