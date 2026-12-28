# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Every point says which vector space made it, and the others are renewed in place."""

from __future__ import annotations

import json
import math
import os
import time
import uuid
import zipfile
from datetime import datetime
from datetime import timezone
from types import SimpleNamespace

import httpx
import pytest
from auth import UserContext
from models.memory import SessionSummary
from models.signals import Signal
from qdrant_client.models import PointStruct
from services.chunking import Chunk
from tests._search_refresh_fakes import DIM
from tests._search_refresh_fakes import Embedder
from tests._search_refresh_fakes import Metadata
from tests._search_refresh_fakes import memory_store
from tests._search_refresh_fakes import vector

import config
from services import app_update
from services import capture_recall
from services import embed_text
from services import embedding_readiness
from services import entity_edit
from services import ingest
from services import memories
from services import memory
from services import note_links
from services import ollama_model_install
from services import projection
from services import search_refresh
from services import signal_processor

ME = "anna"
ACTOR = UserContext(user_id=ME, is_authenticated=True)


@pytest.fixture
def env(monkeypatch, tmp_path):
    search_refresh.reset_for_tests()
    e = SimpleNamespace(
        vs=memory_store(search_refresh.COLLECTIONS),
        ms=Metadata(),
        embedder=Embedder(),
    )
    for key, value in (
        ("vector_store", e.vs),
        ("metadata_store", e.ms),
        ("embedder", e.embedder),
    ):
        monkeypatch.setitem(config._instances, key, value)
    monkeypatch.setattr(search_refresh, "MAX_PAUSE_S", 0)
    monkeypatch.setattr(app_update, "_state_dir", lambda: tmp_path)
    monkeypatch.setattr(app_update, "run_in_progress", lambda: False)
    monkeypatch.setattr(ollama_model_install, "in_progress", lambda: False)
    e.state_dir = tmp_path
    yield e
    search_refresh.reset_for_tests()


def _space(env) -> str:
    """The space the embedder is in now, told to the store as at start-up."""
    search_refresh.activate(env.embedder, env.vs)
    return env.vs.embedding_space()


def _points(env, collection) -> dict[str, dict]:
    return {p["id"]: p for p in env.vs.scroll_collection(collection, with_vectors=True)}


def _add(env, payload, collection="conversations", vec=None, point_id=None) -> str:
    point_id = point_id or str(uuid.uuid4())
    env.vs.upsert(collection, point_id, vec or vector(point_id), payload)
    return point_id


def _add_raw(env, collection, point_id, vec, payload) -> None:
    """A point as an earlier version wrote it, past the adapter's mark."""
    point = PointStruct(id=point_id or str(uuid.uuid4()), vector=vec, payload=payload)
    env.vs._client.upsert(collection, [point])


def _dense(point) -> list[float]:
    v = point["vector"]
    return v[""] if isinstance(v, dict) else v


def _cos(a, b) -> float:
    return sum(x * y for x, y in zip(a, b)) / (math.hypot(*a) * math.hypot(*b))


def _renewed(env, point, text) -> bool:
    return _cos(_dense(point), vector(text, env.embedder.version)) > 0.999


def _mark(env, point_id, collection="conversations") -> str:
    return _points(env, collection)[point_id]["payload"]["embed_space"]


def _new_ollama(env) -> str:
    """Another behaviour of the same model, noticed as after a restart."""
    env.embedder.version = "new"
    return _space(env)


# --------------------------------------------------------------------- the space


def test_a_space_is_recognised_by_behaviour(env):
    first = search_refresh.resolve_space(env.embedder, env.ms)
    env.embedder.noise = 0.01
    assert search_refresh.resolve_space(env.embedder, env.ms).id == first.id
    env.embedder.noise = 0.0
    env.embedder.version = "new"
    second = search_refresh.resolve_space(env.embedder, env.ms)
    assert second.id != first.id and second.size == DIM
    env.embedder.size = DIM * 2
    assert search_refresh.resolve_space(env.embedder, env.ms).id not in (first.id, second.id)
    env.embedder.size, env.embedder.version = DIM, "old"
    assert search_refresh.resolve_space(env.embedder, env.ms).id == first.id


def test_five_spaces_are_kept_and_a_broken_list_is_replaced(env):
    for n in range(7):
        env.embedder.version = f"v{n}"
        search_refresh.resolve_space(env.embedder, env.ms)
    assert len(json.loads(env.ms.settings[search_refresh.SETTING])) == 5
    for broken in ("not json", '{"a": 1}', '[{"size": 16}, 3]'):
        env.ms.settings[search_refresh.SETTING] = broken
        assert search_refresh.resolve_space(env.embedder, env.ms).id


def test_without_a_stored_space_nothing_is_marked(env, monkeypatch):
    def broken(*_a):
        raise RuntimeError("postgres is away")

    monkeypatch.setattr(env.ms, "fetch_one", broken)
    search_refresh.activate(env.embedder, env.vs)
    assert env.vs.embedding_space() is None


# --------------------------------------------------------------------- the mark


@pytest.mark.parametrize("zero", [[0.0] * DIM, {"": [0.0] * DIM}], ids=["list", "named"])
def test_a_zero_vector_is_in_no_space(env, zero):
    _space(env)
    payload = {"embed_space": env.vs.embedding_space()}
    assert env.vs._marked(zero, payload) == {"embed_space": ""}


def test_the_mark_rules(env):
    env.vs.set_embedding_space("now")
    given = {"a": 1}
    assert env.vs._marked(vector("x"), given) == {"a": 1, "embed_space": "now"}
    assert env.vs._marked(vector("x"), {"embed_space": "then"}) == {"embed_space": "then"}
    assert given == {"a": 1}
    point = _add(env, given)
    assert _mark(env, point) == "now" and given == {"a": 1}
    env.vs._embedding_space = None
    assert env.vs._marked(vector("x"), {}) == {"embed_space": ""}


def test_search_does_not_hand_out_the_mark(env):
    _space(env)
    vec = vector("x")
    _add(env, {"text": "x"}, "documents", vec)
    _add(env, {"summary": "x"}, vec=vec)
    for collection, sparse in (("documents", "x"), ("documents", None), ("conversations", None)):
        (hit,) = env.vs.search(collection, vec, 5, 0.0, sparse_query=sparse)
        assert "embed_space" not in hit["payload"]


def test_points_deleted_meanwhile_are_passed_over(env):
    _space(env)
    a, b = _add(env, {"summary": "a"}), _add(env, {"summary": "b"})
    gone = str(uuid.uuid4())
    env.vs.update_vectors(
        "conversations", {a: vector("1"), gone: vector("2"), b: vector("3")}, "done"
    )
    env.vs.mark_points("conversations", [a, gone, b], "done")
    assert {p["payload"]["embed_space"] for p in _points(env, "conversations").values()} == {"done"}
    assert _cos(_dense(_points(env, "conversations")[b]), vector("3")) > 0.999
    assert gone not in _points(env, "conversations")


# ------------------------------------------------------- the texts, per writer


def _write_session(env):
    session_id = str(uuid.uuid4())
    env.ms.row = {"session_id": session_id}
    with pytest.MonkeyPatch.context() as m:
        m.setattr("services.memory_purge.is_conversation_purged", lambda **kw: False)
        m.setattr("services.conversations.assert_writable_conversation_id", lambda *a: None)
        memory.store_session(
            SessionSummary(session_id=session_id, summary="Zaun", topics=["Garten"]), ME
        )


def _write_note(env):
    capture_recall.upsert_note_recall_point(user_id=ME, note_id="n1", text="Milch kaufen")


def _write_page(env):
    note_links._write_link_point(
        user_id=ME,
        capture_id="c1",
        link_id="l1",
        url="https://example.org/a",
        title="Zaunbau",
        text="Holz und Pfosten",
    )


def _write_shared_note(env):
    projection.project_note({"note_id": "n1", "text": "Milch"}, target_scope="shared", actor=ACTOR)


def _write_shared_memo(env):
    projection.project_audio_memo(
        {"audio_id": "a1", "transcript": "Hallo Jürgen"}, target_scope="shared", actor=ACTOR
    )


def _write_shared_session(env):
    projection.project_session(
        {"session_id": "s1", "summary": "Zaun", "topics": ["Garten"]},
        target_scope="shared",
        actor=ACTOR,
    )


def _write_entry(env):
    env.ms.row = {"present": 1}
    assert entity_edit._refresh_search_point(
        {
            "entity_id": "e1",
            "user_id": ME,
            "name": "Ada",
            "entity_type": "PERSON",
            "context_tags": ["Tante"],
        }
    )


def _write_shared_entry(env):
    projection.project_entity(
        {"entity_id": "e1", "name": "Ada", "entity_type": "PERSON"},
        target_scope="shared",
        actor=ACTOR,
    )


def _write_memory(env):
    env.ms.memories["m1"] = "Der Schlüssel liegt im Schuppen"
    assert memories.embed_memory(
        "m1", user_id=ME, bank="coding", content=env.ms.memories["m1"], vs=env.vs
    )


def _write_signal(env):
    signal_id = str(uuid.uuid4())
    env.ms.signals[signal_id] = {
        "title": "Müllabfuhr",
        "content_summary": "Dienstag",
        "published_from": None,
    }
    now = datetime.now(timezone.utc)
    signal_processor._persist(
        Signal(
            signal_id=signal_id,
            source_id="src",
            title="Müllabfuhr",
            url="",
            published_at=now,
            content_summary="Dienstag",
            raw_content="",
            entities=[],
            topics=[],
            importance_score=0.0,
            relevance_score=0.0,
            notified=False,
            created_at=now,
            user_id=ME,
        )
    )


def _write_shared_signal(env):
    signal_id = str(uuid.uuid4())
    env.ms.row = {"signal_id": "copy"}
    projection.project_signal(
        {"signal_id": signal_id, "title": "Müllabfuhr", "content_summary": "Dienstag"},
        target_scope="shared",
        actor=ACTOR,
    )
    # The copy's own row, which the renewal reads by the id in the payload.
    (point,) = _points(env, "signals").values()
    point["payload"]["signal_id"] = copy = str(uuid.uuid4())
    env.vs._client.set_payload("signals", {"signal_id": copy}, [point["id"]])
    env.ms.signals[copy] = {
        "title": "Müllabfuhr",
        "content_summary": "Dienstag",
        "published_from": signal_id,
    }


def _write_chunks(env, heading_path=("Haus", "Dach")):
    ingest._ingest_chunked_text(
        user_id=ME,
        logical_path="/docs/a.md",
        file_type=".md",
        chunks=[Chunk("Die Ziegel sind neu.", "", None, None, tuple(heading_path))],
        point_id_for_chunk=lambda i: str(uuid.uuid5(uuid.NAMESPACE_URL, f"a{i}")),
        prune_stale=lambda written: None,
    )


def _write_plain_chunks(env):
    _write_chunks(env, ())


def _write_shared_chunks(env):
    _write_chunks(env)
    env.embedder.texts.clear()
    personal = next(iter(_points(env, "documents")))
    assert projection._project_file_chunks(
        {"id": 7, "user_id": ME, "file_path": "/docs/a.md"}, target_scope="shared"
    ) == (1, 0)
    env.vs.delete("documents", personal)
    # The copy took the vector, so what it was made from is the personal chunk's text.
    env.embedder.texts.append("Haus > Dach\n\nDie Ziegel sind neu.")


@pytest.mark.parametrize(
    "collection, write",
    [
        ("conversations", _write_session),
        ("conversations", _write_note),
        ("conversations", _write_page),
        ("conversations", _write_shared_note),
        ("conversations", _write_shared_memo),
        ("conversations", _write_shared_session),
        ("entities", _write_entry),
        ("entities", _write_shared_entry),
        ("memories", _write_memory),
        ("signals", _write_signal),
        ("signals", _write_shared_signal),
        ("documents", _write_chunks),
        ("documents", _write_plain_chunks),
        ("documents", _write_shared_chunks),
    ],
)
def test_the_renewal_computes_the_text_the_writer_embedded(env, collection, write):
    write(env)
    payloads = {i: p["payload"] for i, p in _points(env, collection).items()}
    assert len(payloads) == 1
    (text,) = search_refresh._texts(collection, payloads, env.ms).values()
    assert env.embedder.texts[-1] == text


def test_a_document_embedded_while_the_space_changed_counts_as_outdated(env):
    old = _space(env)
    env.embedder.on_batch = lambda _t: env.vs.set_embedding_space("newer")
    _write_chunks(env)
    (chunk,) = _points(env, "documents").values()
    assert chunk["payload"]["embed_space"] == old
    assert env.vs.count_outdated("documents", "newer") == 1


# ------------------------------------------------------------------------ the pass


def test_a_pass_renews_what_is_out_of_date_and_nothing_else(env):
    old = _space(env)
    unmarked = str(uuid.uuid4())
    _add_raw(env, "conversations", unmarked, vector("u"), {"summary": "unmarked", "k": 1})
    foreign = _add(env, {"summary": "foreign", "embed_space": "elsewhere"})
    zero = _add(env, {"summary": "zero"}, vec=[0.0] * DIM)
    chunk = _add(env, {"text": "Dach", "embed_space": ""}, "documents")
    new = _new_ollama(env)
    current = _add(env, {"summary": "current"}, vec=vector("kept"))
    assert new != old

    env.embedder.texts.clear()
    search_refresh.run_pass()

    points = _points(env, "conversations")
    for point_id, text in ((unmarked, "unmarked"), (foreign, "foreign"), (zero, "zero")):
        assert _renewed(env, points[point_id], text)
        assert points[point_id]["payload"]["embed_space"] == new
    assert points[unmarked]["payload"]["k"] == 1
    assert _cos(_dense(points[current]), vector("kept")) > 0.999
    stored = _points(env, "documents")[chunk]["vector"]
    assert "bm25" in stored and _renewed(env, {"vector": stored}, "Dach")
    s = search_refresh.status()
    assert (s.state, s.done, s.total, s.failed) == ("idle", 4, 4, 0)

    env.embedder.texts.clear()
    search_refresh.run_pass()
    assert len(env.embedder.texts) == len(search_refresh._PROBES)


def _around_the_write(env, monkeypatch, *, before=None, after=None) -> None:
    """Run a writer once, just before or just after the renewal writes its vectors."""
    write = env.vs.update_vectors

    def wrapped(collection, vectors, mark):
        monkeypatch.setattr(env.vs, "update_vectors", write)
        if before:
            before()
        write(collection, vectors, mark)
        if after:
            after()

    monkeypatch.setattr(env.vs, "update_vectors", wrapped)


def _save_newer(env, point) -> None:
    _add(env, {"summary": "second"}, vec=vector("second"), point_id=point)


def _holds(env, point_id, text, collection="conversations") -> bool:
    return _cos(_dense(_points(env, collection)[point_id]), vector(text)) > 0.999


@pytest.mark.parametrize("when", ["during the embedding", "after our write"])
def test_a_writer_keeps_its_newer_vector(env, monkeypatch, when):
    point = _add(env, {"summary": "first", "embed_space": ""})

    def save(*_):
        env.embedder.on_batch = None
        _save_newer(env, point)

    if when == "after our write":
        _around_the_write(env, monkeypatch, after=save)
    else:
        env.embedder.on_batch = save
    search_refresh.run_pass()
    assert _holds(env, point, "second")
    assert _mark(env, point) == env.vs.embedding_space()


@pytest.mark.parametrize("mark", ["elsewhere", ""])
def test_a_mark_a_writer_set_after_our_write_stays(env, monkeypatch, mark):
    point = _add(env, {"summary": "first", "embed_space": ""})

    def copy_in():  # a copy brings its own vector and that vector's mark, "" if it had none
        _add(env, {"summary": "first", "embed_space": mark}, point_id=point)

    _around_the_write(env, monkeypatch, after=copy_in)
    search_refresh.run_pass()
    assert _mark(env, point) == mark


def test_a_writer_just_before_our_write_is_renewed_by_the_next_pass(env, monkeypatch):
    point = _add(env, {"summary": "first", "embed_space": ""})
    _around_the_write(env, monkeypatch, before=lambda: _save_newer(env, point))
    search_refresh.run_pass()
    assert _mark(env, point) == search_refresh.RENEWING
    search_refresh.run_pass()
    assert _mark(env, point) == env.vs.embedding_space()
    assert _renewed(env, _points(env, "conversations")[point], "second")


def test_a_text_that_changes_in_postgres_meanwhile_is_not_marked(env):
    env.ms.memories["m1"] = "first"
    point = _add(env, {"memory_id": "m1", "embed_space": ""}, "memories")
    env.embedder.on_batch = lambda _t: env.ms.memories.update(m1="second")
    search_refresh.run_pass()
    assert _mark(env, point, "memories") == search_refresh.RENEWING


def test_a_signal_whose_point_is_written_before_its_row_is_left(env):
    signal_id = str(uuid.uuid4())
    env.ms.signals[signal_id] = {"title": "t", "content_summary": "first", "published_from": None}
    payload = {"signal_id": signal_id}
    point = _add(env, {**payload, "embed_space": ""}, "signals")

    def point_only(_texts):
        env.embedder.on_batch = None
        _add(env, payload, "signals", vector("second"), point_id=point)

    env.embedder.on_batch = point_only
    search_refresh.run_pass()
    assert _holds(env, point, "second", "signals")
    assert _mark(env, point, "signals") == env.vs.embedding_space()


def test_core_stopping_after_the_write_leaves_the_point_to_be_renewed(env, monkeypatch):
    class Stopped(BaseException):
        pass

    def stop():
        raise Stopped

    point = _add(env, {"summary": "first", "embed_space": ""})
    _around_the_write(env, monkeypatch, before=lambda: _save_newer(env, point), after=stop)
    with pytest.raises(Stopped):
        search_refresh.run_pass()
    assert _mark(env, point) == search_refresh.RENEWING


def test_a_point_deleted_meanwhile_stays_deleted(env):
    gone, kept = (
        _add(env, {"summary": "a", "embed_space": ""}),
        _add(env, {"summary": "b", "embed_space": ""}),
    )
    env.embedder.on_batch = lambda _t: env.vs.delete("conversations", gone)
    search_refresh.run_pass()
    assert list(_points(env, "conversations")) == [kept]
    assert _mark(env, kept) == env.vs.embedding_space()


def test_a_point_without_a_text_is_left_until_the_space_changes(env):
    old = _space(env)
    point = _add(env, {"memory_id": "gone", "embed_space": ""}, "memories", vector("stays"))
    search_refresh.run_pass()
    assert _mark(env, point, "memories") == f"-{old}"
    assert env.vs.count_outdated("memories", old) == 0
    assert _cos(_dense(_points(env, "memories")[point]), vector("stays")) > 0.999
    new = _new_ollama(env)
    env.ms.memories["gone"] = "back again"
    search_refresh.run_pass()
    assert _mark(env, point, "memories") == new


def test_an_embedder_that_goes_away_ends_the_pass_and_the_next_one_goes_on(env, caplog):
    points = [_add(env, {"summary": f"s{n}", "embed_space": ""}) for n in range(20)]

    batches = []

    def go_away(_texts):  # with the second batch: the first one is written
        batches.append(1)
        env.embedder.down = len(batches) == 2

    env.embedder.on_batch = go_away
    search_refresh.run_pass()
    assert search_refresh.status().state == "running"
    assert "the pass stopped (ConnectError)" in caplog.text
    assert sum(_mark(env, p) == "" for p in points) == 12

    env.embedder.down, env.embedder.on_batch = False, None
    search_refresh.run_pass()
    assert all(_mark(env, p) == env.vs.embedding_space() for p in points)
    assert search_refresh.status().state == "idle"


def test_a_model_that_changes_during_a_pass_gets_no_old_mark(env):
    old = _space(env)
    points = {_add(env, {"summary": f"s{n}", "embed_space": ""}): f"s{n}" for n in range(20)}
    batches = []

    def replace_ollama(_texts):
        batches.append(1)
        if len(batches) == 2:
            env.embedder.version = "new"

    env.embedder.on_batch = replace_ollama
    search_refresh.run_pass()
    new = env.vs.embedding_space()
    assert new != old and search_refresh.status().failed == 0
    marks = {p: _mark(env, p) for p in points}
    assert sorted(marks.values()) == sorted([old] * 8 + [""] * 12)
    assert all(_holds(env, p, text) for p, text in points.items() if marks[p] == old)

    assert _tick(env)
    stored = _points(env, "conversations")
    for point, text in points.items():
        assert stored[point]["payload"]["embed_space"] == new
        assert _renewed(env, stored[point], text)


def test_what_failed_as_the_model_changed_is_tried_again(env, monkeypatch):
    point = _add(env, {"summary": "s", "embed_space": ""})
    embed = env.embedder.embed

    def replaced(text):
        if text == "s":
            env.embedder.version = "new"
        return embed(text)

    monkeypatch.setattr(env.embedder, "embed", replaced)
    env.embedder.poison = {"s"}
    search_refresh.run_pass()
    assert search_refresh.status().failed == 0

    env.embedder.poison = set()
    assert _tick(env)
    assert _mark(env, point) == env.vs.embedding_space()


def test_one_text_that_cannot_be_embedded_is_skipped(env):
    poison = _add(env, {"summary": "poison", "embed_space": ""})
    others = [_add(env, {"summary": f"s{n}", "embed_space": ""}) for n in range(10)]
    env.embedder.poison = {"poison"}
    search_refresh.run_pass()
    assert all(_mark(env, p) == env.vs.embedding_space() for p in others)
    assert _mark(env, poison) == ""
    s = search_refresh.status()
    assert (s.state, s.failed) == ("failed_some", 1)
    env.embedder.texts.clear()
    search_refresh.run_pass()
    assert env.embedder.texts == list(search_refresh._PROBES)


def test_a_short_outage_does_not_count_a_text_as_failed(env, monkeypatch):
    point = _add(env, {"summary": "s", "embed_space": ""})
    embed, outages = env.embedder.embed, [True, True]  # the batch, then the single text

    def flaky(text):
        if text == "s" and outages:
            outages.pop()
            raise httpx.ConnectError("refused")
        return embed(text)

    monkeypatch.setattr(env.embedder, "embed", flaky)
    search_refresh.run_pass()
    assert _mark(env, point) == env.vs.embedding_space()
    assert search_refresh.status().failed == 0


@pytest.mark.parametrize("how", ["deleted", "saved again"])
def test_a_failed_piece_that_is_no_longer_outdated_is_forgotten(env, how):
    poison = _add(env, {"summary": "poison", "embed_space": ""})
    env.embedder.poison = {"poison"}
    search_refresh.run_pass()
    assert search_refresh.status().state == "failed_some"
    if how == "deleted":
        env.vs.delete("conversations", poison)
    else:
        _add(env, {"summary": "better"}, point_id=poison)
    assert not _tick(env)
    s = search_refresh.status()
    assert (s.state, s.failed) == ("idle", 0)


def _bad_signal(env) -> tuple[str, str]:
    payload = {"signal_id": f"urn:uuid:{uuid.uuid4()}", "embed_space": ""}
    return "signals", _add(env, payload, "signals")


def _bad_memory(env) -> tuple[str, str]:
    return "memories", _add(env, {"memory_id": "a\x00b", "embed_space": ""}, "memories")


@pytest.mark.parametrize("bad", [_bad_signal, _bad_memory])
def test_a_point_postgres_refuses_does_not_stop_the_renewal(env, bad):
    collection, bad_point = bad(env)
    if collection == "signals":
        good_id = str(uuid.uuid4())
        env.ms.signals[good_id] = {"title": "t", "content_summary": "s", "published_from": None}
        good = _add(env, {"signal_id": good_id, "embed_space": ""}, collection)
    else:
        env.ms.memories["m1"] = "s"
        good = _add(env, {"memory_id": "m1", "embed_space": ""}, collection)
    later = _add(env, {"summary": "later", "embed_space": ""})
    search_refresh.run_pass()
    assert _mark(env, good, collection) == env.vs.embedding_space()
    assert _mark(env, later) == env.vs.embedding_space()
    assert _mark(env, bad_point, collection) == ""
    s = search_refresh.status()
    assert (s.state, s.failed) == ("failed_some", 1)


def test_a_point_with_an_integer_id_is_renewed(env):
    env.vs.upsert("conversations", 5, vector("x"), {"summary": "five", "embed_space": ""})
    other = _add(env, {"summary": "other", "embed_space": ""})
    search_refresh.run_pass()
    assert _mark(env, "5") == _mark(env, other) == env.vs.embedding_space()
    assert _renewed(env, _points(env, "conversations")["5"], "five")


@pytest.mark.parametrize("down", ["metadata_store", "vector_store"])
def test_a_store_that_goes_away_blames_no_point(env, monkeypatch, caplog, down):
    point = _add(env, {"summary": "s", "embed_space": ""})

    def refused(*_a, **_kw):
        raise ConnectionError("refused")

    store = env.ms if down == "metadata_store" else env.vs
    monkeypatch.setattr(env.vs, "update_vectors", refused)
    monkeypatch.setattr(store, "ping", lambda: False)
    search_refresh.run_pass()
    assert "the pass stopped (ConnectionError)" in caplog.text
    assert search_refresh.status().failed == 0 and _mark(env, point) == ""


def test_a_store_that_goes_away_point_by_point_blames_no_point(env, monkeypatch, caplog):
    point = _add(env, {"summary": "s", "embed_space": ""})
    calls = []

    def write(*_a):
        calls.append(1)
        if len(calls) == 2:  # the batch failed while all answered; now Qdrant is gone
            monkeypatch.setattr(env.vs, "ping", lambda: False)
        raise ConnectionError("refused")

    monkeypatch.setattr(env.vs, "update_vectors", write)
    search_refresh.run_pass()
    assert "the pass stopped (ConnectionError)" in caplog.text
    assert search_refresh.status().failed == 0 and _mark(env, point) == ""


def test_older_shared_notes_and_memos_are_renewed_from_their_own_keys(env):
    note = _add(env, {"note_id": "n", "text": "Milch", "embed_space": ""})
    memo = _add(env, {"audio_id": "a", "transcript": "Hallo", "embed_space": ""})
    search_refresh.run_pass()
    for point, text in ((note, "Milch"), (memo, "Hallo")):
        assert _renewed(env, _points(env, "conversations")[point], text)
        assert _mark(env, point) == env.vs.embedding_space()


def test_a_batch_that_times_out_is_halved(env, monkeypatch):
    points = [_add(env, {"summary": f"s{n}", "embed_space": ""}) for n in range(4)]
    batch = env.embedder.embed_batch

    def slow(texts):
        if len(texts) > 1:
            raise httpx.ReadTimeout("slow")
        return batch(texts)

    monkeypatch.setattr(env.embedder, "embed_batch", slow)
    search_refresh.run_pass()
    assert all(_mark(env, p) == env.vs.embedding_space() for p in points)


def test_another_vector_size_is_reported_not_converted(env):
    point = _add(env, {"summary": "s", "embed_space": ""})
    env.embedder.size = DIM * 2
    search_refresh.run_pass()
    assert search_refresh.status().state == "wrong_size"
    assert _mark(env, point) == ""


# ------------------------------------------------------------------------ the job


def _tick(env) -> bool:
    """Run the job; True when it started a pass."""
    before = search_refresh._thread
    search_refresh.tick(SimpleNamespace(embedding_ready=True))
    started = search_refresh._thread is not before
    if started:
        search_refresh._thread.join(timeout=10)
    return started


def _marker(env, age_hours: float) -> None:
    marker = env.state_dir / app_update.MARKER_FILE_NAME
    marker.write_text("x")
    then = time.time() - age_hours * 3600
    os.utime(marker, (then, then))


def test_it_waits_for_an_unfinished_update(env, monkeypatch):
    _space(env)
    point = _add(env, {"summary": "s", "embed_space": ""})
    _marker(env, 1)
    assert not _tick(env)
    assert search_refresh.status().state == "waiting"
    _marker(env, 25)
    monkeypatch.setattr(app_update, "run_in_progress", lambda: True)
    assert not _tick(env)
    monkeypatch.setattr(app_update, "run_in_progress", lambda: False)
    monkeypatch.setattr(ollama_model_install, "in_progress", lambda: True)
    assert not _tick(env)
    assert _mark(env, point) == ""
    monkeypatch.setattr(ollama_model_install, "in_progress", lambda: False)
    assert _tick(env)
    assert _mark(env, point) == env.vs.embedding_space()


def test_an_update_alone_shows_no_waiting(env):
    _space(env)
    _marker(env, 1)
    assert not _tick(env)
    assert search_refresh.status().state == "idle"


def test_an_update_that_starts_stops_the_pass_before_the_next_batch(env):
    points = [_add(env, {"summary": f"s{n}", "embed_space": ""}) for n in range(20)]
    env.embedder.on_batch = lambda _t: _marker(env, 0)
    search_refresh.run_pass()
    assert sum(_mark(env, p) == "" for p in points) == 12
    assert search_refresh.status().state == "waiting"


def test_the_job_starts_one_pass_and_only_when_there_is_work(env, monkeypatch):
    _space(env)
    assert not _tick(env), "nothing out of date, and the space was just looked at"
    _add(env, {"summary": "s", "embed_space": ""})
    search_refresh.tick(SimpleNamespace(embedding_ready=False))
    assert search_refresh._thread is None
    monkeypatch.setattr(search_refresh, "_thread", SimpleNamespace(is_alive=lambda: True))
    assert not _tick(env)


def test_the_job_looks_at_the_space_once_an_hour(env, monkeypatch):
    old = _space(env)
    point = _add(env, {"summary": "s"})
    env.embedder.version = "new"  # Ollama changed while Core runs
    assert not _tick(env)
    monkeypatch.setattr(search_refresh, "_looked", time.monotonic() - search_refresh.LOOK_EVERY_S)
    assert _tick(env)
    assert _mark(env, point) not in ("", old)


# ----------------------------------------------------------------------- Health


@pytest.mark.parametrize(
    "state, code, words",
    [
        ("running", "search_index_refreshing", "3 of 9 pieces done"),
        ("waiting", "search_index_waiting", "once the update or model download has finished"),
        ("failed_some", "search_index_some_failed", "2 pieces could not be renewed"),
        ("wrong_size", "search_index_other_model", "(768 numbers per piece, the model set now"),
    ],
)
def test_health_says_what_is_going_on(env, state, code, words):
    search_refresh._set(state=state, done=3, total=9, failed=2, old_size=768, new_size=1024)
    (warning,) = search_refresh.warnings()
    assert warning.code == code and words in warning.message


def test_health_says_nothing_when_idle(env):
    assert search_refresh.warnings() == []


def test_another_model_at_start_is_reported_and_the_embedder_still_ready(env, caplog):
    env.vs = memory_store(search_refresh.COLLECTIONS, DIM * 2)
    config._instances["vector_store"] = env.vs
    state = SimpleNamespace()
    assert embedding_readiness.try_activate_embedding(state) and state.embedding_ready
    assert search_refresh.status().state == "wrong_size"
    assert "EMBEDDING_MODEL" in caplog.text
    assert env.vs.embedding_space()


# ------------------------------------------------------------- copies and imports


def test_a_shared_copy_keeps_the_mark_of_its_vector(env):
    now = _space(env)
    for n, mark in enumerate(({"embed_space": "old"}, {})):
        payload = {"user_id": ME, "file_path": "/docs/a.md", "scope": "personal", "text": "t"}
        _add_raw(env, "documents", None, vector(str(n)), {**payload, "chunk_index": n, **mark})
    projection._project_file_chunks(
        {"id": 7, "user_id": ME, "file_path": "/docs/a.md"}, target_scope="shared"
    )
    copies = {
        p["payload"]["chunk_index"]: p["payload"]["embed_space"]
        for p in _points(env, "documents").values()
        if p["payload"]["scope"] == "shared"
    }
    assert copies == {0: "old", 1: ""}
    assert now not in copies.values()


def test_a_shared_copy_embedded_anew_is_marked_current(env, monkeypatch):
    now = _space(env)
    chunk = {
        "id": "x",
        "vector": None,
        "payload": {"scope": "personal", "chunk_index": 0, "text": "t", "embed_space": "old"},
    }
    monkeypatch.setattr(env.vs, "scroll_collection", lambda *a, **kw: [chunk])
    assert projection._project_file_chunks(
        {"id": 7, "user_id": ME, "file_path": "/docs/a.md"}, target_scope="shared"
    ) == (1, 0)
    monkeypatch.undo()
    (copy,) = env.vs._client.scroll("documents")[0]
    assert copy.payload["embed_space"] == now


def test_a_kept_copy_keeps_the_mark_of_its_vector(env):
    from services import kept_items

    _space(env)
    for n, mark in enumerate(({"embed_space": "old"}, {})):
        payload = {"user_id": ME, "file_path": "/docs/a.md", "scope": "shared", "chunk_index": n}
        _add_raw(env, "documents", None, vector(str(n)), {**payload, **mark})
    kept_items._copy_chunks({"user_id": ME, "file_path": "/docs/a.md"}, "ben", "/docs/b.md")
    copies = {
        p["payload"]["chunk_index"]: p["payload"]["embed_space"]
        for p in _points(env, "documents").values()
        if p["payload"]["user_id"] == "ben"
    }
    assert copies == {0: "old", 1: ""}


def test_restore_empties_the_mark_and_the_pass_renews(env, monkeypatch, tmp_path):
    from routes import admin

    now = _space(env)
    ids = {c: str(uuid.uuid4()) for c in ("documents", "conversations", "entities")}
    payloads = {
        "documents": {"text": "Dach", "heading_path": ["Haus"], "embed_space": now},
        "conversations": {"session_id": "s1", "summary": "Zaun", "embed_space": now},
        "entities": {"name": "Ada", "entity_type": "PERSON", "embed_space": now},
    }
    archive = tmp_path / "backup.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for coll, point_id in ids.items():
            zf.writestr(
                f"qdrant/{coll}.json", json.dumps([{"id": point_id, "payload": payloads[coll]}])
            )
    env.ms.sources = {"s1"}
    monkeypatch.setattr(admin, "_BACKUP_DIR", tmp_path)
    admin.restore(admin.RestoreRequest(zip_path=str(archive)))
    for coll, point_id in ids.items():
        assert _mark(env, point_id, coll) == ""

    search_refresh.run_pass()
    text = embed_text.document_chunk(["Haus"], "Dach")
    assert _renewed(env, _points(env, "documents")[ids["documents"]], text)
    assert _mark(env, ids["entities"], "entities") == now


def test_restore_skips_chats_and_notes_that_are_gone(env, monkeypatch, tmp_path):
    from routes import admin

    payloads = [
        {"session_id": "s1", "summary": "there"},
        {"note_id": "n1", "summary": "there too"},
        {"note_id": "gone", "summary": "deleted since the backup"},
        {"summary": "no source"},
    ]
    points = [{"id": str(uuid.uuid4()), "payload": p} for p in payloads]
    archive = tmp_path / "backup.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("qdrant/conversations.json", json.dumps(points))
    env.ms.sources = {"s1", "n1"}
    monkeypatch.setattr(admin, "_BACKUP_DIR", tmp_path)
    done = admin.restore(admin.RestoreRequest(zip_path=str(archive)))
    assert done["skipped_conversations"] == 2
    assert done["restored"]["qdrant/conversations"] == 2
    assert set(_points(env, "conversations")) == {points[0]["id"], points[1]["id"]}


def test_an_import_empties_the_mark_and_the_pass_renews(env, monkeypatch, tmp_path):
    from tests.test_per_user_export_roundtrip import _RoundtripStore

    from services import user_export
    from services import users

    monkeypatch.setitem(config._instances, "metadata_store", _RoundtripStore())
    monkeypatch.setattr(user_export, "_USER_EXPORT_DIR", tmp_path)
    anna = users.create_user("anna@home.lan", "verylongpassword12", "user").id
    now = _space(env)
    _add(env, {"user_id": anna, "text": "Dach", "scope": "personal"}, "documents")
    _add(env, {"user_id": anna, "summary": "Zaun", "scope": "personal"})
    exported = user_export.export_user(anna)
    archive = next((tmp_path / anna).glob("export_*.zip"))
    assert exported and {p["payload"]["embed_space"] for p in _points(env, "documents").values()}

    new = user_export.import_user(archive, "anna2@home.lan", "verylongpassword12", "user")
    imported = [
        (coll, p)
        for coll in ("documents", "conversations")
        for p in _points(env, coll).values()
        if p["payload"]["user_id"] == new.new_user_id
    ]
    assert [p["payload"]["embed_space"] for _, p in imported] == ["", ""]

    search_refresh.run_pass()
    assert env.vs.count_outdated("documents", now) == 0
    assert env.vs.count_outdated("conversations", now) == 0
