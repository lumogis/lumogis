# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Live proof that the graph follows a split through reconcile (LUM-968).

Real Postgres and real FalkorDB. A split fires no graph event: it marks the original
(``entities.graph_prune_pending_at``) and leaves the new row unprojected, and
``reconcile_entities`` projects the new row and prunes what Postgres no longer backs
from the original, then clears the mark. The hermetic contract is
``services/lumogis-graph/tests/test_reconcile_prune.py`` (G8 to G13).

Each test uses its own graph (``lum968_<hex>``), deleted afterwards. These must run
with FalkorDB up and 0 skipped at verify: ``scripts/test-env.sh run --tier 2``.
"""

# ruff: noqa: F811

from __future__ import annotations

import importlib.util
import uuid

import pytest
from tests.integration._kg_live import _ent
from tests.integration._kg_live import _rel
from tests.integration._kg_live import _session
from tests.integration._kg_live import _version
from tests.integration._kg_live import live_falkordb_store
from tests.integration._kg_live import live_pg  # noqa: F401 — fixture
from tests.integration._kg_live import world  # noqa: F401 — fixture

if importlib.util.find_spec("plugins.graph") is None:
    pytest.skip(
        "plugins.graph not in tree (Core built without the graph plugin)",
        allow_module_level=True,
    )

import plugins.graph.writer  # noqa: F401 — puts services/lumogis-graph on sys.path
from auth import UserContext
from graph import reconcile as graph_reconcile
from tests.conftest import MockEmbedder
from tests.conftest import MockVectorStore

import config
from services import entity_edges
from services import entity_edit


@pytest.fixture
def gs():
    yield from live_falkordb_store("lum968_")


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
            "entity_relations",
            "entity_edges",
            "entity_name_rules",
            "known_distinct_entity_pairs",
        ):
            ms.execute(f"DELETE FROM {table} WHERE user_id IN (%s, %s, %s)", members)  # noqa: S608


def _user(uid):
    return UserContext(user_id=uid, is_authenticated=True, role="user", allows_shared=True)


def _split(ms, uid, eid, rels, name="Peter K"):
    return entity_edit.split_entry(
        _user(uid),
        eid,
        version=_version(ms, eid),
        name=name,
        relation_ids=rels,
        other_names=[],
        remove_from_original=[],
    )


def _mentions(gs, eid):
    rows = gs.query(
        "MATCH (s)-[r:MENTIONS]->(e) WHERE e.lumogis_id = $eid RETURN r.evidence_id AS ev",
        {"eid": eid},
    )
    return sorted(r["ev"] for r in rows)


def _discussed(gs, eid, sid):
    return gs.query(
        "MATCH (e {lumogis_id: $e})-[r:DISCUSSED_IN]->(s:Session {lumogis_id: $s}) "
        "RETURN count(r) AS n",
        {"e": eid, "s": sid},
    )[0]["n"]


def _mark(ms, eid):
    return ms.fetch_one(
        "SELECT graph_prune_pending_at AS m FROM entities WHERE entity_id = %s", (eid,)
    )["m"]


def _reconcile_all():
    graph_reconcile.reconcile_entities()
    graph_reconcile.reconcile_sessions()
    graph_reconcile.reconcile_entity_edges()


# Residual (in-code, considered, not filed): the prune never touches
# ``_PRUNE_PROTECTED_EDGE_TYPES`` (the code-structure edges CALLS, DEPENDS_ON,
# IMPLEMENTS, SUPERSEDES among them). A split moves such an edge in Postgres but the
# graph keeps a copy on the original. They are written by the code graph between code
# entities, which a member's split does not target; a type that is not protected
# (PART_OF here) follows.


def test_F1_the_graph_follows_a_split_at_reconcile(env):
    ms, gs, uid = env["ms"], env["gs"], env["alice"]
    p = _ent(ms, "Peter", uid, aliases=["Pete"], mention_count=3)
    _rel(ms, uid, p, "/d/d1.md")
    r2 = _rel(ms, uid, p, "/d/d2.md")
    sid = _session(ms, uid, p)
    r3 = _rel(ms, uid, p, sid, etype="SESSION", rtype="MENTIONED_IN_SESSION")
    _reconcile_all()
    # a session's mention is a MENTIONS edge from the session node, as well as DISCUSSED_IN
    assert _mentions(gs, p) == sorted(["/d/d1.md", "/d/d2.md", sid]) and _discussed(gs, p, sid) == 1

    new = str(_split(ms, uid, p, [r2, r3]).new_row["entity_id"])
    assert _mark(ms, p) is not None
    _reconcile_all()

    assert _mentions(gs, p) == ["/d/d1.md"] and _discussed(gs, p, sid) == 0
    assert _mentions(gs, new) == sorted(["/d/d2.md", sid]) and _discussed(gs, new, sid) == 1
    assert _mark(ms, p) is None


def test_F2_a_second_pass_prunes_nothing_and_does_not_reselect_the_original(env):
    ms, uid = env["ms"], env["alice"]
    p = _ent(ms, "Peter", uid)
    _rel(ms, uid, p, "/d/d1.md")
    r2 = _rel(ms, uid, p, "/d/d2.md")
    _split(ms, uid, p, [r2])
    graph_reconcile.reconcile_entities()
    again = graph_reconcile.reconcile_entities()
    assert again["scanned"] == 0 and again.get("prune_failed", 0) == 0


def test_F3_deleting_the_new_entry_first_still_prunes_the_original(env):
    ms, gs, uid = env["ms"], env["gs"], env["alice"]
    p = _ent(ms, "Peter", uid)
    _rel(ms, uid, p, "/d/d1.md")
    r2 = _rel(ms, uid, p, "/d/d2.md")
    graph_reconcile.reconcile_entities()
    assert _mentions(gs, p) == ["/d/d1.md", "/d/d2.md"]
    new = str(_split(ms, uid, p, [r2]).new_row["entity_id"])
    entity_edit.delete_entry(_user(uid), new, version=_version(ms, new))
    graph_reconcile.reconcile_entities()
    # the mark, not the "not the same" pair (which went with the new entry), drives the prune
    assert _mentions(gs, p) == ["/d/d1.md"]
    assert _mark(ms, p) is None


def test_F4_a_plain_mention_move_between_unrelated_entries_is_pruned_too(env):
    ms, gs, uid = env["ms"], env["gs"], env["alice"]
    a, b = _ent(ms, "Alpha", uid), _ent(ms, "Beta", uid)
    _rel(ms, uid, a, "/d/a1.md")
    r2 = _rel(ms, uid, a, "/d/a2.md")
    _rel(ms, uid, b, "/d/b1.md")
    graph_reconcile.reconcile_entities()
    entity_edit.move_mentions(
        _user(uid), a, b, relation_ids=[r2], version=_version(ms, a), to_version=_version(ms, b)
    )
    graph_reconcile.reconcile_entities()
    assert _mentions(gs, a) == ["/d/a1.md"]
    assert _mentions(gs, b) == ["/d/a2.md", "/d/b1.md"]


def _typed(gs, eid):
    rows = gs.query("MATCH (x {lumogis_id: $e})-[r:PART_OF]-(y) RETURN count(r) AS n", {"e": eid})
    return rows[0]["n"]


def test_F5_a_typed_edge_follows_its_moved_evidence(env):
    ms, gs, uid = env["ms"], env["gs"], env["alice"]
    p = _ent(ms, "Peter", uid)
    acme = _ent(ms, "Acme", uid, etype="ORG")
    _rel(ms, uid, p, "mem-kept", etype="MEMORY", rtype="MENTIONED_IN_MEMORY")
    moved = _rel(ms, uid, p, "mem-moved", etype="MEMORY", rtype="MENTIONED_IN_MEMORY")
    _rel(ms, uid, acme, "/d/acme.md")
    entity_edges.store_edge(
        user_id=uid,
        bank="personal",
        src_entity_id=p,
        dst_entity_id=acme,
        relation_type="PART_OF",
        evidence_id="mem-moved",
        ms=ms,
    )
    _reconcile_all()
    assert _typed(gs, p) == 1

    new = str(_split(ms, uid, p, [moved]).new_row["entity_id"])
    # the pass order run_reconciliation uses: the new node exists before the edge write
    _reconcile_all()
    assert _typed(gs, new) == 1 and _typed(gs, p) == 0
    assert uuid.UUID(new)
