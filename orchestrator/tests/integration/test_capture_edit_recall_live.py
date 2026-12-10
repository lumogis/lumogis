# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Chat recalls what a note says now, and nothing else (LUM-977).

Real Postgres + Qdrant, through the production writers
(``services.captures`` then ``services.capture_recall``, as the routes call
them) and the production reader (``retrieve_context``).

The embedder is the directory's hash embedder: only the **exact** recall text
clears the 0.40 threshold, so queries here equal the full note text, and every
"old text is gone" assertion has a positive control before the edit.

The L10–L13 cases point ``conversations`` at a collection that was never
created, as on a stack where no embedder has run.

Skips without a backend on a laptop; fails under
``scripts/test-env.sh run --tier 2`` (``LUMOGIS_REQUIRE_INTEGRATION_DB=1``).
"""

from __future__ import annotations

import re
import threading
import uuid
from datetime import datetime
from datetime import timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from auth import UserContext
from models.api_v1 import CaptureCreateRequest
from models.api_v1 import CapturePatchRequest
from services.point_ids import note_conversation_point_id

import config
from services import capture_recall
from services import captures
from services import memory
from services import memory_purge
from services import projection

CONV = "conversations"
_DIM = 768  # matches _paperless_live_stores._VECTOR_SIZE


@pytest.fixture
def household(live_stores, monkeypatch):
    """Two real members over real Postgres + Qdrant; torn down after."""
    ms, vs = live_stores
    vs.create_collection(CONV, _DIM)  # idempotent
    monkeypatch.setattr(config, "get_graph_store", lambda *a, **k: None)

    capture_recall.reset_embedder_pause()
    suffix = uuid.uuid4().hex[:8]
    users: dict[str, str] = {}
    for name in ("alice", "bob"):
        uid = f"lum977-{name}-{suffix}"
        ms.execute(
            "INSERT INTO users (id, email, password_hash, role, disabled, allows_shared) "
            "VALUES (%s, %s, %s, 'user', FALSE, TRUE)",
            (uid, f"{uid}@home.lan", "not-a-real-hash"),
        )
        users[name] = uid
    try:
        yield SimpleNamespace(ms=ms, vs=vs, u=users, suffix=suffix)
    finally:
        ids = list(users.values())
        for sql in (
            "DELETE FROM captures WHERE user_id = ANY(%s)",
            "DELETE FROM notes WHERE user_id = ANY(%s)",
            "DELETE FROM audit_log WHERE user_id = ANY(%s)",
            "DELETE FROM purged_conversations WHERE user_id = ANY(%s)",
            "DELETE FROM web_conversations WHERE user_id = ANY(%s)",
            "DELETE FROM users WHERE id = ANY(%s)",
        ):
            ms.execute(sql, (ids,))
        for uid in ids:
            vs.delete_where(CONV, {"must": [{"key": "user_id", "match": {"value": uid}}]})


def _indexed_note(h, owner: str, text: str) -> tuple[str, str]:
    """Create a note as the route does. Returns ``(capture_id, note_id)``."""
    created, _ = captures.create_capture(h.ms, user_id=owner, body=CaptureCreateRequest(text=text))
    capture_recall.sync_note_recall(h.ms, user_id=owner, capture_id=created.capture_id)
    detail = captures.get_capture(h.ms, user_id=owner, capture_id=created.capture_id)
    assert detail.note_id and detail.recall_state == "current"
    return created.capture_id, detail.note_id


def _save(h, owner: str, capture_id: str, **fields):
    """PATCH as the route does: save, sync once, read the result."""
    captures.patch_capture(
        h.ms, user_id=owner, capture_id=capture_id, body=CapturePatchRequest(**fields)
    )
    capture_recall.sync_note_recall(h.ms, user_id=owner, capture_id=capture_id)
    return captures.get_capture(h.ms, user_id=owner, capture_id=capture_id)


def _edit(h, owner: str, capture_id: str, text: str):
    return _save(h, owner, capture_id, text=text)


def _sweep_now(h, owner: str) -> int:
    """The embedder is back and the backoff has passed."""
    capture_recall.reset_embedder_pause()
    h.ms.execute(
        "UPDATE captures SET recall_next_at = now() "
        "WHERE user_id = %s AND recall_state = 'catching_up'",
        (owner,),
    )
    return capture_recall.sweep_recall_catch_up(h.ms, user_id=owner)


def _row(h, capture_id: str) -> dict:
    return h.ms.fetch_one("SELECT * FROM captures WHERE id = %s::uuid", (capture_id,))


def _note_rows(h, note_id: str) -> int:
    return h.ms.fetch_one(
        "SELECT COUNT(*) AS c FROM notes WHERE note_id = %s::uuid OR published_from = %s::uuid",
        (note_id, note_id),
    )["c"]


def _publish(h, owner: str, note_id: str) -> None:
    row = h.ms.fetch_one("SELECT * FROM notes WHERE note_id = %s::uuid", (note_id,))
    projection.project_note(
        row, target_scope="shared", actor=UserContext(user_id=owner, is_authenticated=True)
    )


def _recalled(query: str, uid: str) -> list[str]:
    return [hit.summary for hit in memory.retrieve_context(query, limit=10, user_id=uid)]


def _summaries(h, owner: str, note_id: str) -> tuple[list[str], list[str]]:
    """``(personal, household)`` point summaries for one note."""
    points = h.vs.scroll_collection(CONV, user_id=owner)
    personal = [
        p["payload"]["summary"]
        for p in points
        if p["id"] == note_conversation_point_id(owner, note_id)
    ]
    household = [
        p["payload"]["summary"] for p in points if p["payload"].get("published_from") == note_id
    ]
    return personal, household


def _note_text(h, note_id: str) -> str:
    return h.ms.fetch_one("SELECT text FROM notes WHERE note_id = %s::uuid", (note_id,))["text"]


def test_a_new_note_is_recalled_with_no_other_step(household):
    """L1, first half: the acceptance check of 2026-12-08."""
    h = household
    alice = h.u["alice"]
    text = f"Toilet seat: A 14 cm, B 43 cm {h.suffix}"

    _indexed_note(h, alice, text)

    assert text in _recalled(text, alice)


def test_edit_replaces_what_the_owner_recalls(household):
    h = household
    alice = h.u["alice"]
    old = f"The gate code is 4512 {h.suffix}"
    new = f"The gate code changed {h.suffix}"
    cap_id, note_id = _indexed_note(h, alice, old)
    assert old in _recalled(old, alice)  # positive control

    detail = _edit(h, alice, cap_id, new)

    assert detail.status == "indexed"
    assert detail.note_id == note_id
    assert new in _recalled(new, alice)
    assert not [s for s in _recalled(old, alice) if "4512" in s]
    assert _note_text(h, note_id) == new
    assert _summaries(h, alice, note_id) == ([new], [])


def test_household_copy_follows_the_edit(household):
    h = household
    alice, bob = h.u["alice"], h.u["bob"]
    old = f"Bins go out Monday {h.suffix}"
    new = f"Bins go out Thursday {h.suffix}"
    cap_id, note_id = _indexed_note(h, alice, old)
    _publish(h, alice, note_id)
    assert _recalled(old, bob) == [old]  # positive control: bob sees the household copy only

    _edit(h, alice, cap_id, new)

    assert _recalled(new, bob) == [new]
    assert old not in _recalled(old, bob)
    copy = h.ms.fetch_one(
        "SELECT text FROM notes WHERE published_from = %s::uuid AND scope = 'shared'", (note_id,)
    )
    assert copy["text"] == new


def test_edit_during_outage_saves_and_catches_up(household, monkeypatch):  # L3
    h = household
    alice = h.u["alice"]
    old = f"Spare key is with Sam {h.suffix}"
    new = f"Spare key is with Kim {h.suffix}"
    cap_id, note_id = _indexed_note(h, alice, old)
    embedder = config.get_embedder()
    real_embed = embedder.embed

    def down(text):
        raise RuntimeError("embedder down")

    monkeypatch.setattr(embedder, "embed", down)

    detail = _edit(h, alice, cap_id, new)

    assert detail.recall_state == "catching_up"
    assert _row(h, cap_id)["text"] == new
    assert _note_text(h, note_id) == new
    assert _summaries(h, alice, note_id) == ([], [])

    monkeypatch.setattr(embedder, "embed", real_embed)
    assert _sweep_now(h, alice) == 1

    assert _summaries(h, alice, note_id) == ([new], [])
    row = _row(h, cap_id)
    assert (row["recall_state"], row["recall_attempts"], row["recall_error"]) == (
        "current",
        0,
        None,
    )


def test_concurrent_edits_converge_in_every_store(household, monkeypatch):
    h = household
    alice = h.u["alice"]
    cap_id, note_id = _indexed_note(h, alice, f"start {h.suffix}")
    _publish(h, alice, note_id)

    # Widen the window: without the row lock the slower embed would write last.
    embedder = config.get_embedder()
    real_embed = embedder.embed

    def slow_embed(text):
        if text.startswith("first"):
            threading.Event().wait(0.3)
        return real_embed(text)

    monkeypatch.setattr(embedder, "embed", slow_embed)

    errors: list[Exception] = []

    def run(text: str) -> None:
        try:
            _edit(h, alice, cap_id, text)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    for attempt in range(3):
        threads = [
            threading.Thread(target=run, args=(f"{word} {attempt} {h.suffix}",))
            for word in ("first", "second")
        ]
        threads[0].start()
        threading.Event().wait(0.05)
        threads[1].start()
        for t in threads:
            t.join(timeout=30)
        assert not errors
        assert not any(t.is_alive() for t in threads)

        final = _note_text(h, note_id)
        copy = h.ms.fetch_one(
            "SELECT text FROM notes WHERE published_from = %s::uuid AND scope = 'shared'",
            (note_id,),
        )["text"]
        assert copy == final
        assert _summaries(h, alice, note_id) == ([final], [final])


def test_concurrent_edits_of_different_fields_both_survive(household, monkeypatch):
    """The second edit merges onto the locked row, not onto a stale read of it."""
    h = household
    alice = h.u["alice"]
    cap_id, note_id = _indexed_note(h, alice, f"body {h.suffix}")

    inside_first = threading.Event()
    embedder = config.get_embedder()
    real_embed = embedder.embed

    def slow_embed(text):
        if not inside_first.is_set():
            inside_first.set()
            threading.Event().wait(0.5)  # first edit still uncommitted
        return real_embed(text)

    monkeypatch.setattr(embedder, "embed", slow_embed)

    def patch(**fields):
        _save(h, alice, cap_id, **fields)

    first = threading.Thread(target=patch, kwargs={"title": "New title"})
    first.start()
    assert inside_first.wait(timeout=10)
    patch(text=f"new body {h.suffix}")
    first.join(timeout=30)

    row = h.ms.fetch_one("SELECT title, text FROM captures WHERE id = %s::uuid", (cap_id,))
    assert (row["title"], row["text"]) == ("New title", f"new body {h.suffix}")
    final = f"New title\n\nnew body {h.suffix}"
    assert _note_text(h, note_id) == final
    assert _summaries(h, alice, note_id) == ([final], [])


def test_a_sweep_racing_a_save_ends_on_the_latest_text(household, monkeypatch):  # L4
    h = household
    alice = h.u["alice"]
    cap_id, note_id = _indexed_note(h, alice, f"start {h.suffix}")
    captures.patch_capture(
        h.ms,
        user_id=alice,
        capture_id=cap_id,
        body=CapturePatchRequest(text=f"first {h.suffix}"),
    )
    inside = threading.Event()
    embedder = config.get_embedder()
    real_embed = embedder.embed

    def slow_embed(text):
        if text.startswith("first"):
            inside.set()
            threading.Event().wait(0.4)
        return real_embed(text)

    monkeypatch.setattr(embedder, "embed", slow_embed)
    sweep = threading.Thread(
        target=capture_recall.sweep_recall_catch_up, args=(h.ms,), kwargs={"user_id": alice}
    )
    sweep.start()
    assert inside.wait(timeout=10)

    _edit(h, alice, cap_id, f"second {h.suffix}")
    sweep.join(timeout=30)

    assert _summaries(h, alice, note_id) == ([f"second {h.suffix}"], [])


def test_the_older_notes_move_keeps_updated_at(household):  # L5
    h = household
    alice = h.u["alice"]
    sql = (
        Path(__file__).resolve().parents[3] / "postgres/migrations/096-capture-chat-recall.sql"
    ).read_text()
    updates = re.findall(r"^UPDATE captures\n.*?;", sql, flags=re.M | re.S)
    assert len(updates) == 2
    past = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    ids = {}
    for status in ("pending", "failed", "indexed"):
        # As an older image leaves them; updated_at is set by the insert.
        ids[status] = str(
            h.ms.fetch_one(
                "INSERT INTO captures (user_id, status, text, updated_at) "
                "VALUES (%s, %s, %s, %s) RETURNING id",
                (alice, status, f"{status} {h.suffix}", past),
            )["id"]
        )

    for statement in updates:
        # Scoped to this test's member; the file's own WHERE stays.
        h.ms.execute(statement.rstrip(";") + " AND user_id = %s", (alice,))

    pending, failed = _row(h, ids["pending"]), _row(h, ids["failed"])
    assert (pending["status"], pending["in_chat"], pending["older_note_offer"]) == (
        "indexed",
        False,
        True,
    )
    assert pending["recall_state"] == "current"
    assert (failed["status"], failed["in_chat"], failed["recall_state"]) == (
        "indexed",
        True,
        "catching_up",
    )
    assert {_row(h, i)["updated_at"] for i in ids.values()} == {past}

    assert capture_recall.sweep_recall_catch_up(h.ms, user_id=alice) == 1

    assert f"failed {h.suffix}" in _recalled(f"failed {h.suffix}", alice)
    assert _recalled(f"pending {h.suffix}", alice) == []
    assert {_row(h, i)["updated_at"] for i in ids.values()} == {past}

    # The trigger still stamps a content change.
    _edit(h, alice, ids["failed"], f"changed {h.suffix}")
    assert _row(h, ids["failed"])["updated_at"] > past


def test_switch_off_removes_the_note_from_the_household(household):  # L6
    h = household
    alice, bob = h.u["alice"], h.u["bob"]
    text = f"Alarm code 2468 {h.suffix}"
    cap_id, note_id = _indexed_note(h, alice, text)
    _publish(h, alice, note_id)
    assert _recalled(text, bob) == [text]  # positive control

    detail = _save(h, alice, cap_id, in_chat=False)

    assert (detail.in_chat, detail.recall_state) == (False, "current")
    assert _summaries(h, alice, note_id) == ([], [])
    assert _note_rows(h, note_id) == 1  # the personal row only
    assert _recalled(text, bob) == []
    assert text not in _recalled(text, alice)

    _save(h, alice, cap_id, in_chat=True)
    assert text in _recalled(text, alice)
    assert _recalled(text, bob) == []  # never re-shared


def test_switch_off_retries_a_failed_household_delete(household, monkeypatch):  # L6b
    h = household
    alice, bob = h.u["alice"], h.u["bob"]
    text = f"Safe is behind the coats {h.suffix}"
    cap_id, note_id = _indexed_note(h, alice, text)
    _publish(h, alice, note_id)
    assert _recalled(text, bob) == [text]
    copy_point = projection.projection_point_id(CONV, note_id, "shared")
    real_delete = h.vs.delete

    def delete(collection, id):
        if id == copy_point:
            raise ConnectionError("qdrant timeout")
        return real_delete(collection=collection, id=id)

    monkeypatch.setattr(h.vs, "delete", delete)

    detail = _save(h, alice, cap_id, in_chat=False)

    assert detail.recall_state == "catching_up"
    assert _note_rows(h, note_id) == 2  # the copy row is kept for the retry

    monkeypatch.setattr(h.vs, "delete", real_delete)
    assert _sweep_now(h, alice) == 1

    assert _recalled(text, bob) == []
    assert _note_rows(h, note_id) == 1


def test_delete_removes_a_shared_note_for_everyone(household):  # L7
    h = household
    alice, bob = h.u["alice"], h.u["bob"]
    text = f"Old wifi password {h.suffix}"
    cap_id, note_id = _indexed_note(h, alice, text)
    _publish(h, alice, note_id)
    assert _recalled(text, bob) == [text]
    assert text in _recalled(text, alice)

    capture_recall.delete_note(h.ms, user_id=alice, capture_id=cap_id)

    assert _recalled(text, alice) == [] and _recalled(text, bob) == []
    assert _note_rows(h, note_id) == 0
    assert _row(h, cap_id) is None


def test_a_point_under_an_earlier_id_goes_with_the_next_edit(household):
    """The default-user claim re-tags a point's ``user_id`` but keeps its id."""
    h = household
    alice = h.u["alice"]
    old = f"Old shed code {h.suffix}"
    cap_id, note_id = _indexed_note(h, alice, old)
    h.vs.upsert(
        CONV,
        note_conversation_point_id("default", note_id),
        config.get_embedder().embed(old),
        memory.conversation_payload(
            item_id=note_id, summary=old, user_id=alice, scope="personal", note_id=note_id
        ),
    )

    _edit(h, alice, cap_id, f"New shed code {h.suffix}")

    assert _recalled(old, alice) == []


def test_using_older_notes_puts_them_in_chat(household):  # L8
    h = household
    alice = h.u["alice"]
    texts = [f"older one {h.suffix}", f"older two {h.suffix}"]
    for text in texts:
        h.ms.execute(
            "INSERT INTO captures (user_id, status, text, in_chat, older_note_offer) "
            "VALUES (%s, 'indexed', %s, FALSE, TRUE)",
            (alice, text),
        )
    assert capture_recall.older_notes_count(h.ms, user_id=alice) == 2
    assert all(_recalled(t, alice) == [] for t in texts)

    assert capture_recall.answer_older_notes(h.ms, user_id=alice, use_in_chat=True) == 2
    assert capture_recall.sweep_recall_catch_up(h.ms, user_id=alice) == 2

    assert all(t in _recalled(t, alice) for t in texts)
    assert capture_recall.older_notes_count(h.ms, user_id=alice) == 0


def test_a_recording_is_recalled_with_its_transcript(household, monkeypatch, tmp_path):  # L9
    import services.media_storage as media_storage
    from models.api_v1 import TranscriptionResult

    h = household
    alice = h.u["alice"]
    monkeypatch.setattr(media_storage, "_CAPTURE_MEDIA_ROOT", tmp_path.resolve())
    spoken = f"remember the dentist {h.suffix}"
    monkeypatch.setattr(
        captures,
        "transcribe_blob",
        lambda *a, **k: TranscriptionResult(
            text=spoken,
            language=None,
            duration_seconds=None,
            provider="stub",
            model="stub",
            segments=[],
        ),
    )
    cap_id, note_id = _indexed_note(h, alice, f"Voice {h.suffix}")
    att, _ = captures.add_capture_attachment(
        h.ms,
        user_id=alice,
        capture_id=cap_id,
        content=b"audio",
        mime_type="audio/webm",
        original_filename="a.webm",
        client_attachment_id=None,
    )

    captures.transcribe_attachment(h.ms, user_id=alice, capture_id=cap_id, attachment_id=att.id)
    capture_recall.sync_note_recall(h.ms, user_id=alice, capture_id=cap_id)

    both = f"Voice {h.suffix}\n\n{spoken}"
    assert both in _recalled(both, alice)

    captures.delete_capture_attachment(h.ms, user_id=alice, capture_id=cap_id, attachment_id=att.id)
    capture_recall.sync_note_recall(h.ms, user_id=alice, capture_id=cap_id)

    assert _summaries(h, alice, note_id) == ([f"Voice {h.suffix}"], [])


# ── No recall collection yet (LUM-1075) ─────────────────────────────────────


class _RenamedConversations:
    """The real QdrantStore, with ``conversations`` mapped to a collection that was never created.

    Every method is remapped, not only the ones these tests call: a ``collection``
    keyword or a first positional argument naming ``conversations`` is renamed, so no
    adapter call these services make reaches the shared tier-2 collection.
    (``create_collection(name=...)`` by keyword is not remapped; nothing here calls it.)
    """

    def __init__(self, real, name):
        self._real, self._name = real, name

    def __getattr__(self, attr):
        fn = getattr(self._real, attr)
        if not callable(fn):
            return fn

        def call(*a, **k):
            if k.get("collection") == CONV:
                k["collection"] = self._name
            elif a and a[0] == CONV:
                a = (self._name, *a[1:])
            return fn(*a, **k)

        return call


@pytest.fixture
def missing_conversations(household, monkeypatch):
    """Production services see a ``conversations`` collection that does not exist."""
    h = household
    name = f"lum1075-missing-{h.suffix}"
    assert not h.vs._client.collection_exists(collection_name=name)
    monkeypatch.setitem(config._instances, "vector_store", _RenamedConversations(h.vs, name))
    capture_recall.reset_embedder_pause()
    yield name
    assert not h.vs._client.collection_exists(collection_name=name)  # nothing created it


def _note_on_missing_collection(h, owner: str, text: str) -> tuple[str, str]:
    """Create a note as the route does; its point write fails on the missing collection."""
    created, _ = captures.create_capture(h.ms, user_id=owner, body=CaptureCreateRequest(text=text))
    capture_recall.sync_note_recall(h.ms, user_id=owner, capture_id=created.capture_id)
    detail = captures.get_capture(h.ms, user_id=owner, capture_id=created.capture_id)
    # Positive control: the embedder works, so the write really reached the missing
    # collection and failed there (not a wrapper that silently hit the real one).
    assert (detail.recall_state, detail.in_chat) == ("catching_up", True)
    assert _row(h, created.capture_id)["recall_error"].startswith("upsert_failed")
    assert detail.note_id
    return created.capture_id, detail.note_id


def test_deleting_from_a_collection_that_never_existed_is_a_no_op(  # L10
    household, missing_conversations
):
    h = household
    name = missing_conversations

    h.vs.delete(name, str(uuid.uuid4()))
    h.vs.delete_where(name, {"must": [{"key": "user_id", "match": {"value": h.u["alice"]}}]})

    assert not h.vs._client.collection_exists(collection_name=name)


def test_delete_works_with_no_recall_collection(household, missing_conversations):  # L11
    h = household
    alice = h.u["alice"]
    cap_id, note_id = _note_on_missing_collection(h, alice, f"Hall light bulb E27 {h.suffix}")

    capture_recall.delete_note(h.ms, user_id=alice, capture_id=cap_id)

    assert _row(h, cap_id) is None
    assert _note_rows(h, note_id) == 0


def test_switch_off_settles_with_no_recall_collection(household, missing_conversations):  # L12
    h = household
    alice = h.u["alice"]
    cap_id, _ = _note_on_missing_collection(h, alice, f"Boiler service in May {h.suffix}")

    detail = _save(h, alice, cap_id, in_chat=False)

    assert (detail.in_chat, detail.recall_state) == (False, "current")
    assert _row(h, cap_id)["recall_error"] is None


def test_chat_delete_settles_with_no_recall_collection(household, missing_conversations):  # L13
    h = household
    alice = h.u["alice"]
    cid = str(uuid.uuid4())
    h.ms.execute(
        "INSERT INTO web_conversations (conversation_id, user_id, message_count) "
        "VALUES (%s::uuid, %s, 0)",
        (cid, alice),
    )

    result = memory_purge.purge_session_memory(user_id=alice, session_id=cid)

    assert result.postgres_deleted and result.qdrant_deleted
    assert not result.partial
    assert not [e for e in result.errors if e.startswith("qdrant")]
    tomb = h.ms.fetch_one(
        "SELECT qdrant_deleted, resolved_at FROM purged_conversations "
        "WHERE user_id = %s AND conversation_id = %s::uuid",
        (alice, cid),
    )
    assert tomb["qdrant_deleted"] is True
    assert tomb["resolved_at"] is not None  # the sweeper never picks it up
    assert (
        h.ms.fetch_one(
            "SELECT 1 AS x FROM web_conversations WHERE conversation_id = %s::uuid", (cid,)
        )
        is None
    )
