# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Live proof that the graph follows its owner out of the time without sign-in (LUM-31).

Real FalkorDB (a graph of its own per test) and real Postgres. The rows are already
with the new member, as ``db_default_user_remap.py`` leaves them; the nodes still say
``default``. Skips without FalkorDB or Postgres, and fails instead under
``LUMOGIS_REQUIRE_INTEGRATION_DB=1``.
"""

from __future__ import annotations

import importlib.util
import uuid

import pytest
from tests.conftest import MockEmbedder
from tests.conftest import MockVectorStore
from tests.integration._kg_live import _insert_entity
from tests.integration._kg_live import live_falkordb_store
from tests.integration._kg_live import live_pg  # noqa: F401

if importlib.util.find_spec("plugins.graph") is None:
    pytest.skip("plugins.graph not in tree", allow_module_level=True)

import plugins.graph.reconcile  # noqa: F401  (puts the graph service's package on the path)
from graph import legacy_owner
from graph import reconcile
from graph import writer

import config
from services import entity_merge


@pytest.fixture
def graph(monkeypatch):
    for store in live_falkordb_store("lum31_adopt_"):
        monkeypatch.setattr(config, "get_graph_store", lambda bank=None: store)
        monkeypatch.setattr(legacy_owner, "_banks", lambda ms: [None])
        yield store


@pytest.fixture
def member(live_pg):  # noqa: F811
    uid = f"lum31-{uuid.uuid4().hex[:8]}"
    yield uid
    live_pg.execute("DELETE FROM entities WHERE user_id IN (%s, %s)", (uid, f"{uid}-b"))


def _node(gs, lid, uid, label="Person", **props):
    return gs.create_node([label], {"lumogis_id": lid, "user_id": uid, **props})


def _owners(gs):
    rows = gs.query("MATCH (n) RETURN n.lumogis_id AS lid, n.user_id AS uid", {})
    return sorted((r["lid"], r["uid"]) for r in rows)


def _other_pass(monkeypatch, gs, before, then=lambda: None):
    """Run a second, complete pass right before the first query ``before`` picks."""
    real, answers = gs.query, []

    def query(cypher, params=None):
        if not answers and before(cypher, params):
            answers.append(None)  # first: the second pass comes through here too
            answers[0] = legacy_owner.adopt_default_nodes()
            then()
        return real(cypher, params)

    monkeypatch.setattr(gs, "query", query)
    return answers


def test_nodes_links_and_their_history_move_to_the_new_member(graph, live_pg, member):  # noqa: F811
    ada = _insert_entity(live_pg, name="Ada", owner=member)
    bob = _insert_entity(live_pg, name="Bob", owner=member)
    shared = _insert_entity(live_pg, name="Ada", owner=member, scope="shared")
    a, b = _node(graph, ada, "default", name="Ada"), _node(graph, bob, "default")
    doc = _node(graph, "/data/a.md", "default", label="Document")
    _node(graph, shared, "default", label="Entity", scope="shared")
    _node(graph, "other", "someone-else")
    graph.create_edge(a, doc, "MENTIONS", {"evidence_id": "/data/a.md", "user_id": "default"})
    graph.create_edge(
        a, b, "RELATES_TO", {"evidence_id": "x", "user_id": "default", "co_occurrence_count": 7}
    )

    # The hourly pass: it must move the nodes, not delete the shared one as an orphan.
    reconcile.run_shared_orphan_sweep()

    assert _owners(graph) == sorted(
        [(ada, member), (bob, member), (shared, member), ("/data/a.md", member)]
        + [("other", "someone-else")]
    )
    links = graph.query("MATCH ()-[r]->() RETURN r.user_id AS uid, r.co_occurrence_count AS n", {})
    assert sorted((r["uid"], r["n"] or 0) for r in links) == [(member, 0), (member, 7)]


def test_a_node_made_again_since_is_not_doubled_and_keeps_its_history(graph, live_pg, member):  # noqa: F811
    ada = _insert_entity(live_pg, name="Ada", owner=member)
    bob = _insert_entity(live_pg, name="Bob", owner=member)
    live_pg.execute(
        "UPDATE entities SET graph_projected_at = NOW() + interval '1 day' WHERE user_id = %s",
        (member,),
    )
    a, b = _node(graph, ada, "default", name="old"), _node(graph, bob, "default")
    graph.create_edge(
        a, b, "KNOWS", {"evidence_id": "x", "user_id": "default", "invalid_at": "2026-01-01"}
    )
    _node(graph, ada, member, name="new")

    assert legacy_owner.adopt_default_nodes() is True

    assert _owners(graph) == sorted([(ada, member), (bob, member)])
    names = graph.query("MATCH (n {lumogis_id: $id}) RETURN n.name AS name", {"id": ada})
    assert [r["name"] for r in names] == ["old"]
    ended = graph.query("MATCH ()-[r:KNOWS]->() RETURN r.invalid_at AS at, r.user_id AS uid", {})
    assert [(r["at"], r["uid"]) for r in ended] == [("2026-01-01", member)]
    left = live_pg.fetch_one(
        "SELECT count(*) AS n FROM entities WHERE user_id = %s AND graph_projected_at IS NOT NULL",
        (member,),
    )
    assert left["n"] == 0


def test_a_pass_that_overlaps_another_deletes_nothing_it_moved(
    graph,
    live_pg,  # noqa: F811
    member,
    monkeypatch,
):
    ada = _insert_entity(live_pg, name="Ada", owner=member)
    bob = _insert_entity(live_pg, name="Bob", owner=member)
    live_pg.execute(
        "UPDATE entities SET graph_projected_at = NOW() + interval '1 day' WHERE user_id = %s",
        (member,),
    )
    a, b = _node(graph, ada, "default"), _node(graph, bob, "default")
    graph.create_edge(
        a, b, "KNOWS", {"evidence_id": "x", "user_id": "default", "invalid_at": "2026-01-01"}
    )
    # Between the read of the old nodes and the read of the member's.
    other = _other_pass(
        monkeypatch, graph, lambda cypher, params: (params or {}).get("uid") == member
    )

    assert legacy_owner.adopt_default_nodes() is True

    assert other == [True]
    assert _owners(graph) == sorted([(ada, member), (bob, member)])
    ended = graph.query("MATCH ()-[r:KNOWS]->() RETURN r.invalid_at AS at, r.user_id AS uid", {})
    assert [(r["at"], r["uid"]) for r in ended] == [("2026-01-01", member)]
    stamped = live_pg.fetch_one(
        "SELECT count(*) AS n FROM entities WHERE user_id = %s AND graph_projected_at IS NOT NULL",
        (member,),
    )
    assert stamped["n"] == 2  # nothing was deleted, so nothing needs a rebuild


def test_an_overlapping_pass_does_not_delete_what_took_a_doubles_place(
    graph,
    live_pg,  # noqa: F811
    member,
    monkeypatch,
):
    ada = _insert_entity(live_pg, name="Ada", owner=member)
    bob = _insert_entity(live_pg, name="Bob", owner=member)
    a, b = _node(graph, ada, "default", name="old"), _node(graph, bob, "default")
    graph.create_edge(
        a, b, "KNOWS", {"evidence_id": "x", "user_id": "default", "invalid_at": "2026-01-01"}
    )
    double = _node(graph, ada, member, name="new")
    later = []
    # The other pass removes the double first; a new node then gets its internal id.
    other = _other_pass(
        monkeypatch,
        graph,
        lambda cypher, params: "DETACH DELETE" in cypher,
        then=lambda: later.append(_node(graph, ada, member, label="Concept", name="later")),
    )

    assert legacy_owner.adopt_default_nodes() is True

    assert other == [True]
    assert later == [double]  # the freed id was reused, or this test proves nothing
    assert _owners(graph) == sorted([(ada, member), (ada, member), (bob, member)])
    names = graph.query("MATCH (n {lumogis_id: $id}) RETURN n.name AS name", {"id": ada})
    assert sorted(r["name"] for r in names) == ["later", "old"]
    ended = graph.query("MATCH ()-[r:KNOWS]->() RETURN r.invalid_at AS at, r.user_id AS uid", {})
    assert [(r["at"], r["uid"]) for r in ended] == [("2026-01-01", member)]


@pytest.mark.parametrize("run", ["run_reconciliation", "run_shared_orphan_sweep"])
def test_rows_that_move_after_the_check_do_not_make_orphans(
    graph,
    live_pg,  # noqa: F811
    member,
    monkeypatch,
    run,
):
    """The first account is made between the check for moved rows and the orphan pass."""
    ada = _insert_entity(live_pg, name="Ada", owner="default")
    bob = _insert_entity(live_pg, name="Bob", owner="default")
    shared = _insert_entity(live_pg, name="Ada", owner="default", scope="shared")
    ids = [ada, bob, shared]
    real = reconcile.garbage_collect_orphan_nodes
    seen = []

    def move_rows_then_collect(**kwargs):
        live_pg.execute(
            "UPDATE entities SET user_id = %s WHERE entity_id::text = ANY(%s)", (member, ids)
        )
        seen.append(real(**kwargs))
        return seen[-1]

    # The daily run's replays would work on every stale row in the database: stub them.
    nothing = {"scanned": 0, "projected_ok": 0, "projected_failed": 0, "stamped": 0}
    for name in ("documents", "entities", "shared_entities", "sessions", "notes", "audio"):
        monkeypatch.setattr(reconcile, f"reconcile_{name}", lambda limit=None: dict(nothing))
    monkeypatch.setattr(reconcile, "reconcile_entity_edges", lambda limit=None: dict(nothing))
    # Nor may it leave its completion time in kg_settings.
    execute = live_pg.execute
    monkeypatch.setattr(
        live_pg,
        "execute",
        lambda sql, params=None: None if "kg_settings" in sql else execute(sql, params),
    )
    try:
        # Stamped, so the move is the only thing that can change these rows.
        live_pg.execute(
            "UPDATE entities SET graph_projected_at = NOW() + interval '1 day' "
            "WHERE entity_id::text = ANY(%s)",
            (ids,),
        )
        a, b = _node(graph, ada, "default"), _node(graph, bob, "default")
        graph.create_edge(
            a, b, "KNOWS", {"evidence_id": "x", "user_id": "default", "invalid_at": "2026-01-01"}
        )
        _node(graph, shared, "default", label="Entity", scope="shared")
        monkeypatch.setattr(reconcile, "garbage_collect_orphan_nodes", move_rows_then_collect)

        getattr(reconcile, run)()

        assert len(seen) == 1 and seen[0]["dry_run"] is False
        for lid in ids:
            assert (lid, "default") in _owners(graph)
        ended = graph.query("MATCH ()-[r:KNOWS]->() RETURN r.invalid_at AS at", {})
        assert [r["at"] for r in ended] == ["2026-01-01"]

        assert legacy_owner.adopt_default_nodes() is True
        for lid in ids:
            assert (lid, member) in _owners(graph)
    finally:
        live_pg.execute("DELETE FROM entities WHERE entity_id::text = ANY(%s)", (ids,))


def test_an_old_node_without_any_row_is_still_an_orphan(graph, live_pg, member):  # noqa: F811
    ada = _insert_entity(live_pg, name="Ada", owner=member)  # the read of rows is not empty
    _node(graph, ada, member)
    _node(graph, str(uuid.uuid4()), "default")

    reconcile.garbage_collect_orphan_nodes()

    assert _owners(graph) == [(ada, member)]


def test_a_merge_recorded_under_the_member_keeps_the_old_loser_and_its_chats(
    graph,
    live_pg,  # noqa: F811
    member,
    monkeypatch,
):
    """Core has moved the merge record, the graph nodes have not moved yet."""
    monkeypatch.setitem(config._instances, "vector_store", MockVectorStore())
    monkeypatch.setitem(config._instances, "embedder", MockEmbedder())
    monkeypatch.setattr("services.entity_merge.hooks.fire_background", lambda *a, **k: None)
    winner = _insert_entity(live_pg, name="Ada", owner=member)
    loser = _insert_entity(live_pg, name="Ada L", owner=member)
    try:
        entity_merge.merge_entities(winner, loser, member, origin="member")
        _node(graph, winner, "default")
        old = _node(graph, loser, "default")
        chat = _node(graph, str(uuid.uuid4()), "default", label="Session")
        graph.create_edge(old, chat, "DISCUSSED_IN", {"evidence_id": "x", "user_id": "default"})
        chats = "MATCH (e)-[:DISCUSSED_IN]->(:Session) RETURN e.lumogis_id AS lid"

        reconcile.garbage_collect_orphan_nodes()

        assert (loser, "default") in _owners(graph)
        assert [r["lid"] for r in graph.query(chats, {})] == [loser]

        # The next pass moves the node and finishes the merge.
        assert legacy_owner.adopt_default_nodes() is True
        reconcile.garbage_collect_orphan_nodes()

        assert (loser, member) not in _owners(graph)
        assert [r["lid"] for r in graph.query(chats, {})] == [winner]
    finally:
        live_pg.execute("DELETE FROM entity_merges WHERE user_id = %s", (member,))


def _late_write(pg, gs, lid, entity_type="PERSON"):
    """What a pass that read the row before Core moved it writes afterwards."""
    writer.project_entity(
        gs,
        entity_id=lid,
        entity_type=entity_type,
        name="late",
        evidence_id=lid,
        evidence_type="ENTITY",
        user_id="default",
        ms=pg,
        update_cooccurrence=False,
    )


def test_a_late_write_does_not_replace_what_was_moved(graph, live_pg, member):  # noqa: F811
    ada = _insert_entity(live_pg, name="Ada", owner=member)
    bob = _insert_entity(live_pg, name="Bob", owner=member)
    live_pg.execute(
        "UPDATE entities SET graph_projected_at = NOW() + interval '1 day' WHERE user_id = %s",
        (member,),
    )
    a, b = _node(graph, ada, "default", name="old"), _node(graph, bob, "default")
    graph.create_edge(
        a, b, "KNOWS", {"evidence_id": "x", "user_id": "default", "invalid_at": "2026-01-01"}
    )
    assert legacy_owner.adopt_default_nodes() is True

    _late_write(live_pg, graph, ada)
    reconcile.garbage_collect_orphan_nodes()
    assert legacy_owner.adopt_default_nodes() is True

    assert _owners(graph) == sorted([(ada, member), (bob, member)])
    ended = graph.query("MATCH ()-[r:KNOWS]->() RETURN r.invalid_at AS at, r.user_id AS uid", {})
    assert [(r["at"], r["uid"]) for r in ended] == [("2026-01-01", member)]
    # What the late node held is put back from Postgres by the daily pass.
    row = live_pg.fetch_one(
        "SELECT graph_projected_at AS at FROM entities WHERE entity_id = %s", (ada,)
    )
    assert row["at"] is None


def test_a_late_write_under_an_old_kind_does_not_stay_beside_the_moved_node(
    graph,
    live_pg,  # noqa: F811
    member,
):
    ada = _insert_entity(live_pg, name="Ada", owner=member)
    bob = _insert_entity(live_pg, name="Bob", owner=member)
    _node(graph, ada, "default")
    assert legacy_owner.adopt_default_nodes() is True

    _late_write(live_pg, graph, ada, entity_type="CONCEPT")
    _late_write(live_pg, graph, bob)  # no node of the member's yet: it moves as before
    assert legacy_owner.adopt_default_nodes() is True

    assert _owners(graph) == sorted([(ada, member), (bob, member)])
    kinds = graph.query("MATCH (n {lumogis_id: $id}) RETURN labels(n) AS labels", {"id": ada})
    assert [r["labels"] for r in kinds] == [["Person"]]


def test_a_link_stamped_on_late_nodes_is_replayed_after_they_go(graph, live_pg, member):  # noqa: F811
    """Core's move of ``entity_edges`` failed, so the link's row is still under ``default``."""
    ada = _insert_entity(live_pg, name="Ada", owner=member)
    bob = _insert_entity(live_pg, name="Bob", owner=member)
    _node(graph, ada, "default")
    _node(graph, bob, "default")
    assert legacy_owner.adopt_default_nodes() is True
    edge = str(uuid.uuid4())
    live_pg.execute(
        "INSERT INTO entity_edges (id, user_id, bank, src_entity_id, dst_entity_id, "
        "relation_type, graph_projected_at) "
        "VALUES (%s, 'default', 'personal', %s, %s, 'KNOWS', NOW())",
        (edge, ada, bob),
    )
    try:
        _late_write(live_pg, graph, ada)
        _late_write(live_pg, graph, bob)

        assert legacy_owner.adopt_default_nodes() is True

        row = live_pg.fetch_one(
            "SELECT graph_projected_at AS at FROM entity_edges WHERE id = %s", (edge,)
        )
        assert row["at"] is None
    finally:
        live_pg.execute("DELETE FROM entity_edges WHERE id = %s", (edge,))


def test_a_node_made_again_under_a_new_kind_is_not_doubled(graph, live_pg, member):  # noqa: F811
    ada = _insert_entity(live_pg, name="Ada", owner=member)
    _node(graph, ada, "default", name="old")
    _node(graph, ada, member, label="Concept", name="new")

    assert legacy_owner.adopt_default_nodes() is True

    assert _owners(graph) == [(ada, member)]
    names = graph.query("MATCH (n) RETURN n.name AS name", {})
    assert [r["name"] for r in names] == ["old"]


def test_an_overlapping_pass_does_not_delete_what_took_a_late_writes_place(
    graph,
    live_pg,  # noqa: F811
    member,
    monkeypatch,
):
    ada = _insert_entity(live_pg, name="Ada", owner=member)
    _node(graph, ada, "default")
    assert legacy_owner.adopt_default_nodes() is True
    late = _node(graph, ada, "default", name="late")
    later = []
    # The other pass removes the late node first; a new node then gets its internal id.
    other = _other_pass(
        monkeypatch,
        graph,
        lambda cypher, params: "DETACH DELETE" in cypher,
        then=lambda: later.append(_node(graph, ada, member, label="Concept", name="later")),
    )

    assert legacy_owner.adopt_default_nodes() is True

    assert other == [True]
    assert later == [late]  # the freed id was reused, or this test proves nothing
    assert _owners(graph) == [(ada, member), (ada, member)]


def test_a_merge_recorded_under_default_keeps_the_moved_loser_and_its_chats(
    graph,
    live_pg,  # noqa: F811
    member,
    monkeypatch,
):
    """The graph has moved, Core's move of the merge record failed and waits for a restart."""
    monkeypatch.setitem(config._instances, "vector_store", MockVectorStore())
    monkeypatch.setitem(config._instances, "embedder", MockEmbedder())
    monkeypatch.setattr("services.entity_merge.hooks.fire_background", lambda *a, **k: None)
    winner = _insert_entity(live_pg, name="Ada", owner="default")
    loser = _insert_entity(live_pg, name="Ada L", owner="default")
    try:
        entity_merge.merge_entities(winner, loser, "default", origin="member")
        live_pg.execute("UPDATE entities SET user_id = %s WHERE entity_id = %s", (member, winner))
        _node(graph, winner, member)
        old = _node(graph, loser, member)
        chat = _node(graph, str(uuid.uuid4()), member, label="Session")
        graph.create_edge(old, chat, "DISCUSSED_IN", {"evidence_id": "x", "user_id": member})
        chats = "MATCH (e)-[:DISCUSSED_IN]->(:Session) RETURN e.lumogis_id AS lid"

        reconcile.garbage_collect_orphan_nodes()

        assert (loser, member) in _owners(graph)
        assert [r["lid"] for r in graph.query(chats, {})] == [loser]

        live_pg.execute(
            "UPDATE entity_merges SET user_id = %s WHERE loser_id = %s", (member, loser)
        )
        reconcile.garbage_collect_orphan_nodes()

        assert (loser, member) not in _owners(graph)
        assert [r["lid"] for r in graph.query(chats, {})] == [winner]
    finally:
        live_pg.execute("DELETE FROM entity_merges WHERE loser_id = %s", (loser,))
        live_pg.execute("DELETE FROM entities WHERE entity_id IN (%s, %s)", (winner, loser))


@pytest.mark.parametrize("second_owner", ["default", "other member"])
def test_nothing_moves_without_one_clear_new_owner(graph, live_pg, member, second_owner):  # noqa: F811
    ids = []
    if second_owner == "default":  # nobody has made the first account yet
        ids.append(_insert_entity(live_pg, name="Ada", owner="default"))
    else:
        ids.append(_insert_entity(live_pg, name="Ada", owner=member))
        ids.append(_insert_entity(live_pg, name="Bob", owner=f"{member}-b"))
    try:
        for lid in ids:
            _node(graph, lid, "default")
        legacy_owner.adopt_default_nodes()
        assert _owners(graph) == sorted((lid, "default") for lid in ids)
    finally:
        for lid in ids:
            live_pg.execute("DELETE FROM entities WHERE entity_id = %s", (lid,))


def test_nothing_moves_while_rows_are_still_moving(graph, live_pg, member):  # noqa: F811
    """Core moves table by table: a node ahead of its row would be deleted as an orphan."""
    moved = _insert_entity(live_pg, name="Ada", owner=member)
    waiting = _insert_entity(live_pg, name="Bob", owner="default")
    try:
        _node(graph, moved, "default")
        _node(graph, waiting, "default")
        assert legacy_owner.adopt_default_nodes() is False
        assert _owners(graph) == sorted([(moved, "default"), (waiting, "default")])
    finally:
        live_pg.execute("DELETE FROM entities WHERE entity_id = %s", (waiting,))


def test_a_file_the_account_already_had_does_not_hold_the_move(graph, live_pg, member):  # noqa: F811
    """Its old row stays under ``default`` for good; everything else must still move."""
    path = f"/data/{member}.md"
    ada = _insert_entity(live_pg, name="Ada", owner=member)
    try:
        for owner in ("default", member):
            live_pg.execute(
                "INSERT INTO file_index (file_path, file_hash, file_type, user_id) "
                "VALUES (%s, 'h', 'md', %s)",
                (path, owner),
            )
        _node(graph, ada, "default")
        _node(graph, path, "default", label="Document")
        assert legacy_owner.adopt_default_nodes() is True
        assert _owners(graph) == sorted([(ada, member), (path, member)])
    finally:
        live_pg.execute("DELETE FROM file_index WHERE file_path = %s", (path,))


def test_a_bank_without_a_graph_does_not_hold_the_clean_up(monkeypatch):
    def unknown(bank=None):
        raise ValueError("bank not known")

    monkeypatch.setattr(legacy_owner, "_banks", lambda ms: ["old-bank"])
    monkeypatch.setattr(config, "get_metadata_store", lambda: None)
    monkeypatch.setattr(config, "get_graph_store", unknown)
    assert legacy_owner.adopt_default_nodes() is True


def test_a_failed_move_keeps_the_orphan_pass_away(monkeypatch):
    called = []
    monkeypatch.setattr(legacy_owner, "adopt_default_nodes", lambda: False)
    monkeypatch.setattr(reconcile, "garbage_collect_orphan_nodes", lambda **kw: called.append(kw))
    reconcile.run_shared_orphan_sweep()
    assert called == []
