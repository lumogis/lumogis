# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-884 / LUM-915 — each kg_mcp ``graph_query_*`` wrapper passes the caller's
``user_id`` as the keyword, read from the authenticated MCP caller.

``query_graph_tool(input_, *, user_id)`` takes the caller's identity as a
keyword-only argument and ignores any ``user_id`` inside ``input_``. The
``capture`` stand-in below is keyword-only too, so a wrapper that still puts
``user_id`` in the dict (the old positional-dict call) fails loudly.
"""

from __future__ import annotations

import json

import pytest


@pytest.fixture(autouse=True)
def _caller():
    """The authenticated caller the middleware would have set (LUM-915)."""
    import auth

    token = auth._MCP_CALLER.set(
        auth.UserContext(user_id="alice", is_authenticated=True, role="user")
    )
    yield
    auth._MCP_CALLER.reset(token)


@pytest.fixture
def captured(monkeypatch) -> dict:
    import graph.query as gq

    seen: dict = {}

    def capture(spec, *, user_id):
        seen["spec"] = dict(spec)
        seen["user_id"] = user_id
        return "ok"

    monkeypatch.setattr(gq, "query_graph_tool", capture)
    return seen


def test_graph_query_ego_passes_user_id_keyword(captured):
    from kg_mcp.server import graph_query_ego

    out = graph_query_ego("Ada", max_depth=2)
    assert out == {"output": "ok"}
    assert captured["user_id"] == "alice"
    assert "user_id" not in captured["spec"]
    assert captured["spec"]["mode"] == "ego"


def test_graph_query_path_passes_user_id_keyword(captured):
    from kg_mcp.server import graph_query_path

    graph_query_path("Ada", "Babbage", max_depth=3)
    assert captured["user_id"] == "alice"
    assert "user_id" not in captured["spec"]
    assert captured["spec"]["mode"] == "path"
    assert captured["spec"]["from_entity"] == "Ada"
    assert captured["spec"]["to_entity"] == "Babbage"


def test_graph_query_path_gives_the_tool_the_names_it_reads(monkeypatch):
    """Against the real ``query_graph_tool``: both ends arrive, so it looks them up."""
    import graph.query as gq
    from kg_mcp.server import graph_query_path

    import config

    monkeypatch.setattr(config, "get_graph_store", lambda: object())
    monkeypatch.setattr(gq, "resolve_entity_by_name", lambda name, user_id: None)

    result = json.loads(graph_query_path("Ada", "Babbage")["output"])

    assert "error" not in result
    assert (result["from_entity"], result["to_entity"]) == ("Ada", "Babbage")


def test_graph_query_mentions_passes_user_id_keyword(captured):
    from kg_mcp.server import graph_query_mentions

    graph_query_mentions("Ada", limit=5)
    assert captured["user_id"] == "alice"
    assert "user_id" not in captured["spec"]
    assert captured["spec"]["mode"] == "mentions"


def test_query_wrappers_fail_closed_without_caller(captured):
    """No ContextVar caller (tool run outside the gate) → PermissionError, no query."""
    import auth
    from kg_mcp.server import graph_get_context
    from kg_mcp.server import graph_query_ego
    from kg_mcp.server import graph_query_mentions
    from kg_mcp.server import graph_query_path

    token = auth._MCP_CALLER.set(None)
    try:
        for call in (
            lambda: graph_query_ego("Ada"),
            lambda: graph_query_path("Ada", "Babbage"),
            lambda: graph_query_mentions("Ada"),
            lambda: graph_get_context("Ada"),
        ):
            with pytest.raises(PermissionError):
                call()
    finally:
        auth._MCP_CALLER.reset(token)
    assert "spec" not in captured
