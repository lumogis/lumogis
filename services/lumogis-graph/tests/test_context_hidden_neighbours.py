# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""An entry the member hid is not named as a neighbour in graph context (LUM-196).

``ego_network(exclude_ids=...)``, ``on_context_building`` and ``query_graph``
(mode ego) must never name a hidden entry, and must name no neighbours at all when
the hidden-id lookup fails. That the ids from ``_hidden_entity_ids`` equal the
``lumogis_id`` values FalkorDB stores is proven on a live graph in
``orchestrator/tests/integration/test_graph_shared_unshare_falkordb_live.py``.
"""

from __future__ import annotations

import json
import re

import pytest
from graph import query as gq

import config

ADA = {
    "entity_id": "e-ada",
    "name": "Ada",
    "entity_type": "PERSON",
    "aliases": [],
    "mention_count": 10,
    "updated_at": None,
    "memory_type": None,
    "last_verified_at": None,
}
NEIGHBOURS = [
    {"neighbor_id": "n1", "neighbor_name": "Bob", "neighbor_type": "PERSON", "strength": 3},
    {"neighbor_id": "n2", "neighbor_name": "Clinic", "neighbor_type": "ORG", "strength": 2},
]


class _Meta:
    """``hidden`` is what the hidden-id query returns; ``None`` makes it raise."""

    def __init__(self, hidden=()):
        self.hidden = hidden
        self.fetched: list[tuple[str, tuple]] = []

    def fetch_all(self, query, params=None):
        self.fetched.append((query, tuple(params or ())))
        if "AS id FROM entity_hidden" in query:
            if self.hidden is None:
                raise RuntimeError("db down")
            return [{"id": i} for i in self.hidden]
        return [dict(ADA)]

    def fetch_one(self, query, params=None):
        self.fetched.append((query, tuple(params or ())))
        if "allows_shared" in query:
            return {"allows_shared": True}
        return dict(ADA)

    def execute(self, query, params=None):
        del query, params


class _Graph:
    """Answers the ego query with both neighbours, minus ``$exclude_ids`` like Cypher does."""

    def __init__(self):
        self.queries: list[tuple[str, dict]] = []

    def ping(self):
        return True

    def query(self, cypher, params=None):
        params = dict(params or {})
        self.queries.append((cypher, params))
        excluded = set(params.get("exclude_ids", ()))
        return [r for r in NEIGHBOURS if r["neighbor_id"] not in excluded]


@pytest.fixture
def env(monkeypatch):
    graph = _Graph()
    monkeypatch.setattr(config, "get_graph_store", lambda: graph)
    monkeypatch.setattr(config, "get_graph_min_mention_count", lambda: 1)
    monkeypatch.setattr(config, "get_context_entity_budget", lambda: 5)
    monkeypatch.setattr(config, "get_context_max_edges", lambda: 5)
    monkeypatch.setattr(config, "get_context_entity_semantic_enabled", lambda: False)

    def use(meta):
        monkeypatch.setattr(config, "get_metadata_store", lambda: meta)
        return meta

    use(_Meta())
    env_ = type("Env", (), {"graph": graph, "use": staticmethod(use)})
    return env_


def _context(query="Tell me about Ada"):
    frags: list[str] = []
    gq.on_context_building(query=query, context_fragments=frags, user_id="bob")
    return frags


# ── ego_network ──────────────────────────────────────────────────────────────


def test_ego_network_excludes_ids_in_cypher(env):
    result = gq.ego_network(env.graph, "e-ada", "bob", exclude_ids={"n2"})
    cypher, params = env.graph.queries[0]
    assert "NOT neighbor.lumogis_id IN $exclude_ids" in cypher
    assert params["exclude_ids"] == ["n2"]
    # Every $name in the Cypher has exactly one key: no collision with the visibility params.
    assert set(re.findall(r"\$(\w+)", cypher)) <= set(params)
    assert [e["neighbor_id"] for e in result["edges"]] == ["n1"]


def test_ego_network_without_exclude_is_unchanged(env):
    gq.ego_network(env.graph, "e-ada", "bob")
    cypher, params = env.graph.queries[0]
    assert "exclude_ids" not in cypher and "exclude_ids" not in params


# ── hidden ids ───────────────────────────────────────────────────────────────


def test_hidden_ids_empty_when_nothing_hidden(env):
    env.use(_Meta(hidden=()))
    assert gq._hidden_entity_ids("bob") == set()
    assert len(_context()) == 1  # an empty set must not swallow every chat


def test_hidden_ids_none_when_the_lookup_fails(env):
    env.use(_Meta(hidden=None))
    assert gq._hidden_entity_ids("bob") is None


# ── chat context ─────────────────────────────────────────────────────────────


def test_context_drops_hidden_neighbour(env):
    env.use(_Meta(hidden={"n2"}))
    (line,) = _context()
    assert "Bob" in line and "Clinic" not in line


def test_context_all_neighbours_hidden_skips_line(env):
    env.use(_Meta(hidden={"n1", "n2"}))
    assert _context() == []


def test_context_hidden_lookup_failure_injects_nothing(env):
    env.use(_Meta(hidden=None))
    assert _context() == []
    assert env.graph.queries == []  # not even asked


# ── query_graph, mode ego ────────────────────────────────────────────────────


def _ego(env):
    return json.loads(gq._handle_ego(env.graph, {"entity": "Ada"}, "bob", 10))


def test_query_graph_ego_drops_hidden_neighbour(env):
    env.use(_Meta(hidden={"n2"}))
    out = _ego(env)
    assert [n["neighbor_name"] for n in out["neighbors"]] == ["Bob"]
    assert "Clinic" not in out["summary"]


def test_query_graph_ego_hidden_lookup_failure(env):
    env.use(_Meta(hidden=None))
    out = _ego(env)
    assert out["found"] is False and out["error"] == "unavailable"
    assert "can't answer right now" in out["message"]
    assert "neighbors" not in out


def test_query_graph_ego_not_found_has_no_error_key(env, monkeypatch):
    monkeypatch.setattr(gq, "resolve_entity_by_name", lambda name, user_id: None)
    out = _ego(env)
    assert out["found"] is False and "error" not in out


# ── seed resolution ──────────────────────────────────────────────────────────


def test_resolve_entity_by_name_carries_hide_clause(env):
    meta = env.use(_Meta())
    gq.resolve_entity_by_name("Ada", "bob")
    sql, params = next((q, p) for q, p in meta.fetched if "FROM entities" in q)
    assert "NOT EXISTS (SELECT 1 FROM entity_hidden h WHERE h.user_id = %s" in sql
    assert params[-3:] == ("Ada", "Ada", "Ada")  # the name stays last
    assert params.count("bob") == 2  # visibility, then Hide
    assert sql.count("%s") == len(params)
