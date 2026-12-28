# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Live proof that the graph follows an undo through reconcile (LUM-965, G2).

Real Postgres and real FalkorDB. Undo fires no graph event: it stamps the rows
stale, and ``reconcile_entities`` replays them and then prunes what Postgres no
longer backs (``graph/reconcile.py::_prune_merged_entity``). The hermetic
contract is ``services/lumogis-graph/tests/test_reconcile_prune.py``.

Each test uses its own graph (``lum965_<hex>``), deleted afterwards. These must
run with FalkorDB up and 0 skipped at verify: ``scripts/test-env.sh run --tier 2``.
"""

# ruff: noqa: F811

from __future__ import annotations

import importlib.util
import uuid

import pytest
from tests.integration._kg_live import _ent
from tests.integration._kg_live import _rel
from tests.integration._kg_live import live_falkordb_store
from tests.integration._kg_live import live_pg  # noqa: F401 — fixture
from tests.integration._kg_live import world  # noqa: F401 — fixture

if importlib.util.find_spec("plugins.graph") is None:
    pytest.skip(
        "plugins.graph not in tree (Core built without the graph plugin)",
        allow_module_level=True,
    )

import plugins.graph.writer  # noqa: F401 — puts services/lumogis-graph on sys.path
from graph import reconcile as graph_reconcile
from graph import writer as gw
from tests.conftest import MockEmbedder
from tests.conftest import MockVectorStore

import config
from services import entity_edit
from services import entity_merge


@pytest.fixture
def gs():
    yield from live_falkordb_store("lum965_")


@pytest.fixture
def env(world, gs, monkeypatch):
    ms = world["ms"]
    monkeypatch.setitem(config._instances, "vector_store", MockVectorStore())
    monkeypatch.setitem(config._instances, "embedder", MockEmbedder())
    monkeypatch.setattr(config, "get_graph_store", lambda *a, **k: gs)
    monkeypatch.setattr("services.entity_merge.hooks.fire_background", lambda *a, **k: None)
    monkeypatch.setenv("LUMOGIS_GRAPH_DEFAULT_BANK", "personal")
    world["gs"] = gs
    try:
        yield world
    finally:
        members = (world["alice"], world["bob"], world["nosharing"])
        for table in (
            "entity_merges",
            "entity_relations",
            "entity_edges",
            "known_distinct_entity_pairs",
        ):
            ms.execute(f"DELETE FROM {table} WHERE user_id IN (%s, %s, %s)", members)  # noqa: S608


def _mentions(gs, eid):
    rows = gs.query(
        "MATCH (s)-[r:MENTIONS]->(e) WHERE e.lumogis_id = $eid RETURN r.evidence_id AS ev",
        {"eid": eid},
    )
    return sorted(r["ev"] for r in rows)


def _reconcile():
    return graph_reconcile.reconcile_entities()


def _merge_and_project(ms, gs, w, lo, uid):
    """Project both, merge, run the webhook handler the way the hook would."""
    _reconcile()
    res = entity_merge.merge_entities(w, lo, uid, origin="member")
    gw.on_entity_merged(gs, winner_id=w, loser_id=lo, user_id=uid) if hasattr(
        gw, "on_entity_merged"
    ) else None
    return res


def _undo(user, merge_id):
    return entity_edit.undo_merge(user, merge_id)


def _user(uid):
    from auth import UserContext

    return UserContext(user_id=uid, is_authenticated=True)


def test_F0_prune_cypher_smoke(env):
    """The prune's statements parse and delete exactly the intended edge."""
    ms, gs, uid = env["ms"], env["gs"], env["alice"]
    a, b = _ent(ms, "A", uid), _ent(ms, "B", uid)
    _rel(ms, uid, a, "/d/keep.md")
    _rel(ms, uid, a, "/d/gone.md")
    _reconcile()
    assert _mentions(gs, a) == ["/d/gone.md", "/d/keep.md"]
    graph_reconcile._prune_merged_entity(
        gs, ms, entity_id=a, entity_type="PERSON", user_id=uid, keep_evidence=["/d/keep.md"]
    )
    assert _mentions(gs, a) == ["/d/keep.md"]
    # A typed edge with no backing row goes; one with a row stays.
    gs.query(
        "MATCH (x {lumogis_id: $a}), (y {lumogis_id: $b}) "
        "CREATE (x)-[:WORKS_WITH]->(y), (x)-[:KNOWS]->(y)",
        {"a": a, "b": b},
    )
    ms.execute(
        "INSERT INTO entity_edges (id, user_id, bank, src_entity_id, dst_entity_id, "
        "relation_type) VALUES (%s,%s,'personal',%s,%s,'KNOWS'), "
        "(%s,%s,'personal',%s,%s,'WORKS_WITH')",
        (uuid.uuid4().hex, uid, a, b, uuid.uuid4().hex, uid, b, a),
    )
    graph_reconcile._prune_merged_entity(
        gs, ms, entity_id=a, entity_type="PERSON", user_id=uid, keep_evidence=["/d/keep.md"]
    )
    kinds = sorted(
        r["t"]
        for r in gs.query(
            "MATCH (x {lumogis_id: $a})-[r]-(y) WHERE type(r) <> 'MENTIONS' RETURN type(r) AS t",
            {"a": a},
        )
    )
    assert kinds == ["KNOWS"]


def test_F1_undo_restores_loser_node_and_prunes_winner_mentions(env):
    ms, gs, uid = env["ms"], env["gs"], env["alice"]
    w = _ent(ms, "Dr. Meier", uid)
    lo = _ent(ms, "Dr. A. Meier", uid)
    y = _ent(ms, "Only Loser Knows", uid)
    _rel(ms, uid, w, "/d/w.md")
    _rel(ms, uid, lo, "/d/l.md")
    _rel(ms, uid, lo, "/d/l2.md")
    _rel(ms, uid, y, "/d/l2.md")  # co-occurs only with the loser
    _reconcile()
    res = entity_merge.merge_entities(w, lo, uid, origin="member")
    _reconcile()
    assert _mentions(gs, w) == ["/d/l.md", "/d/l2.md", "/d/w.md"]
    _undo(_user(uid), res.merge_id)
    counter = _reconcile()
    assert counter.get("prune_failed", 0) == 0
    assert _mentions(gs, lo) == ["/d/l.md", "/d/l2.md"]
    assert _mentions(gs, w) == ["/d/w.md"]

    # W has no co-occurrence edge to Y (they share no evidence); L has.
    def co(eid):
        return sorted(
            r["o"]
            for r in gs.query(
                "MATCH (a {lumogis_id: $e})-[r:RELATES_TO]-(o) "
                "WHERE r.co_occurrence_count IS NOT NULL RETURN o.lumogis_id AS o",
                {"e": eid},
            )
        )

    assert y not in co(w)
    assert y in co(lo)


def test_F2_undo_moves_typed_edge_back_in_graph(env):
    ms, gs, uid = env["ms"], env["gs"], env["alice"]
    w, lo, x = _ent(ms, "W", uid), _ent(ms, "L", uid), _ent(ms, "X", uid)
    _rel(ms, uid, w, "/d/w.md")
    _rel(ms, uid, lo, "/d/l.md")
    _rel(ms, uid, x, "/d/x.md")
    ms.execute(
        "INSERT INTO entity_edges (id, user_id, bank, src_entity_id, dst_entity_id, "
        "relation_type) VALUES (%s,%s,'personal',%s,%s,'WORKS_WITH')",
        (uuid.uuid4().hex, uid, lo, x),
    )
    _reconcile()
    graph_reconcile.reconcile_entity_edges()
    res = entity_merge.merge_entities(w, lo, uid, origin="member")
    _reconcile()
    graph_reconcile.reconcile_entity_edges()
    _undo(_user(uid), res.merge_id)
    _reconcile()
    graph_reconcile.reconcile_entity_edges()

    def works_with(src):
        return gs.query(
            "MATCH (a {lumogis_id: $s})-[r:WORKS_WITH]->(b {lumogis_id: $x}) RETURN count(r) AS n",
            {"s": src, "x": x},
        )[0]["n"]

    assert works_with(lo) == 1 and works_with(w) == 0


def test_F3_undo_discussed_in_follows_session(env):
    ms, gs, uid = env["ms"], env["gs"], env["alice"]
    w, lo = _ent(ms, "W", uid), _ent(ms, "L", uid)
    sid = str(uuid.uuid4())
    ms.execute(
        "INSERT INTO sessions (session_id, user_id, entity_ids, summary) VALUES (%s,%s,%s,'s')",
        (sid, uid, [lo]),
    )
    _rel(ms, uid, lo, sid, etype="SESSION", rtype="MENTIONED_IN_SESSION")
    _rel(ms, uid, w, "/d/w.md")
    _reconcile()
    graph_reconcile.reconcile_sessions()
    res = entity_merge.merge_entities(w, lo, uid, origin="member")
    _reconcile()
    graph_reconcile.reconcile_sessions()
    _undo(_user(uid), res.merge_id)
    _reconcile()
    graph_reconcile.reconcile_sessions()

    def discussed(eid):
        return gs.query(
            "MATCH (e {lumogis_id: $e})-[r:DISCUSSED_IN]->(s:Session {lumogis_id: $s}) "
            "RETURN count(r) AS n",
            {"e": eid, "s": sid},
        )[0]["n"]

    assert discussed(lo) == 1 and discussed(w) == 0


def test_F4_prune_keeps_legacy_session_edges(env):
    ms, gs, uid = env["ms"], env["gs"], env["alice"]
    w, lo = _ent(ms, "W", uid), _ent(ms, "L", uid)
    _rel(ms, uid, w, "/d/w.md")
    sid = str(uuid.uuid4())
    ms.execute(
        "INSERT INTO sessions (session_id, user_id, entity_ids, summary) VALUES (%s,%s,%s,'s')",
        (sid, uid, []),  # legacy: edges are resolved by name, not id
    )
    _reconcile()
    gs.create_node(
        labels=["Session"], properties={"lumogis_id": sid, "user_id": uid, "scope": "personal"}
    )
    gs.query(
        "MATCH (e {lumogis_id: $e}), (s:Session {lumogis_id: $s}) CREATE (e)-[:DISCUSSED_IN]->(s)",
        {"e": w, "s": sid},
    )
    res = entity_merge.merge_entities(w, lo, uid, origin="member")  # W is merge-involved
    _undo(_user(uid), res.merge_id)
    _reconcile()
    n = gs.query(
        "MATCH (e {lumogis_id: $e})-[r:DISCUSSED_IN]->(s {lumogis_id: $s}) RETURN count(r) AS n",
        {"e": w, "s": sid},
    )[0]["n"]
    assert n == 1


def test_negative_control_without_prune_the_survivor_keeps_loser_mentions(env, monkeypatch):
    """Proves F1 can fail: with the prune no-op'd the survivor keeps the loser's MENTIONS."""
    ms, gs, uid = env["ms"], env["gs"], env["alice"]
    w, lo = _ent(ms, "W", uid), _ent(ms, "L", uid)
    _rel(ms, uid, w, "/d/w.md")
    _rel(ms, uid, lo, "/d/l.md")
    _reconcile()
    res = entity_merge.merge_entities(w, lo, uid, origin="member")
    _reconcile()
    _undo(_user(uid), res.merge_id)
    monkeypatch.setattr(graph_reconcile, "_prune_merged_entity", lambda *a, **k: None)
    _reconcile()
    assert "/d/l.md" in _mentions(gs, w)


# --- a link that cannot be moved must not be lost ---------------------------


class _FailingStore:
    """The live store, but writing the given edge type fails while ``broken`` is set."""

    def __init__(self, gs, rel):
        self._gs, self._rel, self.broken = gs, rel, True

    def __getattr__(self, name):
        return getattr(self._gs, name)

    def query(self, cypher, params=None):
        if self.broken and f"MERGE (a)-[r:{self._rel}]" in cypher:
            raise RuntimeError("graph write failed")
        return self._gs.query(cypher, params)


def _chats(gs, eid):
    rows = gs.query(
        "MATCH (e)-[:DISCUSSED_IN]->(s) WHERE e.lumogis_id = $eid RETURN s.lumogis_id AS sid",
        {"eid": eid},
    )
    return [r["sid"] for r in rows]


def _exists(gs, eid):
    return bool(gs.query("MATCH (e) WHERE e.lumogis_id = $eid RETURN 1 AS x", {"eid": eid}))


def _merged_with_a_chat(env):
    """A committed merge whose graph half has not run: the chat is on the loser."""
    ms, gs, uid = env["ms"], env["gs"], env["alice"]
    w, lo = _ent(ms, "Winner", uid), _ent(ms, "Loser", uid)
    _rel(ms, uid, w, "/d/w.md")
    _rel(ms, uid, lo, "/d/lo.md")
    _reconcile()
    chat = str(uuid.uuid4())
    gw.project_session(
        gs, session_id=chat, summary="", topics=[], entities=[], entity_ids=[lo], user_id=uid
    )
    assert _chats(gs, lo) == [chat]
    entity_merge.merge_entities(w, lo, uid, origin="member")
    return w, lo, chat


def test_a_link_that_fails_to_move_keeps_the_loser_until_the_gc_moves_it(env, monkeypatch):
    gs, uid = env["gs"], env["alice"]
    w, lo, chat = _merged_with_a_chat(env)
    failing = _FailingStore(gs, "DISCUSSED_IN")
    monkeypatch.setattr(config, "get_graph_store", lambda *a, **k: failing)

    gw.on_entity_merged(winner_id=w, loser_id=lo, user_id=uid)
    assert _exists(gs, lo) and _chats(gs, lo) == [chat]

    # Still failing at the daily pass: kept, not deleted as an orphan.
    result = graph_reconcile.garbage_collect_orphan_nodes(force=True)
    assert _exists(gs, lo)
    assert (result["merges_finished"], result["deleted_failed"]) == (0, 1)

    failing.broken = False
    result = graph_reconcile.garbage_collect_orphan_nodes(force=True)
    assert (result["merges_finished"], result["deleted_failed"]) == (1, 0)
    assert not _exists(gs, lo)
    assert _chats(gs, w) == [chat]
    assert _mentions(gs, w) == ["/d/lo.md", "/d/w.md"]


def test_a_lost_merge_event_does_not_lose_the_chat_link(env):
    gs = env["gs"]
    w, lo, chat = _merged_with_a_chat(env)
    graph_reconcile.garbage_collect_orphan_nodes(force=True)
    assert not _exists(gs, lo) and _chats(gs, w) == [chat]


def test_finishing_a_merge_late_does_not_bring_back_a_mention_moved_away(env):
    """The next pass prunes it, because finishing the merge unstamps the survivor."""
    ms, gs = env["ms"], env["gs"]
    w, lo, _chat = _merged_with_a_chat(env)
    ms.execute(
        "DELETE FROM entity_relations WHERE source_id = %s AND evidence_id = '/d/lo.md'", (w,)
    )
    _reconcile()
    graph_reconcile.garbage_collect_orphan_nodes(force=True)
    _reconcile()
    assert _mentions(gs, w) == ["/d/w.md"]


def test_a_failed_merge_record_read_keeps_the_orphan(env, monkeypatch):
    gs = env["gs"]
    _w, lo, _chat = _merged_with_a_chat(env)

    class _NoRecords:
        def __getattr__(self, name):
            return getattr(env["ms"], name)

        def fetch_all(self, sql, params=None):
            if "FROM entity_merges" in sql:
                raise RuntimeError("read failed")
            return env["ms"].fetch_all(sql, params)

    monkeypatch.setattr(config, "get_metadata_store", lambda: _NoRecords())
    result = graph_reconcile.garbage_collect_orphan_nodes(force=True)
    assert _exists(gs, lo) and result["deleted_failed"] == 1
