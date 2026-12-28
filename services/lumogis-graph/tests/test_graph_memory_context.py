# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The ``[Graph]`` lines and the entity rows behind them (lumogis-graph)."""

from __future__ import annotations

from datetime import datetime
from datetime import timezone

import pytest

import config


class _Meta:
    def __init__(self, rows: list[dict]):
        self._rows = rows

    def fetch_all(self, query, params=None):
        del params
        # _hidden_entity_ids (not the Hide clause inside the seed queries): nobody hid anything.
        if "AS id FROM entity_hidden" in query:
            return []
        return list(self._rows)

    def fetch_one(self, query, params=None):
        del query
        if not params:
            return self._rows[0] if self._rows else None
        eid = str(params[0])
        for r in self._rows:
            if str(r.get("entity_id")) == eid:
                return r
        return None

    def execute(self, query, params=None):
        del query, params


class _Graph:
    def ping(self):
        return True

    def create_node(self, labels, properties):
        del labels, properties
        return "n1"

    def create_edge(self, from_id, to_id, rel_type, properties):
        del from_id, to_id, rel_type, properties

    def query(self, cypher, params=None):
        del cypher, params
        return []


def _row(**extra) -> dict:
    return {
        "entity_id": "e1",
        "name": "Ada",
        "entity_type": "PERSON",
        "aliases": [],
        "mention_count": 10,
        **extra,
    }


def _context_lines(monkeypatch, row: dict, edges: list[dict]) -> list[str]:
    from graph import query as gq

    meta = _Meta([row])
    monkeypatch.setattr(config, "get_metadata_store", lambda: meta)
    monkeypatch.setattr(config, "get_graph_store", lambda: _Graph())
    monkeypatch.setattr(config, "get_graph_min_mention_count", lambda: 1)
    monkeypatch.setattr(config, "get_context_entity_budget", lambda: 5)
    monkeypatch.setattr(config, "get_context_max_edges", lambda: 5)
    monkeypatch.setattr(config, "get_context_entity_semantic_enabled", lambda: False)
    monkeypatch.setattr(gq, "ego_network", lambda *a, **k: {"edges": edges})

    frags: list[str] = []
    gq.on_context_building(
        query=f"Tell me about {row['name']}", context_fragments=frags, user_id="default"
    )
    return frags


def test_context_line_says_named_in_the_same_sources(monkeypatch):
    edges = [
        {"neighbor_name": "Bob", "strength": 2},
        {"neighbor_name": "Cl\neo", "strength": 1},
        {"neighbor_name": "Dan", "strength": None},
    ]
    assert _context_lines(monkeypatch, _row(), edges) == [
        "[Graph] Ada (PERSON) is named in the same sources as: "
        "Bob (2 sources), Cleo (1 source), Dan."
    ]


def test_context_line_has_no_score_or_relationship_word(monkeypatch):
    then = datetime(2024, 6, 1, tzinfo=timezone.utc)
    row = _row(memory_type="relationship", last_verified_at=then, updated_at=then)
    (line,) = _context_lines(monkeypatch, row, [{"neighbor_name": "Bob", "strength": 2}])
    for word in ("relat", "hint", "confidence", "last_seen"):
        assert word not in line


@pytest.mark.parametrize("memory_type", [None, "correction"])
@pytest.mark.parametrize("edges", [[], [{"neighbor_name": None, "strength": 3}]])
def test_entry_without_neighbours_gets_no_line(monkeypatch, memory_type, edges):
    assert _context_lines(monkeypatch, _row(memory_type=memory_type), edges) == []


def test_fetch_entity_row_for_context_sql_includes_visibility_and_entity_id(monkeypatch):
    """Regression: a change to the column list must not drop the WHERE clause."""
    from graph import query as gq

    captured: dict[str, object] = {}

    class _CaptureMeta:
        def fetch_one(self, query, params=None):
            captured["query"] = query
            captured["params"] = params
            return None

    monkeypatch.setattr(config, "get_metadata_store", lambda: _CaptureMeta())
    gq._fetch_entity_row_for_context("ent-42", "user-1")

    query = str(captured.get("query", ""))
    assert "WHERE" in query
    assert "entity_id = %s" in query
    assert "is_staged IS NOT TRUE" in query
    assert captured.get("params") is not None
    assert captured["params"][-1] == "ent-42"
