# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Live proof: the graph forgets deleted and unshared items (LUM-969, ADR 412).

Real Postgres (``_kg_live.world``) and real FalkorDB (a per-test graph). Core runs
as in ``GRAPH_MODE=service``: it has no graph store. ``hooks.fire_background`` is
patched to send each event through the dispatcher's callback and the webhook
payload model into the real graph writer, synchronously.

Skips when Postgres or FalkorDB is absent, and fails instead when
``LUMOGIS_REQUIRE_INTEGRATION_DB=1``.
"""

from __future__ import annotations

import contextlib
import importlib.util
import uuid

import hooks
import httpx
import pytest
from auth import UserContext
from events import Event
from models.api_v1 import CaptureCreateRequest
from models.memory import SessionSummary
from models.sessions import SessionEndPayload
from models.webhook import _PAYLOAD_BY_EVENT
from models.webhook import EvidenceRemovedPayload
from models.webhook import WebhookEnvelope
from models.webhook import WebhookEvent
from tests.conftest import MockEmbedder
from tests.conftest import MockVectorStore
from tests.integration._kg_live import _chat
from tests.integration._kg_live import _doc
from tests.integration._kg_live import live_falkordb_store
from tests.integration._kg_live import live_pg  # noqa: F401 - fixture
from tests.integration._kg_live import world  # noqa: F401 - fixture

if importlib.util.find_spec("plugins.graph") is None:
    pytest.skip(
        "plugins.graph not in tree (Core built without the graph plugin)",
        allow_module_level=True,
    )

import plugins.graph.writer  # noqa: F401, E402 - puts services/lumogis-graph on sys.path
from graph import evidence_cleanup  # noqa: E402
from graph import writer as gw  # noqa: E402
from services.batch_handlers import session_end  # noqa: E402

import config  # noqa: E402
from services import capture_recall  # noqa: E402
from services import captures  # noqa: E402
from services import document_purge  # noqa: E402
from services import graph_webhook_dispatcher as dispatcher  # noqa: E402
from services import memory_purge  # noqa: E402
from services import projection  # noqa: E402


@pytest.fixture
def gs():
    yield from live_falkordb_store("lum969_")


@pytest.fixture
def env(world, gs, monkeypatch):  # noqa: F811
    ms = world["ms"]
    vs = MockVectorStore()
    monkeypatch.setitem(config._instances, "vector_store", vs)
    monkeypatch.setitem(config._instances, "embedder", MockEmbedder())
    capture_recall.reset_embedder_pause()
    evidence_cleanup._seen_gone.clear()

    side = {"graph": False}  # Core has no graph store; the graph service does
    monkeypatch.setattr(config, "get_graph_store", lambda *a, **k: gs if side["graph"] else None)

    @contextlib.contextmanager
    def in_graph_service():
        side["graph"] = True
        try:
            yield
        finally:
            side["graph"] = False

    sent: list[dict] = []

    class _Client:
        def post(self, url, json=None, headers=None):
            sent.append(json)
            return httpx.Response(202)

    monkeypatch.setattr(dispatcher, "_get_client", lambda: _Client())
    monkeypatch.setattr(config, "get_kg_service_url", lambda: "http://kg.test")

    def _fire(event, **kw):
        if event == Event.EVIDENCE_REMOVED:
            dispatcher.make_callback(WebhookEvent.EVIDENCE_REMOVED, EvidenceRemovedPayload)(**kw)
            envelope = WebhookEnvelope.model_validate(sent.pop())
            payload = _PAYLOAD_BY_EVENT[envelope.event].model_validate(envelope.payload)
            with in_graph_service():
                gw.on_evidence_removed(**payload.model_dump())
        elif event == Event.SESSION_ENDED:
            with in_graph_service():
                gw.on_session_ended(**kw)

    monkeypatch.setattr(hooks, "fire_background", _fire)

    def sweep() -> int:
        with in_graph_service():
            return evidence_cleanup.sweep_gone_items()

    world.update(gs=gs, vs=vs, sweep=sweep)
    members = [world["alice"], world["bob"], world["nosharing"]]
    erased = f"lum969-erased-{world['sfx']}"
    world["erased"] = erased
    try:
        yield world
    finally:
        everyone = [*members, erased]
        for table in (
            "captures",
            "notes",
            "audio_memos",
            "sessions",
            "file_index",
            "purged_documents",
            "purged_conversations",
            "web_conversations",
            "audit_log",
            "external_documents",
            "email_attachment_ingest_log",
            "sources",
        ):
            ms.execute(f"DELETE FROM {table} WHERE user_id = ANY(%s)", (everyone,))  # noqa: S608


def _ctx(uid: str) -> UserContext:
    return UserContext(user_id=uid, is_authenticated=True, role="user", allows_shared=True)


def _node(gs, label: str, lid: str, uid: str, *, scope="personal", published_from=None) -> None:
    props = {"lumogis_id": lid, "user_id": uid, "scope": scope}
    if published_from is not None:
        props["published_from"] = published_from
    gs.create_node(labels=[label], properties=props)


def _project(gs, label: str, lid: str, uid: str, *, scope="personal", published_from=None) -> None:
    """The node as the graph's own writer makes it."""
    shared = {"user_id": uid, "scope": scope, "published_from": published_from}
    if label == "Document":
        gw.project_document(gs, file_path=lid, file_type="pdf", user_id=uid)
    elif label == "Session":
        gw.project_session(gs, session_id=lid, summary="s", topics=[], entities=[], **shared)
    elif label == "Note":
        gw.project_note(gs, note_id=lid, **shared)
    else:
        gw.project_audio(gs, audio_id=lid, file_path="/a/memo.webm", **shared)


def _nodes(gs, label: str) -> set[tuple[str, str]]:
    rows = gs.query(f"MATCH (n:{label}) RETURN n.user_id AS uid, n.lumogis_id AS lid")
    return {(r["uid"], r["lid"]) for r in rows}


def _visible(gs, uid: str) -> int:
    """Item nodes ``uid`` can see: their own and the household's."""
    rows = gs.query(
        "MATCH (n) WHERE n.user_id = $uid OR coalesce(n.scope, 'personal') IN ['shared', 'system'] "
        "RETURN count(n) AS c",
        {"uid": uid},
    )
    return int(rows[0]["c"])


def _row(ms, table: str, pk: str, value) -> dict:
    return ms.fetch_one(f"SELECT * FROM {table} WHERE {pk} = %s", (value,))  # noqa: S608


def _audio(ms, owner: str) -> str:
    aid = str(uuid.uuid4())
    ms.execute(
        "INSERT INTO audio_memos (audio_id, file_path, transcript, user_id) "
        "VALUES (%s, '/a/memo.webm', 'words', %s)",
        (aid, owner),
    )
    return aid


def _noted(ms, owner: str) -> tuple[str, str]:
    """A note as the web client makes one: ``(capture_id, note_id)``."""
    created, _ = captures.create_capture(
        ms, user_id=owner, body=CaptureCreateRequest(text="remember the milk")
    )
    capture_recall.sync_note_recall(ms, user_id=owner, capture_id=created.capture_id)
    detail = captures.get_capture(ms, user_id=owner, capture_id=created.capture_id)
    return created.capture_id, str(detail.note_id)


# ── delete ───────────────────────────────────────────────────────────────────


def test_deleting_a_document_removes_only_the_owners_node(env):
    ms, gs, alice, bob = env["ms"], env["gs"], env["alice"], env["bob"]
    path = f"/uploads/family/lum969-{env['sfx']}.md"  # one path, two members
    doc_id = _doc(ms, alice, path)
    _doc(ms, bob, path)
    _node(gs, "Document", path, alice)
    _node(gs, "Document", path, bob)

    result = document_purge.purge_document(user_id=alice, document_id=doc_id)

    assert result.graph_deleted is True
    assert _nodes(gs, "Document") == {(bob, path)}


def test_deleting_a_chat_removes_its_nodes(env):
    ms, gs, alice, bob = env["ms"], env["gs"], env["alice"], env["bob"]
    sid = _chat(ms, alice, "summary")
    other = _chat(ms, bob, "bob's")
    copy = projection.project_session(
        _row(ms, "sessions", "session_id", sid), target_scope="shared", actor=_ctx(alice)
    )
    _node(gs, "Session", sid, alice)
    _node(gs, "Session", str(copy["session_id"]), alice, scope="shared", published_from=sid)
    _node(gs, "Session", other, bob)

    memory_purge.purge_session_memory(user_id=alice, session_id=sid.upper())  # as a browser may

    assert _nodes(gs, "Session") == {(bob, other)}


def test_deleting_a_note_removes_every_node_of_it(env):
    ms, gs, alice, bob = env["ms"], env["gs"], env["alice"], env["bob"]
    capture_id, note_id = _noted(ms, alice)
    _, other = _noted(ms, bob)
    copy = projection.project_note(
        _row(ms, "notes", "note_id", note_id), target_scope="shared", actor=_ctx(alice)
    )
    _node(gs, "Note", note_id, alice)
    _node(gs, "Note", capture_id, alice)  # what "Learn from this note" makes
    _node(gs, "Note", str(copy["note_id"]), alice, scope="shared", published_from=note_id)
    _node(gs, "Note", other, bob)

    capture_recall.delete_note(ms, user_id=alice, capture_id=capture_id)

    assert _nodes(gs, "Note") == {(bob, other)}


# ── unshare ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", ["note", "memo", "chat"])
def test_unsharing_removes_only_the_households_node(env, kind):
    ms, gs, alice, bob = env["ms"], env["gs"], env["alice"], env["bob"]
    if kind == "note":
        label, table, pk = "Note", "notes", "note_id"
        src = _noted(ms, alice)[1]
        share, unshare = projection.project_note, projection.unproject_note
    elif kind == "memo":
        label, table, pk = "AudioMemo", "audio_memos", "audio_id"
        src = _audio(ms, alice)
        share, unshare = projection.project_audio_memo, projection.unproject_audio_memo
    else:
        label, table, pk = "Session", "sessions", "session_id"
        src = _chat(ms, alice, "summary")
        share, unshare = projection.project_session, projection.unproject_session
    copy = str(share(_row(ms, table, pk, src), target_scope="shared", actor=_ctx(alice))[pk])
    _node(gs, label, src, alice)
    _node(gs, label, copy, alice, scope="shared", published_from=src)
    seen_by_bob = _visible(gs, bob)

    assert unshare(src, "shared") == 1

    assert _nodes(gs, label) == {(alice, src)}
    assert _visible(gs, bob) == seen_by_bob - 1


# ── a chat deleted while it is summarised ────────────────────────────────────


def test_session_ended_after_the_delete_leaves_no_node(env):
    ms, gs, alice = env["ms"], env["gs"], env["alice"]
    sid = _chat(ms, alice, "summary")
    memory_purge.purge_session_memory(user_id=alice, session_id=sid)

    hooks.fire_background(
        Event.SESSION_ENDED,
        session_id=sid,
        summary="summary",
        topics=[],
        entities=[],
        entity_ids=[],
        user_id=alice,
    )

    assert _nodes(gs, "Session") == set()


def test_chat_deleted_while_it_is_saved_leaves_nothing(env, monkeypatch):
    ms, gs, vs, alice = env["ms"], env["gs"], env["vs"], env["alice"]
    sid = str(uuid.uuid4())
    ms.execute(
        "INSERT INTO web_conversations (conversation_id, user_id) VALUES (%s, %s)", (sid, alice)
    )
    deleted: list[bool] = []

    class _DeletingEmbedder(MockEmbedder):
        def embed(self, text):
            # ``store_session`` has checked the tombstone and not yet written.
            memory_purge.purge_session_memory(user_id=alice, session_id=sid)
            deleted.append(True)
            return super().embed(text)

    monkeypatch.setitem(config._instances, "embedder", _DeletingEmbedder())
    monkeypatch.setattr(
        session_end,
        "summarize_session",
        lambda *a, **k: SessionSummary(session_id=sid, summary="secret summary"),
    )
    monkeypatch.setattr(session_end, "extract_entities", lambda *a, **k: [])

    session_end.handle(
        user_id=alice,
        payload=SessionEndPayload(session_id=sid, messages=[{"role": "user", "content": "hi"}]),
        job_id=1,
    )

    assert deleted
    assert _row(ms, "sessions", "session_id", sid) is None
    assert vs.count("conversations") == 0
    assert _nodes(gs, "Session") == set()


@pytest.mark.parametrize("path", ["web_only", "tombstone"])
@pytest.mark.parametrize(
    ("owner", "scope", "kept"),
    [("alice", "personal", False), ("bob", "personal", True), ("alice", "shared", True)],
)
def test_summary_saved_after_the_deletes_first_look(env, monkeypatch, path, owner, scope, kept):
    """``session_id`` is the primary key, so another member's row is the only one with the id."""
    ms, alice = env["ms"], env["alice"]
    sid = str(uuid.uuid4())
    if path == "web_only":
        ms.execute(
            "INSERT INTO web_conversations (conversation_id, user_id) VALUES (%s, %s)",
            (sid, alice),
        )
    else:
        ms.execute(
            "INSERT INTO purged_conversations (user_id, conversation_id) VALUES (%s, %s)",
            (alice, sid),
        )
    inner = ms.transaction
    saved: list[bool] = []

    @contextlib.contextmanager
    def _transaction():
        if not saved:
            saved.append(True)
            ms.execute(
                "INSERT INTO sessions (session_id, summary, user_id, scope) "
                "VALUES (%s, 'late', %s, %s)",
                (sid, env[owner], scope),
            )
        with inner():
            yield

    monkeypatch.setattr(ms, "transaction", _transaction)
    result = memory_purge.purge_session_memory(user_id=alice, session_id=sid)

    assert saved and result.postgres_deleted
    assert (_row(ms, "sessions", "session_id", sid) is not None) is kept


# ── the hourly pass ──────────────────────────────────────────────────────────


def _source(ms, owner: str) -> str:
    return str(
        ms.fetch_one(
            "INSERT INTO sources (name, source_type, url, user_id) "
            "VALUES ('lum969', 'rss', %s, %s) RETURNING id",
            (f"http://lum969/{uuid.uuid4().hex}", owner),
        )["id"]
    )


def _external(ms, source: str, owner: str, path: str, *, gone: str | None = None) -> None:
    ms.execute(
        "INSERT INTO external_documents (user_id, source_id, external_kind, external_id, "
        "content_hash, logical_path) VALUES (%s, %s, 'paperless', %s, 'h', %s)",
        (owner, source, path, path),
    )
    if gone:
        ms.execute(
            f"UPDATE external_documents SET {gone} = now() WHERE logical_path = %s",  # noqa: S608
            (path,),
        )


def _attachment(ms, source: str, owner: str, path: str, *, gone: str | None = None) -> None:
    signal = uuid.uuid4().hex
    ms.execute(
        "INSERT INTO email_attachment_ingest_log (user_id, source_id, signal_id, part_index, "
        "filename, content_sha256, logical_path) VALUES (%s, %s, %s, 0, 'a.pdf', %s, %s)",
        (owner, source, signal, uuid.uuid4().hex, path),
    )
    if gone == "skipped_reason":
        ms.execute(
            "UPDATE email_attachment_ingest_log SET skipped_reason = 'no_text' "
            "WHERE logical_path = %s",
            (path,),
        )
    elif gone:
        ms.execute(
            f"UPDATE email_attachment_ingest_log SET {gone} = now() "  # noqa: S608
            "WHERE logical_path = %s",
            (path,),
        )


def test_two_passes_remove_leftovers_and_nothing_that_has_a_row(env):
    ms, gs, alice = env["ms"], env["gs"], env["alice"]
    erased, sfx = env["erased"], env["sfx"]

    # Leftovers: nodes without a row, as older versions and lost events leave them.
    leftovers = {
        "Document": f"/uploads/{sfx}/deleted.pdf",
        "Session": str(uuid.uuid4()),
        "Note": str(uuid.uuid4()),
        "AudioMemo": str(uuid.uuid4()),
    }
    for label, lid in leftovers.items():
        _node(gs, label, lid, alice)

    live: dict[str, set[tuple[str, str]]] = {
        "Document": set(),
        "Session": set(),
        "Note": set(),
        "AudioMemo": set(),
    }

    def keep(label: str, lid: str, uid: str = alice, **props) -> None:
        _project(gs, label, lid, uid, **props)
        live[label].add((uid, lid))

    # Entry nodes are another cleanup's business, with or without a row.
    _node(gs, "Person", str(uuid.uuid4()), alice)
    # A note known by its capture id only.
    created, _ = captures.create_capture(
        ms, user_id=alice, body=CaptureCreateRequest(text="learned")
    )
    keep("Note", created.capture_id)

    # A household copy of each kind with a node (documents have none).
    for label, table, pk, src, share in (
        ("Session", "sessions", "session_id", _chat(ms, alice, "s"), projection.project_session),
        ("Note", "notes", "note_id", _noted(ms, alice)[1], projection.project_note),
        ("AudioMemo", "audio_memos", "audio_id", _audio(ms, alice), projection.project_audio_memo),
    ):
        keep(label, src)
        row = share(_row(ms, table, pk, src), target_scope="shared", actor=_ctx(alice))
        keep(label, str(row[pk]), scope="shared", published_from=src)

    # A shared chat kept for the household after its member was deleted.
    kept = str(uuid.uuid4())
    ms.execute(
        "INSERT INTO sessions (session_id, summary, user_id, scope, published_from) "
        "VALUES (%s, 's', %s, 'shared', %s)",
        (kept, erased, kept),
    )
    keep("Session", kept, erased, scope="shared", published_from=str(uuid.uuid4()))

    # Paperless and email documents are live without a Library row.
    source = _source(ms, alice)
    paperless = f"paperless://{sfx}/documents/1"
    mailed = f"email-attachment://{sfx}/sig/0"
    _external(ms, source, alice, paperless)
    _attachment(ms, source, alice, mailed)
    keep("Document", paperless)
    keep("Document", mailed)
    gone_paths = []
    for i, gone in enumerate(("purged_at", "removed_upstream_at")):
        path = f"paperless://{sfx}/gone/{i}"
        _external(ms, source, alice, path, gone=gone)
        gone_paths.append(path)
    for i, gone in enumerate(("purged_at", "reversed_at", "skipped_reason")):
        path = f"email-attachment://{sfx}/gone/{i}"
        _attachment(ms, source, alice, path, gone=gone)
        gone_paths.append(path)
    for path in gone_paths:
        _node(gs, "Document", path, alice)

    assert env["sweep"]() == 0
    assert (alice, leftovers["Session"]) in _nodes(gs, "Session")

    assert env["sweep"]() == len(leftovers) + len(gone_paths)
    for label, wanted in live.items():
        assert _nodes(gs, label) == wanted, label
    assert len(_nodes(gs, "Person")) == 1
