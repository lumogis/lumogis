# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Live proof of the temporal write path and the merge transfer (LUM-569).

The unit tests (``services/lumogis-graph/tests/test_temporal.py``) can only check
Cypher strings. This module runs the same writes against a real FalkorDB, on one
throwaway graph per test, and the shared-evidence query against real Postgres.
"""

# ruff: noqa: F811

from __future__ import annotations

import importlib.util

import pytest
from tests.integration._kg_live import _ent
from tests.integration._kg_live import _rel
from tests.integration._kg_live import live_falkordb_store
from tests.integration._kg_live import live_pg  # noqa: F401 — fixture
from tests.integration._kg_live import world  # noqa: F401 — fixture

if importlib.util.find_spec("plugins.graph") is None:
    pytest.skip("plugins.graph not in tree", allow_module_level=True)

import plugins.graph.writer  # noqa: F401 — puts services/lumogis-graph on sys.path
from graph import temporal
from graph import writer as gw
from graph.query import shortest_path
from graph.reconcile import backfill_temporal_properties
from plugins.graph.temporal_pipeline import _latest_shared_evidence_for_pairs

import config

UID = "lum569-user"


@pytest.fixture
def gs(monkeypatch):
    for store in live_falkordb_store("lum569_"):
        monkeypatch.setattr(config, "get_graph_store", lambda *a, _s=store, **k: _s)
        monkeypatch.setenv("LUMOGIS_FF_TEMPORAL_KG", "true")
        yield store


class _NoEvidence:
    """Metadata store without shared evidence: the recount after a merge finds nothing."""

    def fetch_all(self, *_a, **_k):
        return []

    def fetch_one(self, *_a, **_k):
        return None


@pytest.fixture
def no_pg(monkeypatch):
    monkeypatch.setattr(config, "get_metadata_store", lambda: _NoEvidence())
    monkeypatch.setattr(config, "get_graph_max_cooccurrence_pairs", lambda: 100)


def _node(gs, lid, *, label="Person", uid=UID):
    props = "lumogis_id: $l, name: $l, scope: 'personal'" + (", user_id: $u" if uid else "")
    gs.query(f"CREATE (:{label} {{{props}}})", {"l": lid, "u": uid})


def _edge(gs, a, b, rel, *, b_uid=UID, **props):
    where = "b.user_id = $b_uid" if b_uid else "b.user_id IS NULL"
    items = ", ".join(f"{k}: ${k}" for k in props)
    gs.query(
        f"MATCH (a), (b) WHERE a.lumogis_id = $a AND b.lumogis_id = $b AND {where} "
        f"CREATE (a)-[:{rel} {{{items}}}]->(b)",
        {"a": a, "b": b, "b_uid": b_uid, **props},
    )


def _edges(gs, rel):
    return [
        (r["a"], r["b"], dict(r["p"]))
        for r in gs.query(
            f"MATCH (a)-[r:{rel}]->(b) RETURN a.lumogis_id AS a, b.lumogis_id AS b, "
            "properties(r) AS p ORDER BY a, b"
        )
    ]


def _merge(winner="w", loser="lo"):
    gw.on_entity_merged(winner_id=winner, loser_id=loser, user_id=UID)


# --- stamps and backfill ----------------------------------------------------


def test_stamps_reach_every_edge_with_its_own_uid_and_only_move_back(gs):
    for lid in ("a", "b", "c"):
        _node(gs, lid)
    _node(gs, "n1", label="Note")
    _node(gs, "s1", label="Session")
    for lid in ("a", "b", "c"):
        _edge(gs, "n1", lid, "MENTIONS", evidence_id="n1", user_id=UID)
        _edge(gs, lid, "s1", "DISCUSSED_IN", user_id=UID)
    for a, b in (("a", "b"), ("a", "c"), ("b", "c")):
        _edge(gs, a, b, "RELATES_TO", user_id=UID)

    early, late = temporal.parse_graph_ts("2025-01-01"), temporal.parse_graph_ts("2026-01-01")
    for at in (late, early, late):
        assert (
            temporal.stamp_valid_at_for_evidence(gs, evidence_id="n1", valid_at=at, user_id=UID)
            == 3
        )
        assert (
            temporal.stamp_valid_at_for_evidence(gs, evidence_id="s1", valid_at=at, user_id=UID)
            == 3
        )
        # (c, a) is given the wrong way round; (b, c) is not asked for.
        assert (
            temporal.stamp_valid_at_for_pairs(
                gs, pairs=[("a", "b"), ("c", "a")], valid_at=at, user_id=UID
            )
            == 2
        )

    mentions, discussed, related = (
        _edges(gs, r) for r in ("MENTIONS", "DISCUSSED_IN", "RELATES_TO")
    )
    stamped = [p for _, _, p in mentions + discussed + related if "valid_at" in p]
    assert len(stamped) == 8 and "valid_at" not in related[2][2]
    assert {p["valid_at"] for p in stamped} == {"2025-01-01T00:00:00Z"}
    assert len({p["edge_uid"] for p in stamped}) == 8


def test_backfill_batches_and_never_replaces_a_live_stamp(gs):
    for i in range(7):
        _node(gs, f"n{i}")
        _node(gs, f"m{i}")
        _edge(gs, f"n{i}", f"m{i}", "RELATES_TO", last_seen_at=f"2026-01-0{i + 1}T00:00:00.5+00:00")
    result = backfill_temporal_properties(gs=gs, batch_size=3)
    assert (result["edges_scanned"], result["edges_stamped"], result["edges_failed"]) == (7, 7, 0)
    props = [p for _, _, p in _edges(gs, "RELATES_TO")]
    assert sorted(p["valid_at"] for p in props) == [f"2026-01-0{i}T00:00:00Z" for i in range(1, 8)]
    assert len({p["edge_uid"] for p in props}) == 7

    # A stamp that lands between the backfill's read and its write wins.
    ((rid, src),) = [
        (r["rid"], r["src"])
        for r in gs.query("MATCH (a)-[r]->() RETURN id(r) AS rid, id(a) AS src LIMIT 1")
    ]
    before = sorted(p["valid_at"] for p in props)
    temporal.write_edge_stamps(gs, [{"rid": rid, "src": src, "v": "2020-01-01T00:00:00Z"}])
    assert sorted(p["valid_at"] for _, _, p in _edges(gs, "RELATES_TO")) == before
    assert backfill_temporal_properties(gs=gs)["edges_scanned"] == 0


# --- merge transfer ---------------------------------------------------------


def test_merge_leaves_one_edge_per_pair_for_types_without_evidence_id(gs, no_pg):
    for lid in ("w", "lo", "x"):
        _node(gs, lid)
    _node(gs, "s1", label="Session")
    _edge(gs, "w", "s1", "DISCUSSED_IN", user_id=UID, valid_at="2026-02-01T00:00:00Z", edge_uid="W")
    _edge(
        gs,
        "lo",
        "s1",
        "DISCUSSED_IN",
        user_id=UID,
        valid_at="2026-01-01T00:00:00Z",
        invalid_at="2026-03-01T00:00:00Z",
        edge_uid="L",
    )
    for a, b in (("w", "x"), ("lo", "x"), ("x", "w"), ("x", "lo"), ("lo", "w")):
        _edge(gs, a, b, "WORKS_WITH", user_id=UID)
    _merge()

    assert _edges(gs, "DISCUSSED_IN") == [
        ("w", "s1", {"user_id": UID, "valid_at": "2026-01-01T00:00:00Z", "edge_uid": "W"})
    ]
    # One edge each way, and the loser → winner edge did not become a self-loop.
    assert [(a, b) for a, b, _ in _edges(gs, "WORKS_WITH")] == [("w", "x"), ("x", "w")]


def test_merge_keeps_an_invalidated_edge_invalid(gs, no_pg):
    for lid in ("w", "lo"):
        _node(gs, lid)
    _node(gs, "s1", label="Session")
    props = {"user_id": UID, "invalid_at": "2026-03-01T00:00:00Z", "edge_uid": "L"}
    _edge(gs, "lo", "s1", "DISCUSSED_IN", **props)
    _merge()
    assert _edges(gs, "DISCUSSED_IN") == [("w", "s1", props)]


def test_merge_reconciles_with_an_edge_from_before_edges_had_user_id(gs, no_pg):
    for lid in ("w", "lo", "x"):
        _node(gs, lid)
    _edge(gs, "w", "x", "RELATES_TO", co_occurrence_count=9, last_seen_at="2026-05-01T00:00:00Z")
    _edge(gs, "lo", "x", "RELATES_TO", co_occurrence_count=2, last_seen_at="2026-01-01T00:00:00Z")
    _merge()
    ((_, _, props),) = _edges(gs, "RELATES_TO")
    assert props == {
        "co_occurrence_count": 9,
        "last_seen_at": "2026-05-01T00:00:00Z",
        "user_id": UID,
    }


def test_merge_keeps_an_edge_to_a_node_from_before_nodes_had_user_id(gs, no_pg):
    for lid in ("w", "lo"):
        _node(gs, lid)
    _node(gs, "old", uid=None)
    _edge(gs, "lo", "old", "RELATES_TO", b_uid=None, co_occurrence_count=2)
    _merge()
    assert _edges(gs, "RELATES_TO") == [("old", "w", {"co_occurrence_count": 2, "user_id": UID})]


def test_merge_does_not_attach_the_winner_to_another_members_document(gs, no_pg):
    """A Document's lumogis_id is its path, so two members can have the same one."""
    for lid in ("w", "lo"):
        _node(gs, lid)
    for uid in (UID, "someone-else"):
        _node(gs, "/d/same.pdf", label="Document", uid=uid)
    gs.query(
        "MATCH (d:Document {user_id: $u}), (e {lumogis_id: 'lo'}) "
        "CREATE (d)-[:MENTIONS {evidence_id: '/d/same.pdf', user_id: $u}]->(e)",
        {"u": UID},
    )
    _merge()
    rows = gs.query("MATCH (d:Document)-[:MENTIONS]->(e) RETURN d.user_id AS u, e.lumogis_id AS e")
    assert rows == [{"u": UID, "e": "w"}]


def test_merge_does_not_move_a_link_to_another_members_node(gs, no_pg):
    """A graph damaged by an earlier merge can hold one; the winner must not inherit it."""
    for lid in ("w", "lo"):
        _node(gs, lid)
    _node(gs, "theirs", uid="someone-else")
    _edge(gs, "lo", "theirs", "RELATES_TO", b_uid="someone-else", user_id=UID)
    _merge()
    assert _edges(gs, "RELATES_TO") == []


def test_merge_counts_shared_evidence_once(gs, world):
    """Both entries co-occur with X in the same document: 2 distinct items, not 3."""
    ms, uid = world["ms"], world["alice"]
    w, lo, x = (_ent(ms, n, uid) for n in ("W", "L", "X"))
    try:
        for lid in (w, lo, x):
            _node(gs, lid, uid=uid)
        for ent, ev in ((w, "/a"), (w, "/b"), (x, "/a"), (x, "/b")):
            _rel(ms, uid, ent, ev)  # as Postgres stands after the merge
        for ent, n in ((w, 1), (lo, 2)):
            a, b = sorted((ent, x))
            _edge(gs, a, b, "RELATES_TO", b_uid=uid, user_id=uid, co_occurrence_count=n)
        gw.on_entity_merged(winner_id=w, loser_id=lo, user_id=uid)
        ((_, _, props),) = _edges(gs, "RELATES_TO")
        assert props["co_occurrence_count"] == 2
    finally:
        ms.execute("DELETE FROM entity_relations WHERE user_id = %s", (uid,))


# --- reads and the retry ----------------------------------------------------


def test_shortest_path_goes_round_a_superseded_edge(gs, monkeypatch):
    for lid in ("a", "b", "c"):
        _node(gs, lid)
    _edge(gs, "a", "b", "RELATES_TO", user_id=UID, invalid_at="2026-01-01T00:00:00Z")
    _edge(gs, "a", "c", "RELATES_TO", user_id=UID)
    _edge(gs, "b", "c", "RELATES_TO", user_id=UID)
    assert shortest_path(gs, "a", "b", UID)["node_ids"] == ["a", "c", "b"]
    assert shortest_path(gs, "a", "b", UID, max_depth=1)["found"] is False
    monkeypatch.setenv("LUMOGIS_FF_TEMPORAL_KG", "false")
    assert shortest_path(gs, "a", "b", UID)["node_ids"] == ["a", "b"]


def test_retry_requeues_judge_failed_once_and_survives_the_backfill(gs):
    def note(lid):
        return gs.query(
            "MATCH (n:Note) WHERE n.lumogis_id = $l RETURN properties(n) AS p", {"l": lid}
        )[0]["p"]

    def stamp(lid, status):
        temporal.stamp_temporal_checked(
            gs, evidence_id=lid, evidence_type="NOTE", user_id=UID, status=status
        )

    stamp("failed", "judge_failed")
    stamp("fine", "ok")
    assert temporal.retry_judge_failed(gs) == 1
    assert temporal.retry_judge_failed(gs) == 0
    assert (
        "temporal_checked_at" not in note("failed")
        and note("fine")["temporal_check_status"] == "ok"
    )
    # The nightly backfill marks unstamped old episodes as history; not this one.
    backfill_temporal_properties(gs=gs)
    assert "temporal_check_status" not in note("failed")
    stamp("failed", "judge_failed")
    assert note("failed")["temporal_check_status"] == "judge_failed"
    assert "temporal_retry" not in note("failed")


def test_latest_shared_evidence_for_many_pairs(world):
    ms, uid = world["ms"], world["alice"]
    a, b, c = (_ent(ms, n, uid) for n in "ABC")
    try:
        for ent, ev, day in (
            (a, "/old", 1),
            (b, "/old", 1),
            (a, "/new", 5),
            (b, "/new", 2),
            (a, "/only-a", 9),
            (c, "/only-c", 9),
        ):
            rid = _rel(ms, uid, ent, ev)
            ms.execute(
                "UPDATE entity_relations SET created_at = %s WHERE id = %s",
                (f"2026-01-0{day}T00:00:00Z", rid),
            )
        found = _latest_shared_evidence_for_pairs(ms, [(a, b), (b, a), (a, c)], uid)
        assert found == {(a, b): ("/new", "DOCUMENT"), (b, a): ("/new", "DOCUMENT")}
        assert _latest_shared_evidence_for_pairs(ms, [(a, b)], world["bob"]) == {}
    finally:
        ms.execute("DELETE FROM entity_relations WHERE user_id = %s", (uid,))
