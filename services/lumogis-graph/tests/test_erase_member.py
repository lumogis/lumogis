# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``POST /erase-member`` deletes one member's graph data in every bank (LUM-188)."""

from __future__ import annotations

import os
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import config


@pytest.fixture
def client() -> TestClient:
    from routes.erase_member import router

    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


@pytest.fixture
def secret(monkeypatch) -> dict[str, str]:
    monkeypatch.setenv("GRAPH_WEBHOOK_SECRET", "s3cret")
    return {"Authorization": "Bearer s3cret"}


class _Graph:
    def __init__(self, batches: list[int]) -> None:
        self.batches = batches
        self.calls: list[tuple[str, dict]] = []

    def query(self, cypher: str, params: dict | None = None) -> list[dict]:
        self.calls.append((cypher, params or {}))
        return [{"deleted": self.batches.pop(0)}] if "DETACH DELETE" in cypher else []


def test_needs_the_shared_secret(client, secret, monkeypatch):
    monkeypatch.setattr(config, "get_graph_store", lambda bank=None: pytest.fail("not allowed in"))
    assert client.post("/erase-member", json={"user_id": "m"}).status_code == 401


def test_every_bank_is_cleared_in_batches(client, secret, monkeypatch):
    from routes import erase_member

    graphs = {
        "coding": _Graph([0]),
        "default": _Graph([1]),
        "personal": _Graph([erase_member._BATCH, 7]),
    }
    monkeypatch.setattr(config, "get_graph_store", graphs.__getitem__)
    r = client.post("/erase-member", json={"user_id": "m"}, headers=secret)
    assert r.status_code == 200, r.text
    assert r.json() == {"nodes_deleted": erase_member._BATCH + 8}
    for graph in graphs.values():
        assert graph.batches == []
        assert all(params["uid"] == "m" for _cypher, params in graph.calls)


def test_no_store_or_a_failing_one_is_a_503(client, secret, monkeypatch):
    monkeypatch.setattr(config, "get_graph_store", lambda bank=None: None)
    assert client.post("/erase-member", json={"user_id": "m"}, headers=secret).status_code == 503

    class Broken:
        def query(self, *_a, **_k):
            raise ConnectionError

    monkeypatch.setattr(config, "get_graph_store", lambda bank=None: Broken())
    assert client.post("/erase-member", json={"user_id": "m"}, headers=secret).status_code == 503


@pytest.mark.integration
@pytest.mark.skipif(
    os.environ.get("KG_INTEGRATION_FALKORDB") != "1",
    reason="needs a FalkorDB (KG_INTEGRATION_FALKORDB=1)",
)
def test_on_a_real_graph_only_the_members_private_nodes_and_edges_go(client, secret, monkeypatch):
    from adapters.falkordb_store import FalkorDBStore

    url = os.environ.get("FALKORDB_URL", "redis://falkordb:6379")
    gs = FalkorDBStore(url=url, graph_name=f"erase_{uuid.uuid4().hex[:8]}")
    monkeypatch.setattr(config, "get_graph_store", lambda bank=None: gs)
    try:
        gs.query(
            "CREATE (a:Entity {user_id: 'gone'}), (b:Entity {user_id: 'stays'}), "
            "(c:Entity {user_id: 'stays'}), (s:Entity {user_id: 'gone', scope: 'shared'}), "
            "(t:Entity {user_id: 'gone', scope: 'shared'}), (s)-[:KNOWS {user_id: 'gone'}]->(t), "
            "(s)-[:KNOWS {user_id: 'gone'}]->(b), (a)-[:KNOWS {user_id: 'gone'}]->(b), "
            "(b)-[:KNOWS {user_id: 'gone'}]->(c), (b)-[:KNOWS {user_id: 'stays'}]->(c)"
        )
        r = client.post("/erase-member", json={"user_id": "gone"}, headers=secret)
        assert r.status_code == 200, r.text
        assert r.json() == {"nodes_deleted": 1}
        nodes = gs.query("MATCH (n) RETURN n.user_id AS u")
        edges = gs.query("MATCH ()-[r]->() RETURN r.user_id AS u")
        assert sorted(n["u"] for n in nodes) == ["gone", "gone", "stays", "stays"]
        assert sorted(e["u"] for e in edges) == ["gone", "stays"]
        again = client.post("/erase-member", json={"user_id": "gone"}, headers=secret)
        assert again.json() == {"nodes_deleted": 0}
    finally:
        gs.query("MATCH (n) DETACH DELETE n")
