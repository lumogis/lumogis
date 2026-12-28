# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What an AI tool gets back from the MCP tools: titles, typed results, small schemas."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from datetime import timezone
from unittest.mock import Mock

import jsonschema
import mcp_server
import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from models.entities import ExtractedEntity
from models.mcp_write import ExtractedRelation
from models.mcp_write import MemoryRow
from models.memory import ContextHit
from models.memory import SessionSummary
from models.recall import RecalledMemory
from services.entity_name_rules import NameRulesUnavailable

import config
from services import mcp_write

TOOLS = [
    "memory.search",
    "memory.get_recent",
    "entity.lookup",
    "entity.search",
    "context.build",
    "recall",
    "add_memory",
    "add_entity",
    "add_relation",
    "forget",
    "update_observation",
    "checkpoint",
]
ARGS = {
    "memory.search": {"query": "q"},
    "memory.get_recent": {},
    "entity.lookup": {"name": "Ada"},
    "entity.search": {"query": "Ad"},
    "context.build": {"query": "q"},
    "recall": {"query": "q"},
    "add_memory": {"content": "Ada works at Acme"},
    "add_entity": {"name": "Ada", "entity_type": "PERSON"},
    "add_relation": {"src": "Ada", "dst": "Acme", "relation_type": "PART_OF"},
    "forget": {"memory_id": "m1"},
    "update_observation": {"memory_id": "m1", "content": "new"},
    "checkpoint": {"summary": "done"},
}
WHEN = datetime(2026, 3, 1, 9, 0, tzinfo=timezone.utc)


def _session(fn):
    """Run ``fn(client_session)`` against a freshly built server."""

    async def run():
        server = mcp_server.build_fastmcp()
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            return await fn(client)

    return asyncio.run(run())


def _call(name, args=None):
    return _session(lambda c: c.call_tool(name, ARGS[name] if args is None else args))


def _list_tools():
    return _session(lambda c: c.list_tools()).tools


@pytest.fixture(autouse=True)
def _member(monkeypatch):
    monkeypatch.setenv("MCP_DEFAULT_USER_ID", "u1")


def _fake_services(monkeypatch, *, filled: bool):
    """Every service behind the tools, with each field filled or null / empty."""

    def some(*items):
        return list(items) if filled else []

    hit = ContextHit(session_id="s1", summary="talked", score=1, scope="shared")
    monkeypatch.setattr("services.memory.retrieve_context", lambda **k: some(hit))
    monkeypatch.setattr(
        "services.memory.recent_sessions",
        lambda **k: [
            SessionSummary(
                session_id="s1", summary="talked", topics=some("t"), entities=some("Ada")
            )
        ],
    )
    entity = {
        "name": "Ada",
        "entity_type": "PERSON",
        "mention_count": 3,
        "aliases": some("A"),
        "context_tags": some("work"),
        "scope": "personal",
    }
    monkeypatch.setattr("services.entities.lookup_by_name", lambda **k: entity if filled else None)
    monkeypatch.setattr("services.entities.search_by_name", lambda **k: [entity])
    monkeypatch.setattr("services.search.semantic_search", lambda **k: [])
    memory = RecalledMemory(
        id="m1",
        content="c",
        entity_ids=some("e1"),
        valid_from=WHEN,
        valid_until=WHEN if filled else None,
        score=1,
        source_strategies=some("bm25"),
    )
    monkeypatch.setattr("services.recall.recall", lambda **k: [memory])

    monkeypatch.setattr(mcp_write.memories, "store_memory", lambda **k: "m2")
    monkeypatch.setattr(
        mcp_write.memories,
        "get_memory",
        lambda *a, **k: MemoryRow(
            id="m1",
            user_id="u1",
            bank="coding",
            content="old",
            tags=[],
            metadata={},
            valid_from=WHEN,
            valid_until=None,
            created_at=WHEN,
        ),
    )
    monkeypatch.setattr(mcp_write.memories, "archive_memory", lambda *a, **k: True)
    monkeypatch.setattr(
        mcp_write,
        "extract_entities",
        lambda *a, **k: some(ExtractedEntity(name="Ada", entity_type="PERSON")),
    )
    monkeypatch.setattr(
        mcp_write,
        "extract_relations",
        lambda *a, **k: some(
            ExtractedRelation(src_name="Ada", dst_name="Acme", relation_type="PART_OF")
        ),
    )

    def store(entities, *, decisions=None, **kwargs):
        if decisions is not None:
            decisions.extend("merge" if filled else "new" for _ in entities)
        # An entry that could not be stored is left out of the ids (checkpoint's null).
        if not filled and [e.entity_type for e in entities] == ["SESSION"]:
            return []
        return [f"e-{e.name}" for e in entities]

    monkeypatch.setattr(mcp_write, "store_entities", store)
    monkeypatch.setattr(mcp_write, "_resolve_or_create_entity", lambda name, **k: f"e-{name}")
    edges = mcp_write.entity_edges
    monkeypatch.setattr(edges, "store_edge", lambda **k: "r1")
    monkeypatch.setattr(
        edges, "find_stated_evidence", lambda **k: "mcp:add_relation:x" if filled else None
    )
    monkeypatch.setattr(edges, "fetch_active_edges_for_memory", lambda *a, **k: [])
    monkeypatch.setattr(edges, "archive_edges_for_memory", lambda *a, **k: None)
    monkeypatch.setattr(edges, "purge_graph_projections_for_edges", lambda *a, **k: None)
    ms = Mock()
    ms.fetch_one.return_value = {"name": "Ada", "entity_type": "PERSON"}
    monkeypatch.setattr(config, "get_metadata_store", lambda: ms)


def test_every_tool_declares_an_output_schema():
    assert all(t.outputSchema and t.outputSchema["properties"] for t in _list_tools())


def test_every_tool_has_a_title():
    for tool in _list_tools():
        assert tool.title and tool.title == tool.annotations.title, tool.name


def test_tool_order_is_fixed():
    assert [t.name for t in _list_tools()] == TOOLS


def test_tools_list_stays_small():
    listed = _session(lambda c: c.list_tools())
    assert len(listed.model_dump_json(exclude_none=True)) < 16 * 1024


@pytest.mark.parametrize("filled", [True, False], ids=["filled", "empty"])
@pytest.mark.parametrize("name", TOOLS)
def test_text_equals_structured_content(monkeypatch, name, filled):
    _fake_services(monkeypatch, filled=filled)

    async def run(client):
        schema = {t.name: t.outputSchema for t in (await client.list_tools()).tools}[name]
        return schema, await client.call_tool(name, ARGS[name])

    schema, result = _session(run)

    assert not result.isError, result.content[0].text
    assert json.loads(result.content[0].text) == result.structuredContent
    jsonschema.validate(result.structuredContent, schema)


def _shape(schema: dict, defs: dict):
    """A schema as nested types, with ``null`` and the required lists left out."""
    if "$ref" in schema:
        return _shape(defs[schema["$ref"].rsplit("/", 1)[1]], defs)
    options = schema.get("anyOf") or schema.get("oneOf")
    if options:
        return _shape(next(o for o in options if o.get("type") != "null"), defs)
    if schema["type"] == "object":
        return {k: _shape(v, defs) for k, v in schema.get("properties", {}).items()}
    if schema["type"] == "array":
        return [_shape(schema["items"], defs)]
    return schema["type"]


def _assert_within(model, manifest, where):
    if isinstance(model, dict):
        assert set(model) <= set(manifest), (where, set(model) - set(manifest))
        for key, value in model.items():
            _assert_within(value, manifest[key], f"{where}.{key}")
    elif isinstance(model, list):
        _assert_within(model[0], manifest[0], f"{where}[]")
    else:
        assert model == manifest, where


def test_manifest_agrees_with_result_models(monkeypatch):
    _fake_services(monkeypatch, filled=True)
    schemas = {t.name: t.outputSchema for t in _list_tools()}
    manifest = mcp_server.MCP_TOOLS_FOR_MANIFEST
    assert len(manifest) == 6
    # _shape drops ``null``; the count is never null, as the manifest says.
    count = schemas["entity.lookup"]["$defs"]["EntitySummary"]["properties"]["mention_count"]
    assert count["type"] == "integer"
    for tool in manifest:
        model = schemas[tool.name]
        _assert_within(
            _shape(model, model.get("$defs", {})), _shape(tool.output_schema, {}), tool.name
        )
        jsonschema.validate(_call(tool.name).structuredContent, tool.output_schema)


class _Entries:
    """The SQL ``add_entity`` runs, over a dict: lookup by name or other name."""

    def __init__(self, *entries):
        self.entries = {e["entity_id"]: e for e in entries}

    def fetch_all(self, query, params=None):
        return []

    def fetch_one(self, query, params=None):
        if "INSERT INTO entity_relations" in query:
            return {"source_id": params[0]}
        if "FROM entities WHERE entity_id" in query:
            return self.entries[params[0]]
        if "FROM entity_relations" in query:
            return None
        wanted = params[1].lower()
        return next(
            (
                dict(e)
                for e in self.entries.values()
                if wanted in (e["name"].lower(), *(a.lower() for a in e["aliases"]))
            ),
            None,
        )

    def execute(self, query, params=None):
        if "INSERT INTO entities" in query:
            entity_id, name, entity_type, aliases = params[:4]
            self.entries[entity_id] = {
                "entity_id": entity_id,
                "name": name,
                "entity_type": entity_type,
                "aliases": aliases,
                "context_tags": [],
                "mention_count": 1,
                "is_staged": False,
            }


@pytest.mark.parametrize(
    "asked,stored,joined",
    [("Grace", "Grace", False), ("ada lovelace", "Ada Lovelace", True), ("Ada", None, True)],
    ids=["new", "by-name", "by-other-name"],
)
def test_add_entity_says_when_it_joined_an_existing_entry(monkeypatch, asked, stored, joined):
    ms = _Entries(
        {
            "entity_id": "E",
            "name": "Ada Lovelace",
            "entity_type": "PERSON",
            "aliases": ["Ada"],
            "context_tags": [],
            "mention_count": 1,
            "is_staged": False,
        }
    )
    monkeypatch.setattr(config, "get_metadata_store", lambda: ms)
    monkeypatch.setattr(config, "get_embedder", lambda: Mock(embed=lambda t: [0.1]))
    monkeypatch.setattr(config, "get_vector_store", lambda: Mock())
    monkeypatch.setattr("services.entities.hooks.fire_background", Mock())
    monkeypatch.setattr("services.entities.entity_constraints.run_batch_constraints", lambda *a: 0)

    result = _call("add_entity", {"name": asked, "entity_type": "PERSON"})

    out = result.structuredContent
    assert out["joined_existing"] is joined
    assert out["name"] == (stored or "Ada Lovelace")


def test_add_memory_says_when_entities_were_skipped(monkeypatch):
    _fake_services(monkeypatch, filled=True)
    assert _call("add_memory").structuredContent["entities_skipped"] is False

    def unreadable(*a, **k):
        raise NameRulesUnavailable("rules")

    monkeypatch.setattr(mcp_write, "store_entities", unreadable)

    out = _call("add_memory").structuredContent
    assert out["entities_skipped"] is True
    assert out["memory_id"] == "m2" and out["entity_ids"] == []
    assert _call("update_observation").structuredContent["entities_skipped"] is True


def test_add_relation_says_when_it_already_existed(monkeypatch):
    _fake_services(monkeypatch, filled=True)
    assert _call("add_relation").structuredContent["already_existed"] is True
    monkeypatch.setattr(mcp_write.entity_edges, "find_stated_evidence", lambda **k: None)
    assert _call("add_relation").structuredContent["already_existed"] is False


def test_checkpoint_without_entry_returns_null(monkeypatch):
    _fake_services(monkeypatch, filled=False)

    result = _call("checkpoint")

    assert result.structuredContent == {"memory_id": "m2", "entity_id": None}
    assert json.loads(result.content[0].text) == result.structuredContent
