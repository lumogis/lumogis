# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Live proof: unsharing an entry takes its shared graph node out at once (LUM-1083).

Real Postgres (``_kg_live.world``) and real FalkorDB (a per-test graph). The graph
writer runs in-process and ``hooks.fire_background`` is patched to call the handler
synchronously, so the after-commit ``ENTITY_UNSHARED`` fire of every remover runs the
real ``graph.writer.on_entity_unshared`` before the test reads anything.

Setup per test: Alice's personal "Clinic X" and "Dr. Meier" (projected as personal
graph nodes with a co-occurrence edge above the query threshold), both shared with the
household through ``projection.project_entity`` and ``graph.writer.on_document_shared``.
Bob is a household member who sees shared entries.

Skips when Postgres or FalkorDB is absent, and fails instead when
``LUMOGIS_REQUIRE_INTEGRATION_DB=1`` (tier 2 of ``scripts/test-env.sh``).
"""

from __future__ import annotations

import importlib.util
import json
import threading
import uuid

import hooks
import pytest
from auth import UserContext
from events import Event
from tests.conftest import MockEmbedder
from tests.conftest import MockVectorStore
from tests.integration._kg_live import _ent
from tests.integration._kg_live import live_falkordb_store
from tests.integration._kg_live import live_pg  # noqa: F401 — fixture
from tests.integration._kg_live import world  # noqa: F401 — fixture

if importlib.util.find_spec("plugins.graph") is None:
    pytest.skip(
        "plugins.graph not in tree (Core built without the graph plugin)",
        allow_module_level=True,
    )

import plugins.graph.writer  # noqa: F401, E402 — puts services/lumogis-graph on sys.path
import projection as graph_projection  # noqa: E402
from graph import query as graph_query  # noqa: E402
from graph import reconcile as graph_reconcile  # noqa: E402
from graph import writer as gw  # noqa: E402

import config  # noqa: E402
from services import document_purge  # noqa: E402
from services import projection  # noqa: E402

CLINIC = "Clinic X"
MEIER = "Dr. Meier"


@pytest.fixture
def gs():
    yield from live_falkordb_store("lum1083_")


@pytest.fixture
def env(world, gs, monkeypatch):  # noqa: F811
    ms = world["ms"]
    monkeypatch.setitem(config._instances, "vector_store", MockVectorStore())
    monkeypatch.setitem(config._instances, "embedder", MockEmbedder())
    monkeypatch.setattr(config, "get_graph_store", lambda *a, **k: gs)
    config.set_effective_graph_mode_for_process("inprocess")

    fired: list[tuple[str, dict]] = []

    def _fire(event, **kw):
        fired.append((event, kw))
        if event == Event.ENTITY_UNSHARED:
            gw.on_entity_unshared(**kw)
        elif event == Event.DOCUMENT_SHARED:
            gw.on_document_shared(**kw)

    monkeypatch.setattr(hooks, "fire_background", _fire)
    world["gs"] = gs
    world["fired"] = fired
    try:
        yield world
    finally:
        config.set_effective_graph_mode_for_process(None)
        config.clear_graph_mode_env_cache()
        members = (world["alice"], world["bob"], world["nosharing"])
        for table in ("entity_relations", "entity_deletions"):
            ms.execute(f"DELETE FROM {table} WHERE user_id IN (%s, %s, %s)", members)  # noqa: S608


def _ctx(uid: str) -> UserContext:
    return UserContext(user_id=uid, is_authenticated=True, role="user", allows_shared=True)


def _share(env, owner: str, name: str, *, kind: str = "PERSON") -> dict:
    """A personal entry (row + graph node) shared with the household (row only)."""
    ms, gs = env["ms"], env["gs"]
    src = _ent(ms, name, owner, etype=kind, mention_count=5)
    gw.project_entity(
        gs,
        entity_id=src,
        entity_type=kind,
        name=name,
        evidence_id="doc-1",
        evidence_type="DOCUMENT",
        user_id=owner,
    )
    row = projection.project_entity(
        {"entity_id": src, "name": name, "entity_type": kind},
        target_scope="shared",
        actor=_ctx(owner),
    )
    # context building seeds only entries mentioned often enough: give the shared copy enough
    ms.execute("UPDATE entities SET mention_count = 5 WHERE entity_id = %s", (row["entity_id"],))
    return {"src": src, "proj": str(row["entity_id"]), "name": name}


def _relate(gs, a: dict, b: dict, owner: str) -> None:
    """A personal RELATES_TO edge at the query threshold between two personal nodes."""
    gs.query(
        "MATCH (a {lumogis_id: $a, user_id: $u}), (b {lumogis_id: $b, user_id: $u}) "
        "MERGE (a)-[r:RELATES_TO {user_id: $u}]->(b) "
        "SET r.co_occurrence_count = $n, r.evidence_id = 'ev-1'",
        {
            "a": a["src"],
            "b": b["src"],
            "u": owner,
            "n": max(config.get_cooccurrence_threshold(), 3),
        },
    )


def _project_to_graph(owner: str, *entries: dict) -> None:
    gw.on_document_shared(
        file_path="/d.pdf",
        user_id=owner,
        entities=[{"src_entity_id": e["src"], "proj_entity_id": e["proj"]} for e in entries],
    )


@pytest.fixture
def shared_pair(env):
    """Alice's shared "Clinic X" and "Dr. Meier", projected to the shared graph."""
    alice = env["alice"]
    clinic = _share(env, alice, CLINIC, kind="ORGANISATION")
    meier = _share(env, alice, MEIER)
    _relate(env["gs"], clinic, meier, alice)
    _project_to_graph(alice, clinic, meier)
    return clinic, meier


def _shared_nodes(gs, proj: str) -> list[dict]:
    return gs.query(
        "MATCH (n:Entity) WHERE n.lumogis_id = $pid RETURN n.name AS name, n.user_id AS uid",
        {"pid": proj},
    )


def _shared_edges(gs, a: str, b: str) -> int:
    rows = gs.query(
        "MATCH (x:Entity {lumogis_id: $a})-[r:RELATES_TO]-(y:Entity {lumogis_id: $b}) "
        "RETURN count(r) AS c",
        {"a": a, "b": b},
    )
    return int(rows[0]["c"])


def _projected_at(ms, proj: str):
    return ms.fetch_one("SELECT graph_projected_at FROM entities WHERE entity_id = %s", (proj,))[
        "graph_projected_at"
    ]


def _readers(env, monkeypatch, clinic: dict, meier: dict, bob: str) -> dict[str, bool]:
    """Does each reader, run as Bob, show 'Dr. Meier'?"""
    gs = env["gs"]
    out: dict[str, bool] = {}
    ego = graph_query.ego_network(gs, clinic["proj"], bob)
    out["ego_network"] = any(MEIER == e.get("neighbor_name") for e in ego.get("edges", []))
    path = graph_query.shortest_path(gs, clinic["proj"], meier["proj"], bob)
    out["shortest_path"] = bool(path.get("found"))
    fragments: list[str] = []
    graph_query.on_context_building(
        query=f"What do we know about {CLINIC}?", context_fragments=fragments, user_id=bob
    )
    out["context"] = MEIER in " ".join(str(f) for f in fragments)
    ego_tool = json.loads(graph_query._handle_ego(gs, {"entity": CLINIC}, bob, 10))
    out["query_graph_ego"] = any(
        MEIER == n.get("neighbor_name") for n in ego_tool.get("neighbors", [])
    )
    out["node"] = bool(_shared_nodes(gs, meier["proj"]))
    return out


# ── L1 ───────────────────────────────────────────────────────────────────────


def test_unshare_removes_name_from_every_reader(env, shared_pair, monkeypatch):
    clinic, meier = shared_pair
    bob = env["bob"]

    before = _readers(env, monkeypatch, clinic, meier, bob)
    assert before == dict.fromkeys(before, True), f"positive control failed: {before}"

    assert projection.unproject_entity(meier["src"]) == 1

    after = _readers(env, monkeypatch, clinic, meier, bob)
    assert after == dict.fromkeys(after, False), f"a reader still shows the name: {after}"


# ── L2 ───────────────────────────────────────────────────────────────────────


def test_late_document_shared_after_unshare_writes_nothing(env, shared_pair):
    clinic, meier = shared_pair
    gs = env["gs"]
    projection.unproject_entity(meier["src"])

    _project_to_graph(env["alice"], clinic, meier)  # the original event, replayed late

    assert _shared_nodes(gs, meier["proj"]) == []
    assert _shared_edges(gs, clinic["proj"], meier["proj"]) == 0


# ── L3 ───────────────────────────────────────────────────────────────────────


def test_unshare_during_share_write_ends_without_node(env, monkeypatch):
    alice, gs, ms = env["alice"], env["gs"], env["ms"]
    meier = _share(env, alice, MEIER)
    real = graph_projection.project_entity_into_graph

    def _unshare_after_merge(**kw):
        ok = real(**kw)
        ms.execute("DELETE FROM entities WHERE entity_id = %s", (meier["proj"],))
        return ok

    monkeypatch.setattr(graph_projection, "project_entity_into_graph", _unshare_after_merge)
    _project_to_graph(alice, meier)

    assert _shared_nodes(gs, meier["proj"]) == []


# ── L4 ───────────────────────────────────────────────────────────────────────


def test_late_unshare_event_after_reshare_keeps_node(env, shared_pair):
    _, meier = shared_pair
    alice, gs, ms = env["alice"], env["gs"], env["ms"]

    assert projection.unproject_entity_ref(meier["src"])  # unshare, no event fired
    reshared = _share_again(env, alice, meier)
    assert reshared["proj"] == meier["proj"]  # same deterministic id
    _project_to_graph(alice, meier)
    stamp = _projected_at(ms, meier["proj"])

    gw.on_entity_unshared(
        user_id=alice, refs=[{"src_entity_id": meier["src"], "proj_entity_id": meier["proj"]}]
    )

    assert [n["name"] for n in _shared_nodes(gs, meier["proj"])] == [MEIER]
    assert _projected_at(ms, meier["proj"]) == stamp  # the handler never writes


def _share_again(env, owner: str, entry: dict) -> dict:
    row = projection.project_entity(
        {"entity_id": entry["src"], "name": entry["name"], "entity_type": "PERSON"},
        target_scope="shared",
        actor=_ctx(owner),
    )
    return {**entry, "proj": str(row["entity_id"])}


# ── L5 ───────────────────────────────────────────────────────────────────────


def test_teardown_never_touches_another_members_node(env, shared_pair):
    _, alice_meier = shared_pair
    alice, bob, gs = env["alice"], env["bob"], env["gs"]
    bob_meier = _share(env, bob, MEIER)
    _project_to_graph(bob, bob_meier)
    assert _shared_nodes(gs, bob_meier["proj"])

    projection.unproject_entity(alice_meier["src"])
    # Alice's event naming Bob's node (forged, replayed, or a wrong id) removes nothing of Bob's.
    gw.on_entity_unshared(
        user_id=alice, refs=[{"src_entity_id": "x", "proj_entity_id": bob_meier["proj"]}]
    )

    assert _shared_nodes(gs, alice_meier["proj"]) == []
    assert [n["uid"] for n in _shared_nodes(gs, bob_meier["proj"])] == [bob]


# ── L6 ───────────────────────────────────────────────────────────────────────


def test_late_share_cannot_hide_a_renamed_row(env, monkeypatch):
    alice, gs, ms = env["alice"], env["gs"], env["ms"]
    meier = _share(env, alice, MEIER)
    real_stamp = gw._stamp_graph_projected_at

    def _rename_then_stamp(*a, **kw):
        ms.execute("UPDATE entities SET name = 'Dr. Meyer' WHERE entity_id = %s", (meier["proj"],))
        return real_stamp(*a, **kw)

    monkeypatch.setattr(gw, "_stamp_graph_projected_at", _rename_then_stamp)
    _project_to_graph(alice, meier)
    monkeypatch.setattr(gw, "_stamp_graph_projected_at", real_stamp)

    assert _projected_at(ms, meier["proj"]) is None  # the guarded stamp did not hold

    graph_reconcile.reconcile_shared_entities()

    assert [n["name"] for n in _shared_nodes(gs, meier["proj"])] == ["Dr. Meyer"]
    assert _projected_at(ms, meier["proj"]) is not None


# ── L7 ───────────────────────────────────────────────────────────────────────


class _HidingStore:
    """Metadata store whose shared-only live read hides one entity (re-shared after the scan)."""

    def __init__(self, inner, hide: str):
        self._inner, self._hide = inner, hide

    def fetch_all(self, sql, params=None):
        rows = self._inner.fetch_all(sql, params)
        if "scope IN ('shared','system')" in sql:
            rows = [r for r in rows if str(r["entity_id"]) != self._hide]
        return rows

    def __getattr__(self, name):
        return getattr(self._inner, name)


def test_shared_orphan_sweep_removes_node_whose_row_is_gone(env, monkeypatch):
    alice, gs, ms = env["alice"], env["gs"], env["ms"]
    ghost = str(uuid.uuid4())  # real node ids are uuids (entities.entity_id)
    gs.create_node(
        labels=["Entity"],
        properties={
            "lumogis_id": ghost,
            "user_id": alice,
            "scope": "shared",
            "name": "Ghost",
            "entity_type": "PERSON",
            "published_from": "none",
        },
    )
    reshared = _share(env, alice, "Re-shared")
    _project_to_graph(alice, reshared)
    personal_orphan = f"orphan-{uuid.uuid4().hex[:8]}"
    gs.create_node(
        labels=["Person"],
        properties={"lumogis_id": personal_orphan, "user_id": alice, "scope": "personal"},
    )
    monkeypatch.setattr(config, "get_metadata_store", lambda: _HidingStore(ms, reshared["proj"]))

    result = graph_reconcile.garbage_collect_orphan_nodes(shared_only=True)

    assert _shared_nodes(gs, ghost) == []
    assert [n["name"] for n in _shared_nodes(gs, reshared["proj"])] == ["Re-shared"]
    assert result["shared_kept"] == 1 and result["deleted_ok"] == 1
    kept = gs.query(
        "MATCH (n:Person {lumogis_id: $l}) RETURN count(n) AS c", {"l": personal_orphan}
    )
    assert int(kept[0]["c"]) == 1


# ── L8 ───────────────────────────────────────────────────────────────────────


def test_purge_of_shared_document_removes_shared_nodes(env):
    alice, gs, ms = env["alice"], env["gs"], env["ms"]
    file_path = f"/uploads/{alice}/lum1083-{uuid.uuid4().hex[:6]}.md"
    survivor = _share(env, alice, "Survivor")
    orphan = _share(env, alice, "Orphan")
    for entry in (survivor, orphan):
        ms.execute(
            "INSERT INTO entity_relations "
            "(source_id, relation_type, evidence_type, evidence_id, user_id) "
            "VALUES (%s, 'MENTIONED_IN_DOCUMENT', 'DOCUMENT', %s, %s) ON CONFLICT DO NOTHING",
            (entry["src"], file_path, alice),
        )
    # a second document keeps the survivor alive as a personal entry; both shares were
    # created directly, so share_origin is 'user' for the survivor
    ms.execute(
        "UPDATE entities SET share_origin = 'document' WHERE entity_id = %s", (orphan["proj"],)
    )
    doc = ms.fetch_one(
        "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id, scope) "
        "VALUES (%s, %s, '.md', 1, %s, 'personal') RETURNING id",
        (file_path, "h-" + uuid.uuid4().hex, alice),
    )
    ms.execute(
        "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id, scope, "
        "published_from) VALUES (%s, %s, '.md', 1, %s, 'shared', %s)",
        (file_path, "h-" + uuid.uuid4().hex, alice, doc["id"]),
    )
    _project_to_graph(alice, survivor, orphan)
    assert _shared_nodes(gs, orphan["proj"])

    document_purge.purge_document(user_id=alice, document_id=int(doc["id"]))

    assert _shared_nodes(gs, orphan["proj"]) == []
    gone = ms.fetch_one("SELECT 1 AS x FROM entities WHERE entity_id = %s", (orphan["proj"],))
    assert gone is None


# ── L9 ───────────────────────────────────────────────────────────────────────


def test_share_and_unshare_races_end_matching_postgres(env):
    """Smoke test, not the proof: the bad interleaving is a few milliseconds wide.

    L3 and the hermetic converge tests are the deterministic proof."""
    alice, gs, ms = env["alice"], env["gs"], env["ms"]
    meier = _share(env, alice, MEIER)
    errors: list[BaseException] = []

    def _run(fn, barrier):
        barrier.wait(timeout=10)
        try:
            fn()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    for i in range(25):
        if i:
            _share_again(env, alice, meier)
        _project_to_graph(alice, meier)
        barrier = threading.Barrier(2)
        a = threading.Thread(target=_run, args=(lambda: _project_to_graph(alice, meier), barrier))
        b = threading.Thread(
            target=_run, args=(lambda: projection.unproject_entity(meier["src"]), barrier)
        )
        a.start()
        b.start()
        a.join(10)
        b.join(10)
        assert not a.is_alive() and not b.is_alive()

        row = ms.fetch_one(
            "SELECT name FROM entities WHERE entity_id = %s AND scope = 'shared'", (meier["proj"],)
        )
        nodes = _shared_nodes(gs, meier["proj"])
        assert (len(nodes) == 1) == (row is not None), f"iteration {i}: {row} vs {nodes}"
        if row is not None:
            assert nodes[0]["name"] == row["name"]
    assert not errors


# ── L20 (LUM-196) ────────────────────────────────────────────────────────────


def test_context_skips_neighbour_the_member_hid(env, shared_pair, monkeypatch):
    """Hide reaches the neighbour names in chat context and in ``query_graph`` ego.

    The raw ``ego_network`` keeps naming him: exclusion is passed in by its member-facing
    callers (``exclude_ids``), not applied inside it. Passing proves the ids from
    ``_hidden_entity_ids`` equal the ``lumogis_id`` values FalkorDB stores.
    """
    from services import entity_edit

    clinic, meier = shared_pair
    alice, bob = env["alice"], env["bob"]
    member_readers = ("context", "query_graph_ego")

    before = _readers(env, monkeypatch, clinic, meier, bob)
    assert all(before[r] for r in member_readers), f"positive control failed: {before}"

    entity_edit.hide_entry(_ctx(bob), meier["proj"])

    after = _readers(env, monkeypatch, clinic, meier, bob)
    assert not any(after[r] for r in member_readers), f"a reader still names him: {after}"
    assert after["ego_network"] is True  # the raw read is unchanged
    # Hide is the member's own view: Alice still sees him.
    alice_view = _readers(env, monkeypatch, clinic, meier, alice)
    assert all(alice_view[r] for r in member_readers), alice_view
