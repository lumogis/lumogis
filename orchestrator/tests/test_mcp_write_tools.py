# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Unit tests for the MCP write surface orchestrator (LUM-291)."""

from unittest.mock import Mock

import pytest
from models.entities import ExtractedEntity
from models.mcp_write import AddEntityInput
from models.mcp_write import AddMemoryInput
from models.mcp_write import ExtractedRelation

from services import mcp_write


def test_add_memory_degrades_when_no_extraction(monkeypatch):
    monkeypatch.setattr(mcp_write.memories, "store_memory", lambda **k: "mem1")
    monkeypatch.setattr(mcp_write, "extract_entities", lambda *a, **k: [])
    monkeypatch.setattr(mcp_write, "extract_relations", lambda *a, **k: [])
    out = mcp_write.add_memory(user_id="u", bank="coding", content="hi")
    assert out == {
        "memory_id": "mem1",
        "entity_ids": [],
        "relation_ids": [],
        "entities_skipped": False,
    }


def test_add_memory_stores_entities_and_edges(monkeypatch):
    monkeypatch.setattr(mcp_write.memories, "store_memory", lambda **k: "mem1")
    monkeypatch.setattr(
        mcp_write,
        "extract_entities",
        lambda *a, **k: [
            ExtractedEntity(name="A", entity_type="CONCEPT"),
            ExtractedEntity(name="B", entity_type="CONCEPT"),
        ],
    )
    monkeypatch.setattr(mcp_write, "store_entities", lambda *a, **k: ["a", "b"])
    monkeypatch.setattr(
        mcp_write,
        "extract_relations",
        lambda *a, **k: [ExtractedRelation(src_name="A", dst_name="B", relation_type="DEPENDS_ON")],
    )
    monkeypatch.setattr(mcp_write, "_resolve_or_create_entity", lambda name, **k: f"id-{name}")
    monkeypatch.setattr(mcp_write.entity_edges, "store_edge", lambda **k: "edge1")
    out = mcp_write.add_memory(user_id="u", bank="coding", content="A depends on B")
    assert out["memory_id"] == "mem1"
    assert out["entity_ids"] == ["a", "b"]
    assert out["relation_ids"] == ["edge1"]


def test_add_entity_bypasses_quality_gate(monkeypatch):
    captured = {}

    def fake_store(
        entities, evidence_id, evidence_type, user_id, *, skip_quality_gate=False, decisions=None
    ):
        decisions.append("new")
        captured["skip"] = skip_quality_gate
        captured["evidence_type"] = evidence_type
        return ["ent1"]

    ms = Mock()
    ms.fetch_one.return_value = {"entity_type": "CONCEPT"}
    monkeypatch.setattr(mcp_write.config, "get_metadata_store", lambda: ms)
    monkeypatch.setattr(mcp_write, "store_entities", fake_store)
    out = mcp_write.add_entity(user_id="u", bank="coding", name="X", entity_type="CONCEPT")
    assert out == {
        "entity_id": "ent1",
        "entity_type": "CONCEPT",
        "name": "X",
        "joined_existing": False,
    }
    assert captured["skip"] is True
    assert captured["evidence_type"] == "MEMORY"


def test_add_relation_resolves_and_stores(monkeypatch):
    monkeypatch.setattr(mcp_write, "_resolve_or_create_entity", lambda name, **k: f"id-{name}")
    monkeypatch.setattr(mcp_write.entity_edges, "find_stated_evidence", lambda **k: None)
    captured = {}
    monkeypatch.setattr(
        mcp_write.entity_edges,
        "store_edge",
        lambda **k: captured.update(k) or "edge1",
    )
    out = mcp_write.add_relation(
        user_id="u", bank="coding", src="A", dst="B", relation_type="DEPENDS_ON"
    )
    assert out == {"relation_id": "edge1", "already_existed": False}
    assert captured["src_entity_id"] == "id-A" and captured["dst_entity_id"] == "id-B"


def test_memory_evidence_maps_to_mentioned_in_memory(monkeypatch):
    """Proves the entities.py change: evidence_type='MEMORY' → MENTIONED_IN_MEMORY."""
    import config as cfg
    from services import entities

    ms = Mock()
    ms.fetch_one.return_value = None  # no existing entity → fresh insert
    emb = Mock()
    emb.embed.return_value = [0.1] * 4
    vs = Mock()
    monkeypatch.setattr(cfg, "get_metadata_store", lambda: ms)
    monkeypatch.setattr(cfg, "get_embedder", lambda: emb)
    monkeypatch.setattr(cfg, "get_vector_store", lambda: vs)
    monkeypatch.setattr(entities.entity_constraints, "run_batch_constraints", lambda *a, **k: 0)
    monkeypatch.setattr(entities.hooks, "fire_background", lambda *a, **k: None)

    ids = entities.store_entities(
        [ExtractedEntity(name="FalkorDB", entity_type="PROJECT")],
        evidence_id="m1",
        evidence_type="MEMORY",
        skip_quality_gate=True,
    )
    assert len(ids) == 1
    rel_inserts = [c for c in ms.execute.call_args_list if "entity_relations" in c.args[0]]
    assert rel_inserts
    assert any("MENTIONED_IN_MEMORY" in str(c.args[1]) for c in rel_inserts)


def test_explicit_entity_with_low_quality_name_not_discarded(monkeypatch):
    """skip_quality_gate routes around score_and_filter_entities (which would
    otherwise discard a stop-list / low-score name)."""
    import config as cfg
    from services import entities

    ms = Mock()
    ms.fetch_one.return_value = None
    emb = Mock()
    emb.embed.return_value = [0.1]
    vs = Mock()
    monkeypatch.setattr(cfg, "get_metadata_store", lambda: ms)
    monkeypatch.setattr(cfg, "get_embedder", lambda: emb)
    monkeypatch.setattr(cfg, "get_vector_store", lambda: vs)
    monkeypatch.setattr(entities.entity_constraints, "run_batch_constraints", lambda *a, **k: 0)
    monkeypatch.setattr(entities.hooks, "fire_background", lambda *a, **k: None)

    # "the" would normally be discarded by the quality gate's stop-list.
    ids = entities.store_entities(
        [ExtractedEntity(name="the", entity_type="CONCEPT")],
        evidence_id="e1",
        evidence_type="MEMORY",
        skip_quality_gate=True,
    )
    assert len(ids) == 1  # written despite the low-quality name


def test_input_validation_bounds_and_allowlists():
    # entity_type ORG maps; ORGANISATION rejected (would fall to Concept in graph)
    assert AddEntityInput(name="x", entity_type="org").entity_type == "ORG"
    with pytest.raises(Exception):
        AddEntityInput(name="x", entity_type="ORGANISATION")
    # a blank name is refused up front (store_entities would skip it, LUM-1007)
    with pytest.raises(ValueError, match="blank"):
        AddEntityInput(name="   ", entity_type="ORG")
    # content cap
    with pytest.raises(Exception):
        AddMemoryInput(content="x" * 8001)
    # bank charset
    with pytest.raises(Exception):
        AddMemoryInput(content="ok", bank="Bad Bank!")


def test_add_memory_extracted_entities_still_gated(monkeypatch):
    """The asymmetry guard: add_memory must NOT pass skip_quality_gate for
    its LLM-extracted entities (a blanket bypass would admit hallucinations)."""
    from models.entities import ExtractedEntity

    captured = {}

    def spy_store(entities, evidence_id, evidence_type, user_id, *, skip_quality_gate=False):
        captured["skip"] = skip_quality_gate
        return []

    monkeypatch.setattr(mcp_write.memories, "store_memory", lambda **k: "mem1")
    monkeypatch.setattr(
        mcp_write,
        "extract_entities",
        lambda *a, **k: [ExtractedEntity(name="A", entity_type="CONCEPT")],
    )
    monkeypatch.setattr(mcp_write, "store_entities", spy_store)
    monkeypatch.setattr(mcp_write, "extract_relations", lambda *a, **k: [])
    mcp_write.add_memory(user_id="u", bank="coding", content="hi")
    assert captured["skip"] is False  # gate stays ON for extracted entities


def test_add_relation_input_rejects_off_allowlist():
    from models.mcp_write import AddRelationInput

    with pytest.raises(Exception):
        AddRelationInput(src="A", dst="B", relation_type="DROP TABLE")


def _wire_services(monkeypatch, ms):
    import config as cfg

    emb = Mock()
    emb.embed.return_value = [0.1] * 4
    monkeypatch.setattr(cfg, "get_metadata_store", lambda: ms)
    monkeypatch.setattr(cfg, "get_embedder", lambda: emb)
    monkeypatch.setattr(cfg, "get_vector_store", lambda: Mock())
    monkeypatch.setattr("services.entities.hooks.fire_background", Mock())


def test_add_entity_with_a_known_name_joins_that_entry(monkeypatch):
    """One entry per name for every writer (LUM-1007): the stored kind is kept."""
    from services import entities

    existing = {
        "entity_id": "E",
        "name": "Meier Pharmacy",
        "entity_type": "ORG",
        "aliases": [],
        "context_tags": ["pharmacy"],
        "mention_count": 1,
        "is_staged": False,
    }
    ms = Mock()
    ms.fetch_all.return_value = []

    def fetch_one(query, params=None):
        if "entity_type FROM entities WHERE entity_id" in query:  # kind read-back
            return {"name": "Meier Pharmacy", "entity_type": "ORG"}
        if "INSERT INTO entity_relations" in query:
            return {"source_id": "E"}
        if "FROM entity_relations" in query:  # once-per-evidence lookup
            return None
        if "FROM entities" in query and "lower(name) = lower(%s)" in query:
            return existing
        return None

    ms.fetch_one.side_effect = fetch_one
    _wire_services(monkeypatch, ms)
    fired = Mock()
    monkeypatch.setattr(entities.hooks, "fire_background", fired)

    out = mcp_write.add_entity(user_id="u", bank="b", name="Meier Pharmacy", entity_type="PERSON")

    assert out == {
        "entity_id": "E",
        "entity_type": "ORG",
        "name": "Meier Pharmacy",
        "joined_existing": True,
    }
    assert not any("INSERT INTO entities" in str(c.args[0]) for c in ms.execute.call_args_list)
    assert fired.call_args.kwargs["entity_type"] == "ORG"


def _memory_with_relation(monkeypatch, dst_name, lookup):
    monkeypatch.setattr(mcp_write.memories, "store_memory", lambda **k: "mem1")
    monkeypatch.setattr(
        mcp_write,
        "extract_entities",
        lambda *a, **k: [ExtractedEntity(name="Anna Becker", entity_type="PERSON")],
    )
    stored: list[str] = []

    def fake_store(entities, *a, **k):
        stored.extend(e.name for e in entities)
        return [f"id-{e.name}" for e in entities]

    monkeypatch.setattr(mcp_write, "store_entities", fake_store)
    monkeypatch.setattr(
        mcp_write,
        "extract_relations",
        lambda *a, **k: [
            ExtractedRelation(src_name="Anna Becker", dst_name=dst_name, relation_type="RELATES_TO")
        ],
    )
    edges: list[dict] = []
    monkeypatch.setattr(mcp_write.entity_edges, "store_edge", lambda **k: edges.append(k) or "e1")
    ms = Mock()
    ms.fetch_one.side_effect = lookup
    monkeypatch.setattr(mcp_write.config, "get_metadata_store", lambda: ms)
    monkeypatch.setattr(mcp_write.entity_name_rules, "apply_name_rules", lambda es, uid: es)
    out = mcp_write.add_memory(user_id="u", bank="coding", content="Anna attends Autumn term")
    return out, stored, edges


def test_add_memory_skips_a_relation_to_a_calendar_word(monkeypatch):
    out, stored, edges = _memory_with_relation(monkeypatch, "Autumn term", lambda q, p=None: None)
    assert "Autumn term" not in stored
    assert edges == []
    assert out["relation_ids"] == [] and out["memory_id"] == "mem1"


def test_add_memory_relation_control_to_a_real_name_is_stored(monkeypatch):
    out, stored, edges = _memory_with_relation(
        monkeypatch, "Meier Pharmacy", lambda q, p=None: None
    )
    assert "Meier Pharmacy" in stored
    assert out["relation_ids"] == ["e1"]


def test_add_memory_uses_an_existing_entry_even_if_it_looks_like_a_date(monkeypatch):
    def lookup(q, p=None):
        return {"entity_id": "M"} if p and p[1] in ("May", "Anna Becker") else None

    out, stored, edges = _memory_with_relation(monkeypatch, "May", lookup)
    assert "May" not in stored
    assert edges and edges[0]["dst_entity_id"] == "M"
