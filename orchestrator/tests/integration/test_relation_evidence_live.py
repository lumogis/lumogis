# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Live Postgres and FalkorDB: a relation keeps every memory that states it (LUM-1131).

Drives ``services.mcp_write`` with the real stores. Only the model's extraction, the
embedder and the vector store are fakes: a memory's text lists its relations as
``Ada PART_OF Acme; ...``. A fake store cannot show the bug, which lives in the unique
key of ``entity_edges``.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime
from datetime import timezone
from pathlib import Path

import pytest
from models.entities import ExtractedEntity
from models.mcp_write import ExtractedRelation
from tests.conftest import MockEmbedder
from tests.conftest import MockVectorStore
from tests.integration._kg_live import _ent
from tests.integration._kg_live import _rel
from tests.integration._kg_live import live_falkordb_store
from tests.integration._kg_live import live_pg  # noqa: F401 - fixture
from tests.integration._kg_live import world  # noqa: F401 - fixture
from tests.integration.test_entity_merge_undo_live import _merge
from tests.integration.test_entity_merge_undo_live import _undo
from tests.integration.test_entity_split_live import _split

import config
from services import entity_edges
from services import mcp_write

BANK = "personal"
STATES = "Ada PART_OF Acme"
SILENT = "Ada DEPENDS_ON Acme"


def _parse(text):
    return [tuple(part.split()) for part in text.split(";") if part.strip()]


@pytest.fixture
def env(world, monkeypatch):  # noqa: F811
    ms = world["ms"]
    monkeypatch.setitem(config._instances, "metadata_store", ms)
    monkeypatch.setitem(config._instances, "vector_store", MockVectorStore())
    monkeypatch.setitem(config._instances, "embedder", MockEmbedder())
    monkeypatch.setattr(config, "get_graph_store", lambda bank=None: None)
    import hooks

    monkeypatch.setattr(hooks, "fire_background", lambda ev, **kw: None)
    monkeypatch.setattr(hooks, "fire", lambda ev, *a, **kw: None)
    monkeypatch.setattr(
        mcp_write,
        "extract_entities",
        lambda text, user_id=None: [
            ExtractedEntity(name=n, entity_type="PERSON", context_tags=["work"])
            for n in sorted({n for s, _, d in _parse(text) for n in (s, d)})
        ],
    )
    monkeypatch.setattr(
        mcp_write,
        "extract_relations",
        lambda text, entities, user_id=None: [
            ExtractedRelation(src_name=s, dst_name=d, relation_type=r) for s, r, d in _parse(text)
        ],
    )
    yield world
    members = (world["alice"], world["bob"], world["nosharing"])
    for table in ("entity_merges", "entity_relations", "entity_edges", "memories"):
        ms.execute(f"DELETE FROM {table} WHERE user_id IN (%s, %s, %s)", members)  # noqa: S608


def _add(uid, text, bank=BANK):
    return mcp_write.add_memory(user_id=uid, bank=bank, content=text)["memory_id"]


def _correct(uid, memory_id, text):
    return mcp_write.update_observation(user_id=uid, memory_id=memory_id, content=text)


def _forget(uid, memory_id):
    mcp_write.forget(user_id=uid, memory_id=memory_id)


def _state_by_hand(uid, bank=BANK):
    return mcp_write.add_relation(
        user_id=uid, bank=bank, src="Ada", dst="Acme", relation_type="PART_OF"
    )["relation_id"]


def _eid(ms, uid, name):
    return str(
        ms.fetch_one(
            "SELECT entity_id FROM entities WHERE user_id = %s AND name = %s", (uid, name)
        )["entity_id"]
    )


def _active(ms, uid, rel="PART_OF"):
    """Evidence ids of the active rows for the relation."""
    return sorted(
        r["evidence_id"]
        for r in ms.fetch_all(
            "SELECT evidence_id FROM entity_edges "
            "WHERE user_id = %s AND relation_type = %s AND valid_until IS NULL",
            (uid, rel),
        )
    )


def _recalled(ms, uid):
    return sorted(
        entity_edges.memories_for_entities(
            [_eid(ms, uid, "Ada")],
            user_id=uid,
            bank=BANK,
            as_of=datetime.now(timezone.utc),
            ms=ms,
        )
    )


# ── the three behaviours of the ticket ───────────────────────────────────────


def test_a_correction_keeps_a_relation_the_new_text_states(env):
    ms, uid = env["ms"], env["alice"]
    old = _add(uid, STATES)
    out = _correct(uid, old, STATES)
    assert _active(ms, uid) == [out["new_memory_id"]]
    assert _recalled(ms, uid) == [out["new_memory_id"]]
    row = ms.fetch_one(
        "SELECT valid_until FROM entity_edges WHERE id = ANY(%s)", (out["relation_ids"],)
    )
    assert row["valid_until"] is None  # the reply names an active row


def test_a_correction_drops_a_relation_the_new_text_does_not_state(env):
    ms, uid = env["ms"], env["alice"]
    out = _correct(uid, _add(uid, STATES), SILENT)
    assert _active(ms, uid) == []
    assert _active(ms, uid, "DEPENDS_ON") == [out["new_memory_id"]]


@pytest.mark.parametrize("forgotten", [0, 1])
def test_forgetting_one_of_two_memories_keeps_the_relation(env, forgotten):
    ms, uid = env["ms"], env["alice"]
    both = [_add(uid, STATES), _add(uid, STATES)]
    assert _recalled(ms, uid) == sorted(both)
    _forget(uid, both[forgotten])
    assert _active(ms, uid) == _recalled(ms, uid) == [both[1 - forgotten]]


def test_a_retired_relation_can_be_stated_again(env):
    ms, uid = env["ms"], env["alice"]
    _forget(uid, _add(uid, STATES))
    assert _active(ms, uid) == []
    again = _add(uid, STATES)
    assert _active(ms, uid) == [again]
    _forget(uid, again)
    edge = _state_by_hand(uid)
    row = ms.fetch_one("SELECT valid_until FROM entity_edges WHERE id = %s", (edge,))
    assert row["valid_until"] is None and len(_active(ms, uid)) == 1


# ── add_relation, members ────────────────────────────────────────────────────


def test_a_relation_stated_twice_by_hand_is_stored_once(env):
    ms, uid = env["ms"], env["alice"]
    assert _state_by_hand(uid) == _state_by_hand(uid)
    assert len(_active(ms, uid)) == 1


def test_a_relation_stated_by_hand_outlives_the_memory(env):
    ms, uid = env["ms"], env["alice"]
    memory = _add(uid, STATES)
    _state_by_hand(uid)
    assert len(_active(ms, uid)) == 2
    _forget(uid, memory)
    (left,) = _active(ms, uid)
    assert left.startswith("mcp:add_relation:")


def test_another_members_relation_is_untouched(env):
    ms, alice, bob = env["ms"], env["alice"], env["bob"]
    mine, theirs = _add(alice, STATES), _add(bob, STATES)
    _forget(alice, mine)
    assert _active(ms, alice) == [] and _active(ms, bob) == [theirs]


# ── merge, undo, split ───────────────────────────────────────────────────────


def _rows(ms, uid):
    return {
        r["evidence_id"]: (r["src_entity_id"], r["dst_entity_id"])
        for r in ms.fetch_all("SELECT * FROM entity_edges WHERE user_id = %s", (uid,))
    }


def test_merge_keeps_both_memories_and_undo_puts_them_back(env):
    ms, uid = env["ms"], env["alice"]
    m1, m2 = _add(uid, "Ada PART_OF Acme"), _add(uid, "Adele PART_OF Acme")
    m3, m4 = _add(uid, "Zoe DEPENDS_ON Ada"), _add(uid, "Zoe DEPENDS_ON Adele")
    ada, adele = _eid(ms, uid, "Ada"), _eid(ms, uid, "Adele")
    acme, zoe = _eid(ms, uid, "Acme"), _eid(ms, uid, "Zoe")
    before = _rows(ms, uid)

    out = _merge(ms, ada, adele, uid)
    assert _rows(ms, uid) == {
        m1: (ada, acme),
        m2: (ada, acme),
        m3: (zoe, ada),
        m4: (zoe, ada),
    }
    _forget(uid, m1)
    assert _active(ms, uid) == [m2]

    _undo(ms, out.merge_id, uid)
    assert _rows(ms, uid) == before


def test_merge_drops_the_double_when_one_memory_names_both_entries(env):
    ms, uid = env["ms"], env["alice"]
    memory = _add(uid, "Ada PART_OF Acme; Adele PART_OF Acme")
    before = _rows(ms, uid)
    out = _merge(ms, _eid(ms, uid, "Ada"), _eid(ms, uid, "Adele"), uid)
    assert _active(ms, uid) == [memory]
    _undo(ms, out.merge_id, uid)
    assert _active(ms, uid) == [memory, memory] and _rows(ms, uid) == before


def test_undo_does_not_bring_back_what_a_forgotten_memory_stated(env):
    ms, uid = env["ms"], env["alice"]
    # The first relation is dropped as a double by the merge, the second becomes a self-loop.
    memory = _add(uid, "Ada PART_OF Acme; Adele PART_OF Acme; Ada DEPENDS_ON Adele")
    out = _merge(ms, _eid(ms, uid, "Ada"), _eid(ms, uid, "Adele"), uid)
    _forget(uid, memory)
    _undo(ms, out.merge_id, uid)
    rows = ms.fetch_all("SELECT valid_until FROM entity_edges WHERE user_id = %s", (uid,))
    assert len(rows) == 3 and all(r["valid_until"] is not None for r in rows)


def test_split_moves_only_the_row_of_the_moved_memory(env):
    ms, uid = env["ms"], env["alice"]
    stays, moves = _add(uid, STATES), _add(uid, STATES)
    ada, acme = _eid(ms, uid, "Ada"), _eid(ms, uid, "Acme")
    link = ms.fetch_one(
        "SELECT id FROM entity_relations WHERE source_id = %s AND evidence_id = %s", (ada, moves)
    )
    link_id = int(link["id"]) if link else _rel(ms, uid, ada, moves, etype="MEMORY")
    new = str(_split(ms, uid, ada, name="Ada K", rels=[link_id]).new_row["entity_id"])
    assert _rows(ms, uid) == {stays: (ada, acme), moves: (new, acme)}


# ── migration 113 ────────────────────────────────────────────────────────────

_MIGRATIONS = Path(__file__).resolve().parents[3] / "postgres" / "migrations"


def test_migration_113_replaces_the_key_and_can_run_twice(live_pg):  # noqa: F811
    psycopg2 = pytest.importorskip("psycopg2")
    schema = f"test_mig113_{uuid.uuid4().hex[:12]}"
    conn = psycopg2.connect(
        host=os.environ.get("POSTGRES_HOST", "postgres"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        user=os.environ.get("POSTGRES_USER", "lumogis"),
        password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
        dbname=os.environ.get("POSTGRES_DB", "lumogis"),
    )
    conn.autocommit = True
    insert = (
        "INSERT INTO entity_edges (id, src_entity_id, dst_entity_id, relation_type, evidence_id) "
        "VALUES (%s, 's', 'd', 'PART_OF', %s)"
    )
    try:
        with conn.cursor() as cur:
            cur.execute(f'CREATE SCHEMA "{schema}"')
            cur.execute(f'SET search_path TO "{schema}"')
            cur.execute((_MIGRATIONS / "039-entity-edges.sql").read_text(encoding="utf-8"))
            cur.execute(insert, ("e1", None))
            sql = (_MIGRATIONS / "113-entity-edges-evidence-key.sql").read_text(encoding="utf-8")
            cur.execute(sql)
            cur.execute(sql)
            cur.execute(
                "SELECT conname FROM pg_constraint "
                "WHERE conrelid = 'entity_edges'::regclass AND contype = 'u'"
            )
            assert cur.fetchall() == [("entity_edges_relation_evidence_key",)]
            cur.execute(insert, ("e2", "memory-1"))
            cur.execute(insert, ("e3", "memory-2"))
            for again in (None, "memory-1"):
                with pytest.raises(psycopg2.errors.UniqueViolation):
                    cur.execute(insert, (uuid.uuid4().hex, again))
            cur.execute("SELECT id FROM entity_edges ORDER BY id")
            assert cur.fetchall() == [("e1",), ("e2",), ("e3",)]
    finally:
        with conn.cursor() as cur:
            cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        conn.close()


# ── the graph copy agrees ────────────────────────────────────────────────────


class _Graph:
    """A live graph store that can run something just before the next edge delete."""

    def __init__(self, store):
        self.store, self.before_delete = store, None

    def query(self, cypher, params=None):
        if "DELETE r" in cypher and self.before_delete:
            hook, self.before_delete = self.before_delete, None
            hook()
        return self.store.query(cypher, params)


@pytest.fixture
def graph(env, monkeypatch):
    """Two bank graphs that already hold the member's entries as nodes."""
    ms, uid = env["ms"], env["alice"]
    stores = {b: live_falkordb_store(f"evidence_{b}_") for b in (BANK, "coding")}
    graphs = {b: _Graph(next(gen)) for b, gen in stores.items()}
    for name in ("Ada", "Acme"):
        node = {"id": str(_ent(ms, name, uid)), "u": uid}
        for g in graphs.values():
            g.query("CREATE (:Person {lumogis_id: $id, user_id: $u})", node)
    monkeypatch.setattr(config, "get_graph_store", lambda bank=None: graphs[bank or BANK])
    yield {**env, "graphs": graphs, "gs": graphs[BANK]}
    for gen in stores.values():
        next(gen, None)


def _in_graph(gs, ms, uid):
    rows = gs.query(
        "MATCH (a {lumogis_id: $s, user_id: $u})-[r:PART_OF]->(b {lumogis_id: $d, user_id: $u}) "
        "RETURN count(r) AS c",
        {"s": _eid(ms, uid, "Ada"), "d": _eid(ms, uid, "Acme"), "u": uid},
    )
    return int(rows[0]["c"])


def test_the_graph_has_the_edge_exactly_while_a_row_is_active(graph):
    ms, uid, gs = graph["ms"], graph["alice"], graph["gs"]
    first, second = _add(uid, STATES), _add(uid, STATES)
    assert _in_graph(gs, ms, uid) == 1
    _forget(uid, first)
    assert _in_graph(gs, ms, uid) == 1
    third = _correct(uid, second, STATES)["new_memory_id"]
    assert _active(ms, uid) == [third] and _in_graph(gs, ms, uid) == 1
    _correct(uid, third, SILENT)
    assert _active(ms, uid) == [] and _in_graph(gs, ms, uid) == 0
    _state_by_hand(uid)
    assert _in_graph(gs, ms, uid) == 1


def test_the_other_banks_relation_does_not_keep_the_edge(graph):
    ms, uid, graphs = graph["ms"], graph["alice"], graph["graphs"]
    here = _add(uid, STATES)
    _add(uid, STATES, bank="coding")
    _forget(uid, here)
    assert _in_graph(graphs[BANK], ms, uid) == 0
    assert _in_graph(graphs["coding"], ms, uid) == 1


def test_an_archived_row_is_not_put_back_in_the_graph(graph):
    ms, uid, gs = graph["ms"], graph["alice"], graph["gs"]
    memory = _add(uid, STATES)
    _forget(uid, memory)
    entity_edges.store_edge(
        user_id=uid,
        bank=BANK,
        src_entity_id=_eid(ms, uid, "Ada"),
        dst_entity_id=_eid(ms, uid, "Acme"),
        relation_type="PART_OF",
        evidence_id=memory,
        ms=ms,
    )
    assert _active(ms, uid) == [] and _in_graph(gs, ms, uid) == 0


def test_a_relation_stated_during_the_graph_delete_keeps_its_edge(graph):
    ms, uid, gs = graph["ms"], graph["alice"], graph["gs"]
    memory, late = _add(uid, STATES), []
    gs.before_delete = lambda: late.append(_add(uid, STATES))
    _forget(uid, memory)
    assert _active(ms, uid) == late and len(late) == 1
    assert _in_graph(gs, ms, uid) == 1


def test_an_edge_that_cannot_be_put_back_is_left_to_the_reconcile_pass(graph, monkeypatch):
    pytest.importorskip("plugins.graph")
    from plugins.graph.reconcile import reconcile_entity_edges

    ms, uid, gs = graph["ms"], graph["alice"], graph["gs"]
    memory = _add(uid, STATES)

    def _late_writer_then_outage():
        _add(uid, STATES)
        monkeypatch.setattr(entity_edges, "_project_edge", lambda *a, **kw: False)

    gs.before_delete = _late_writer_then_outage
    _forget(uid, memory)
    row = ms.fetch_one(
        "SELECT graph_projected_at FROM entity_edges WHERE user_id = %s AND valid_until IS NULL",
        (uid,),
    )
    assert row["graph_projected_at"] is None and _in_graph(gs, ms, uid) == 0
    reconcile_entity_edges()
    assert _in_graph(gs, ms, uid) == 1
