# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Live proof: links in the graph follow Postgres (LUM-1178).

Real Postgres (``_kg_live.world``) and real FalkorDB, one fresh graph per bank and
test. Personal links come from the real writer, household copies from the real
share projection; a race is forced by writing a row just before the pass's own
graph write.

Skips when Postgres or FalkorDB is absent, and fails instead when
``LUMOGIS_REQUIRE_INTEGRATION_DB=1``.
"""

from __future__ import annotations

import importlib.util
import uuid

import pytest
from tests.integration._kg_live import _ent
from tests.integration._kg_live import _rel
from tests.integration._kg_live import live_falkordb_store
from tests.integration._kg_live import live_pg  # noqa: F401 - fixture
from tests.integration._kg_live import world  # noqa: F401 - fixture

if importlib.util.find_spec("plugins.graph") is None:
    pytest.skip("plugins.graph not in tree", allow_module_level=True)

import plugins.graph.writer  # noqa: F401, E402 - puts services/lumogis-graph on sys.path
import projection as graph_projection  # noqa: E402
from graph import evidence_cleanup  # noqa: E402
from graph import legacy_owner  # noqa: E402
from graph import reconcile  # noqa: E402
from graph import writer as gw  # noqa: E402

import config  # noqa: E402


@pytest.fixture
def gs():
    yield from live_falkordb_store("lum1178_")


@pytest.fixture
def coding():
    yield from live_falkordb_store("lum1178_coding_")


@pytest.fixture
def env(world, gs, coding, monkeypatch):  # noqa: F811
    monkeypatch.setenv("GRAPH_BACKEND", "falkordb")
    monkeypatch.delenv("LUMOGIS_FF_TEMPORAL_KG", raising=False)
    monkeypatch.delenv("LUMOGIS_GRAPH_DEFAULT_BANK", raising=False)
    for bank, store in (("personal", gs), ("coding", coding)):
        monkeypatch.setitem(config._instances, config._graph_store_cache_key(bank), store)
    monkeypatch.setattr(config, "get_graph_max_cooccurrence_pairs", lambda: 100)
    ms = world["ms"]
    members = (world["alice"], world["bob"])
    world.update(gs=gs, coding=coding)
    try:
        yield world
    finally:
        # ``world`` removes the entries (their relations go with them).
        for table in ("entity_edges", "entity_relations"):
            ms.execute(f"DELETE FROM {table} WHERE user_id IN (%s, %s)", members)  # noqa: S608
        ms.execute("DELETE FROM entity_relations WHERE evidence_id LIKE %s", (world["sfx"] + "%",))


# ── seeding ──────────────────────────────────────────────────────────────────


def _entry(env, uid, name, *, gs=None) -> str:
    eid = _ent(env["ms"], f"{name} {env['sfx']}", uid)
    (gs or env["gs"]).create_node(
        labels=["Person"], properties={"lumogis_id": eid, "user_id": uid, "scope": "personal"}
    )
    return eid


def _documents(env, uid, entries, *names) -> None:
    """Each document names every one of ``entries``."""
    for name in names:
        for eid in entries:
            _rel(env["ms"], uid, eid, f"{env['sfx']}-{name}")


def _delete_documents(env, *names) -> None:
    env["ms"].execute(
        "DELETE FROM entity_relations WHERE evidence_id = ANY(%s)",
        ([f"{env['sfx']}-{n}" for n in names],),
    )


def _project(env, uid, eid) -> None:
    gw._update_cooccurrence_edges(env["gs"], eid, uid, None)


def _share(env, uid, eid) -> str:
    """The household copy of an entry: row, node and the links to other copies."""
    proj = _ent(env["ms"], f"shared {eid[:8]}", uid, scope="shared", published_from=eid)
    assert graph_projection.project_entity_into_graph(
        src_entity_id=eid,
        proj_entity_id=proj,
        target_scope="shared",
        actor_user_id=uid,
        name="shared",
        entity_type="PERSON",
    )
    return proj


def _links(gs, a, b, rel="RELATES_TO") -> list[dict]:
    return gs.query(
        f"MATCH (x {{lumogis_id: $a}})-[r:{rel}]-(y {{lumogis_id: $b}}) "
        "RETURN r.co_occurrence_count AS c, r.invalid_at AS invalid_at",
        {"a": a, "b": b},
    )


def _count(gs, a, b):
    """The link's count; ``None`` without one, ``"gone"`` without a link."""
    rows = _links(gs, a, b)
    return rows[0]["c"] if rows else "gone"


def _edge(gs, a, b, rel="RELATES_TO", **props) -> None:
    gs.query(
        "MATCH (x {lumogis_id: $a}), (y {lumogis_id: $b}) "
        f"MERGE (x)-[r:{rel}]->(y) SET r.user_id = x.user_id SET r += $props",
        {"a": a, "b": b, "props": props},
    )


def _statement(env, uid, a, b, *, rel="USES", bank="personal", archived=True, stamped=True):
    """One ``entity_edges`` row: one memory stating the relation."""
    env["ms"].execute(
        "INSERT INTO entity_edges (id, user_id, bank, src_entity_id, dst_entity_id, "
        "relation_type, evidence_id, valid_until, graph_projected_at) VALUES "
        "(%s, %s, %s, %s, %s, %s, %s, CASE WHEN %s THEN now() END, CASE WHEN %s THEN now() END)",
        (str(uuid.uuid4()), uid, bank, a, b, rel, str(uuid.uuid4()), archived, stamped),
    )


def _before(gs, monkeypatch, fragment, action) -> None:
    """Run ``action`` once, just before the first query that contains ``fragment``."""
    real = gs.query
    done: list[bool] = []

    def query(cypher, params=None):
        if fragment in cypher and not done:
            done.append(True)
            action()
        return real(cypher, params)

    monkeypatch.setattr(gs, "query", query)


# ── counted links ────────────────────────────────────────────────────────────


def test_count_follows_deleted_documents_until_the_link_goes(env):
    uid, gs = env["alice"], env["gs"]
    a, b, c = (_entry(env, uid, n) for n in "abc")
    _documents(env, uid, (a, b), "d1", "d2", "d3")
    _documents(env, uid, (a, c), "other-a")
    _documents(env, uid, (b, c), "other-b")
    _project(env, uid, a)
    _project(env, uid, b)
    assert _count(gs, a, b) == 3

    _delete_documents(env, "d1")
    result = reconcile.recount_cooccurrence(user_id=uid)
    assert _count(gs, a, b) == 2 and result["edges_changed"] == 1

    _delete_documents(env, "d2", "d3")
    result = reconcile.recount_cooccurrence(user_id=uid)
    assert _count(gs, a, b) == "gone" and result["edges_removed"] == 1
    assert _count(gs, a, c) == 1 and _count(gs, b, c) == 1
    assert len(gs.query("MATCH (n:Person) RETURN id(n) AS i")) == 3


def test_a_count_that_is_too_low_is_raised(env):
    uid, gs = env["alice"], env["gs"]
    a, b = _entry(env, uid, "a"), _entry(env, uid, "b")
    _documents(env, uid, (a, b), "d1", "d2")
    _edge(gs, a, b, co_occurrence_count=1)

    reconcile.recount_cooccurrence()  # every member

    assert _count(gs, a, b) == 2


def test_household_copy_is_lowered_then_removed_and_never_raised(env):
    uid, gs = env["alice"], env["gs"]
    a, b = _entry(env, uid, "a"), _entry(env, uid, "b")
    _documents(env, uid, (a, b), "d1", "d2", "d3")
    _project(env, uid, a)
    pa, pb = _share(env, uid, a), _share(env, uid, b)
    assert _count(gs, pa, pb) == 3

    _delete_documents(env, "d1")
    reconcile.recount_cooccurrence(user_id=uid)
    assert _count(gs, pa, pb) == 2

    _documents(env, uid, (a, b), "private1", "private2")
    reconcile.recount_cooccurrence(user_id=uid)
    assert _count(gs, a, b) == 4 and _count(gs, pa, pb) == 2

    _delete_documents(env, "d2", "d3", "private1", "private2")
    reconcile.recount_cooccurrence(user_id=uid)
    assert _count(gs, a, b) == "gone" and _count(gs, pa, pb) == "gone"


def test_a_stated_copy_and_another_members_links_stay(env):
    alice, bob, gs = env["alice"], env["bob"], env["gs"]
    a, b = _entry(env, alice, "a"), _entry(env, alice, "b")
    pa, pb = _share(env, alice, a), _share(env, alice, b)
    _edge(gs, pa, pb, co_occurrence_count=0)  # the copy of a stated relation
    _statement(env, alice, a, b, rel="RELATES_TO", archived=False)
    x, y = _entry(env, bob, "a"), _entry(env, bob, "b")  # same names
    _documents(env, bob, (x, y), "bobs")
    _project(env, bob, x)

    reconcile.recount_cooccurrence()

    assert _count(gs, pa, pb) == 0
    assert _count(gs, x, y) == 1


@pytest.mark.parametrize(
    "shared,stated,left",
    [(False, False, "gone"), (False, True, 0), (True, False, 0), (True, True, 0)],
    ids=["nothing", "stated", "shared", "both"],
)
def test_a_household_copy_without_a_count(env, shared, stated, left):
    uid, gs = env["alice"], env["gs"]
    a, b = _entry(env, uid, "a"), _entry(env, uid, "b")
    pa, pb = _share(env, uid, a), _share(env, uid, b)
    _edge(gs, pa, pb, co_occurrence_count=0)
    if shared:
        _documents(env, uid, (a, b), "d1")
    _statement(env, uid, a, b, rel="RELATES_TO", archived=not stated)

    result = reconcile.recount_cooccurrence(user_id=uid)

    assert _count(gs, pa, pb) == left
    assert result["edges_changed"] == 0 and result["edges_removed"] == (left == "gone")


def test_a_stated_relation_keeps_its_link_but_loses_the_count(env):
    uid, gs = env["alice"], env["gs"]
    a, b, c, d = (_entry(env, uid, n) for n in "abcd")
    _edge(gs, a, b, co_occurrence_count=2)
    _statement(env, uid, b, a, rel="RELATES_TO", archived=False)  # either direction
    _edge(gs, c, d)  # stated, never counted
    pa, pb = _share(env, uid, a), _share(env, uid, b)  # copies the count of a-b
    assert _count(gs, pa, pb) == 2

    result = reconcile.recount_cooccurrence(user_id=uid)

    assert _count(gs, a, b) is None and _count(gs, pa, pb) == 0
    assert _count(gs, c, d) is None
    assert result["edges_changed"] == 2 and result["edges_removed"] == 0


def test_a_statement_in_another_bank_does_not_keep_a_link(env):
    uid, gs = env["alice"], env["gs"]
    a, b = _entry(env, uid, "a"), _entry(env, uid, "b")
    _edge(gs, a, b, co_occurrence_count=2)
    _statement(env, uid, a, b, rel="RELATES_TO", bank="coding", archived=False)

    reconcile.recount_cooccurrence(user_id=uid)

    assert _count(gs, a, b) == "gone"


def test_entries_postgres_does_not_know_are_left_alone(env):
    uid, gs = env["alice"], env["gs"]
    a, b = _entry(env, uid, "a"), _entry(env, uid, "b")
    for eid in (a, b):
        env["ms"].execute("DELETE FROM entities WHERE entity_id = %s", (eid,))
    _edge(gs, a, b, co_occurrence_count=2)
    # Household copies a deleted member left behind: their originals are gone.
    pa, pb = str(uuid.uuid4()), str(uuid.uuid4())
    for proj in (pa, pb):
        gs.create_node(
            labels=["Entity"],
            properties={
                "lumogis_id": proj,
                "user_id": uid,
                "scope": "shared",
                "published_from": str(uuid.uuid4()),
            },
        )
    _edge(gs, pa, pb, co_occurrence_count=2)

    result = reconcile.recount_cooccurrence(user_id=uid)

    assert _count(gs, a, b) == 2 and _count(gs, pa, pb) == 2
    assert result["skipped"] == 2


def test_relations_still_under_default_count(env):
    uid, gs = env["alice"], env["gs"]
    a, b = _entry(env, uid, "a"), _entry(env, uid, "b")
    _documents(env, "default", (a, b), "d1", "d2")
    _edge(gs, a, b, co_occurrence_count=2)

    result = reconcile.recount_cooccurrence(user_id=uid)

    assert _count(gs, a, b) == 2 and result["edges_removed"] == 0


def test_a_deleted_chat_keeps_its_share_of_the_count(env):
    uid, gs = env["alice"], env["gs"]
    a, b = _entry(env, uid, "a"), _entry(env, uid, "b")
    chat = str(uuid.uuid4())  # no sessions row: the chat is deleted
    for eid in (a, b):
        _rel(env["ms"], uid, eid, chat, etype="SESSION")
    _edge(gs, a, b, co_occurrence_count=1)

    reconcile.recount_cooccurrence(user_id=uid)

    assert _count(gs, a, b) == 1


@pytest.mark.parametrize("side", ["lumogis_id", "published_from"], ids=["own", "copy"])
@pytest.mark.parametrize("deleted", [3, 2], ids=["delete", "lower"])
def test_a_document_arriving_during_the_pass_is_not_lost(env, monkeypatch, side, deleted):
    uid, gs = env["alice"], env["gs"]
    a, b, c = (_entry(env, uid, n) for n in "abc")
    _documents(env, uid, (a, c), "s1", "s2", "s3", "s4")  # a stronger partner
    _documents(env, uid, (a, b), "d1", "d2", "d3")
    _project(env, uid, a)
    pa, pb = _share(env, uid, a), _share(env, uid, b)
    # The writer's own top-partner list would no longer reach b.
    monkeypatch.setattr(config, "get_graph_max_cooccurrence_pairs", lambda: 1)
    _delete_documents(env, *["d1", "d2", "d3"][:deleted])
    write = "DELETE r" if deleted == 3 else "SET r.co_occurrence_count = row.v"
    real = gs.query
    arrived: list[bool] = []

    def query(cypher, params=None):
        # Just before the pass's write for this side, new documents name the two:
        # more of them than the copy had before the pass.
        if write in cypher and f"a.{side} = row.x" in cypher and not arrived:
            arrived.append(True)
            _documents(env, uid, (a, b), "new1", "new2", "new3", "new4")
        return real(cypher, params)

    monkeypatch.setattr(gs, "query", query)

    reconcile.recount_cooccurrence(user_id=uid)

    assert arrived
    assert _count(gs, pa, pb) == 3 and len(_links(gs, pa, pb)) == 1  # never more
    if side == "lumogis_id":
        assert _count(gs, a, b) == 3 - deleted + 4
    else:  # the own link was done before the document came; its writer raises it
        assert _count(gs, a, b) == ((3 - deleted) or "gone")
    assert _count(gs, a, c) == 4


def test_a_reused_edge_id_is_not_mistaken_for_the_old_link(env, monkeypatch):
    """FalkorDB gives a new edge the id of a deleted one."""
    uid, gs = env["alice"], env["gs"]
    a, b, c = (_entry(env, uid, n) for n in "abc")
    _edge(gs, a, b, co_occurrence_count=2)  # nothing shared: to be removed
    ids: list[int] = []

    def replace_link():
        rid = "MATCH ({lumogis_id: $a})-[r:RELATES_TO]->() RETURN id(r) AS i"
        ids.append(gs.query(rid, {"a": a})[0]["i"])
        gs.query("MATCH ({lumogis_id: $a})-[r:RELATES_TO]->() DELETE r", {"a": a})
        _edge(gs, a, c, co_occurrence_count=7)
        ids.append(gs.query(rid, {"a": a})[0]["i"])

    _before(gs, monkeypatch, "DELETE r RETURN count(one)", replace_link)

    result = reconcile.recount_cooccurrence(user_id=uid)

    assert ids[0] == ids[1]
    assert _count(gs, a, c) == 7 and result["edges_removed"] == 0


def test_a_link_that_ended_keeps_its_end_date(env, monkeypatch):
    monkeypatch.setenv("LUMOGIS_FF_TEMPORAL_KG", "true")
    uid, gs = env["alice"], env["gs"]
    a, b = _entry(env, uid, "a"), _entry(env, uid, "b")
    _documents(env, uid, (a, b), "d1")
    ended = "2026-01-01T00:00:00Z"
    _edge(gs, a, b, co_occurrence_count=3, invalid_at=ended)

    reconcile.recount_cooccurrence(user_id=uid)

    assert _links(gs, a, b) == [{"c": 1, "invalid_at": ended}]


def test_a_link_of_an_entry_with_itself_is_left_alone(env):
    uid, gs = env["alice"], env["gs"]
    a = _entry(env, uid, "a")
    _documents(env, uid, (a,), "d1", "d2")
    first, second = _share(env, uid, a), str(uuid.uuid4())  # two copies of one entry
    gs.create_node(
        labels=["Entity"],
        properties={
            "lumogis_id": second,
            "user_id": uid,
            "scope": "shared",
            "published_from": a,
        },
    )
    _edge(gs, a, a, co_occurrence_count=5)
    _edge(gs, first, second, co_occurrence_count=5)

    reconcile.recount_cooccurrence(user_id=uid)

    assert _count(gs, a, a) == 5 and _count(gs, first, second) == 5


# ── stated relations ─────────────────────────────────────────────────────────


def test_a_relation_goes_only_when_every_statement_is_archived(env):
    uid, gs = env["alice"], env["gs"]
    a, b, c = (_entry(env, uid, n) for n in "abc")
    _edge(gs, a, b, "USES")
    _statement(env, uid, a, b)
    _statement(env, uid, a, b, stamped=False)
    _edge(gs, a, c, "USES")
    _statement(env, uid, a, c)
    _statement(env, uid, a, c, archived=False)
    _edge(gs, b, c, "USES", evidence_id="code")  # the code graph's edge
    _statement(env, uid, b, c)

    result = reconcile.remove_archived_relations()

    assert _links(gs, a, b, "USES") == []
    assert _links(gs, a, c, "USES") and _links(gs, b, c, "USES")
    assert result["removed"] == 1 and result["failed"] == 0


def test_a_relation_stated_again_during_the_pass_comes_back(env, monkeypatch):
    uid, gs = env["alice"], env["gs"]
    a, b = _entry(env, uid, "a"), _entry(env, uid, "b")
    _edge(gs, a, b, "USES")
    _statement(env, uid, a, b)
    _before(gs, monkeypatch, "DELETE r", lambda: _statement(env, uid, a, b, archived=False))

    reconcile.remove_archived_relations()
    assert _links(gs, a, b, "USES") == []
    reconcile.reconcile_entity_edges()

    assert len(_links(gs, a, b, "USES")) == 1


def test_a_relation_leaves_the_graph_of_its_bank(env):
    uid, coding = env["alice"], env["coding"]
    a, b = (_entry(env, uid, n, gs=coding) for n in "ab")
    _edge(coding, a, b, "USES")
    _statement(env, uid, a, b, bank="coding")

    reconcile.remove_archived_relations()

    assert _links(coding, a, b, "USES") == []


def test_a_forgotten_statement_in_the_counted_slot(env):
    uid, gs = env["alice"], env["gs"]
    a, b = _entry(env, uid, "a"), _entry(env, uid, "b")
    _edge(gs, a, b, co_occurrence_count=1)
    _statement(env, uid, a, b, rel="RELATES_TO")

    reconcile.remove_archived_relations()
    assert _count(gs, a, b) == 1  # a counted link is the recount's

    _statement(env, uid, a, b, rel="RELATES_TO", archived=False)
    reconcile.recount_cooccurrence(user_id=uid)
    assert _count(gs, a, b) is None

    env["ms"].execute("UPDATE entity_edges SET valid_until = now() WHERE user_id = %s", (uid,))
    reconcile.remove_archived_relations()
    assert _count(gs, a, b) == "gone"


@pytest.mark.parametrize("counted", ["a-b", "b-a"])
def test_a_forgotten_statement_the_other_way_round(env, counted):
    """``RELATES_TO`` has one slot per pair and no direction."""
    uid, gs = env["alice"], env["gs"]
    a, b = sorted(_entry(env, uid, n) for n in "ab")
    src, dst = (a, b) if counted == "a-b" else (b, a)
    _edge(gs, src, dst)
    _statement(env, uid, dst, src, rel="RELATES_TO")

    result = reconcile.remove_archived_relations()

    assert _count(gs, a, b) == "gone" and result["removed"] == 1


@pytest.mark.parametrize("rel,left", [("RELATES_TO", 1), ("USES", 0)])
def test_an_archived_direction_and_an_active_one(env, rel, left):
    uid, gs = env["alice"], env["gs"]
    a, b = sorted(_entry(env, uid, n) for n in "ab")
    _edge(gs, a, b, rel)
    _statement(env, uid, a, b, rel=rel)
    _statement(env, uid, b, a, rel=rel, archived=False)

    reconcile.remove_archived_relations()

    assert len(_links(gs, a, b, rel)) == left


# ── more rows than one FalkorDB result ───────────────────────────────────────


@pytest.fixture
def capped(env):
    """FalkorDB returns at most 3 rows per query, as its image does at 10,000."""
    from falkordb import FalkorDB

    redis = FalkorDB(host=env["gs"]._host, port=env["gs"]._port).connection

    def cap(*value):
        return redis.execute_command("GRAPH.CONFIG", *value)

    before = cap("GET", "RESULTSET_SIZE")[1]
    cap("SET", "RESULTSET_SIZE", 3)
    try:
        yield env
    finally:
        cap("SET", "RESULTSET_SIZE", before)


def _nodes(gs) -> int:
    return gs.query("MATCH (n) RETURN count(n) AS n")[0]["n"]


def test_every_link_past_the_result_cap_is_corrected(capped):
    uid, gs = capped["alice"], capped["gs"]
    a, *others = (_entry(capped, uid, f"n{i}") for i in range(9))
    for other in others:
        _edge(gs, a, other, co_occurrence_count=2)
    assert len(gs.query("MATCH (n) RETURN n.lumogis_id AS lid")) == 3  # the cap bites

    result = reconcile.recount_cooccurrence(user_id=uid)

    assert result["edges_removed"] == 8
    assert gs.query("MATCH ()-[r]->() RETURN count(r) AS n")[0]["n"] == 0


def test_every_orphan_past_the_result_cap_is_removed(capped):
    uid, gs = capped["alice"], capped["gs"]
    for i in range(8):
        _entry(capped, uid, f"n{i}")
    capped["ms"].execute("DELETE FROM entities WHERE user_id = %s", (uid,))
    _entry(capped, uid, "stays")

    reconcile.garbage_collect_orphan_nodes(force=True)

    assert _nodes(gs) == 1


def test_every_gone_item_past_the_result_cap_is_removed(capped, monkeypatch):
    uid, gs = capped["alice"], capped["gs"]
    monkeypatch.setattr(evidence_cleanup, "_seen_gone", set())
    for i in range(8):
        note = {"lumogis_id": str(uuid.uuid4()), "user_id": uid}
        gs.create_node(labels=["Note"], properties=note)

    evidence_cleanup.sweep_gone_items()
    evidence_cleanup.sweep_gone_items()

    assert _nodes(gs) == 0


def test_the_move_to_the_first_account_reads_past_the_result_cap(capped):
    uid, gs = capped["alice"], capped["gs"]
    for i in range(8):
        _entry(capped, uid, f"n{i}")

    assert len(legacy_owner._nodes_of(gs, uid)) == 8
