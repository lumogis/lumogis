# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Deleting a member on a real knowledge graph (LUM-188).

Two throwaway members get graph data through the real graph writer, on a FalkorDB graph
made for this test. Everything of the deleted member goes except the entry they shared, and
nothing of the other member changes. Skips when Postgres or FalkorDB is unreachable.
"""
# ruff: noqa: F811 - pytest fixtures are imported by name and requested by name

from __future__ import annotations

import importlib.util

import pytest
from tests.integration._kg_live import live_falkordb_store
from tests.integration.test_account_state_cascade_live import auth_env  # noqa: F401
from tests.integration.test_account_state_cascade_live import cast  # noqa: F401
from tests.integration.test_account_state_cascade_live import live_postgres  # noqa: F401
from tests.integration.test_kept_items_live import kept_admin
from tests.integration.test_user_erasure_live import shared_things  # noqa: F401
from tests.integration.test_user_erasure_live import stores  # noqa: F401

import config
from services import kept_items
from services import user_erasure

if importlib.util.find_spec("plugins.graph") is None:
    pytest.skip("plugins.graph not in tree", allow_module_level=True)

from plugins.graph import writer


@pytest.fixture
def graph(stores, monkeypatch):
    for gs in live_falkordb_store("itest_erase_"):
        monkeypatch.setattr(
            config, "get_graph_store", lambda bank=None: gs if bank in (None, "personal") else None
        )
        yield gs


def _nodes(gs, uid: str) -> list[dict]:
    return gs.query(
        "MATCH (n) WHERE n.user_id = $uid RETURN labels(n) AS labels, n.lumogis_id AS id, "
        "n.name AS name, n.scope AS scope ORDER BY id",
        {"uid": uid},
    )


def _edges(gs, uid: str) -> list[dict]:
    return gs.query(
        "MATCH (a)-[r]->(b) WHERE r.user_id = $uid RETURN type(r) AS kind, "
        "a.lumogis_id AS a, b.lumogis_id AS b ORDER BY kind, a, b",
        {"uid": uid},
    )


def _project_member(ms, gs, uid: str) -> None:
    """Every row this member has goes into the graph, as the daily reconcile would do it."""
    for doc in ms.fetch_all(
        "SELECT * FROM file_index WHERE user_id = %s AND scope = 'personal'", (uid,)
    ):
        writer.project_document(
            gs, file_path=doc["file_path"], file_type=doc["file_type"], user_id=uid, ms=ms
        )
    for note in ms.fetch_all("SELECT * FROM notes WHERE user_id = %s", (uid,)):
        writer.project_note(
            gs,
            note_id=str(note["note_id"]),
            user_id=uid,
            scope=note["scope"],
            published_from=str(note["published_from"]) if note["published_from"] else None,
            ms=ms,
        )
    for entry in ms.fetch_all(
        "SELECT e.*, r.evidence_id FROM entities e JOIN entity_relations r "
        "ON r.source_id = e.entity_id WHERE e.user_id = %s AND e.scope = 'personal'",
        (uid,),
    ):
        writer.project_entity(
            gs,
            entity_id=str(entry["entity_id"]),
            entity_type=entry["entity_type"],
            name=entry["name"],
            evidence_id=entry["evidence_id"],
            evidence_type="DOCUMENT",
            user_id=uid,
            ms=ms,
        )
    for entry in ms.fetch_all(
        "SELECT entity_id::text AS id FROM entities WHERE user_id = %s AND scope = 'shared'",
        (uid,),
    ):
        assert (
            writer.converge_shared_entity_node(user_id=uid, proj_entity_id=entry["id"], ms=ms)
            == "written"
        )


def _seed_other_member(ms, uid: str) -> None:
    ms.execute("INSERT INTO notes (text, user_id) VALUES ('theirs', %s)", (uid,))
    ms.execute(
        "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id) "
        "VALUES (%s, 'h', 'pdf', 1, %s)",
        (f"/{uid}/theirs.pdf", uid),
    )
    # The same name as an entry of the deleted member.
    entry = ms.fetch_one(
        "INSERT INTO entities (name, entity_type, user_id) VALUES ('Secret', 'PERSON', %s) "
        "RETURNING entity_id",
        (uid,),
    )
    ms.execute(
        "INSERT INTO entity_relations (source_id, relation_type, evidence_type, evidence_id, "
        "user_id) VALUES (%s, 'MENTIONED_IN', 'DOCUMENT', %s, %s)",
        (entry["entity_id"], f"/{uid}/theirs.pdf", uid),
    )


def test_only_what_the_member_shared_stays_in_the_graph(
    cast, live_postgres, stores, shared_things, graph
):
    ms, gone = live_postgres, shared_things.owner
    admin, _ = cast.user("admin", "admin")
    other, _ = cast.user("other")
    _seed_other_member(ms, other)
    _project_member(ms, graph, gone)
    _project_member(ms, graph, other)
    # A link the deleted member's data made from their entry to the other member's.
    graph.query(
        "MATCH (a {name: 'Secret', user_id: $gone}), (b {name: 'Secret', user_id: $other}) "
        "CREATE (a)-[:RELATES_TO {user_id: $gone}]->(b)",
        {"gone": gone, "other": other},
    )
    before = _nodes(graph, gone)
    assert {"Landlord", "Secret"} <= {n["name"] for n in before}
    shared_before = [n for n in before if n["scope"] == "shared"]
    assert [n["name"] for n in shared_before if n["name"]] == ["Landlord"]
    assert len(_edges(graph, gone)) >= 3
    theirs = _nodes(graph, other), _edges(graph, other)
    assert len(theirs[0]) == 3 and theirs[1]

    receipt = user_erasure.erase_member(gone, by_admin_user_id=admin)

    assert receipt.status == "complete", receipt.warnings
    removed = {s.name: s.removed_count for s in receipt.sections}["falkordb/nodes"]
    assert removed == len(before) - len(shared_before)
    assert _nodes(graph, gone) == shared_before
    assert _edges(graph, gone) == []
    assert (_nodes(graph, other), _edges(graph, other)) == theirs


@pytest.mark.parametrize("action", ["transfer", "delete"])
def test_the_shared_entry_leaves_the_graph_with_its_old_owner(
    cast, live_postgres, stores, shared_things, graph, monkeypatch, action
):
    from services.admin_unshare import admin_unshare

    ms, gone = live_postgres, shared_things.owner
    _project_member(ms, graph, gone)
    admin, _ = kept_admin(cast, stores, monkeypatch)
    heir, _ = cast.user("heir")
    user_erasure.erase_member(gone, by_admin_user_id=admin.user_id)
    entry = ms.fetch_one("SELECT entity_id::text AS id FROM entities WHERE user_id = %s", (gone,))[
        "id"
    ]
    assert entry in {n["id"] for n in _nodes(graph, gone)}

    if action == "transfer":
        kept_items.transfer(actor=admin, resource="entities", pk=entry, to_user_id=heir)
        _project_member(ms, graph, heir)
        named = [n for n in _nodes(graph, heir) if n["name"] == "Landlord"]
        assert "shared" in {n["scope"] for n in named}
    else:
        admin_unshare(actor=admin, resource="entities", pk=entry)
    # The event that takes the node out runs in the background; this is what it calls.
    writer.on_entity_unshared(user_id=gone, refs=[{"proj_entity_id": entry}])
    assert entry not in {n["id"] for n in _nodes(graph, gone)}
