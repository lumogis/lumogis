# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Tests for the Area-4 MCP server surface.

Covers:
  * build_core_manifest() returns a valid CapabilityManifest with the 6
    community tools.
  * GET /capabilities returns the manifest and round-trips through the
    Pydantic schema.
  * Each of the 5 MCP tool functions returns the documented shape, with
    the underlying service mocked.
  * GET / exposes mcp_enabled / mcp_auth_required without breaking any
    pre-existing field.
  * MCP_AUTH_TOKEN bearer middleware: blocks missing/wrong tokens, lets
    correct tokens (and the unset case) through.
  * /mcp mount survives FastAPI lifespan startup (smoke test).
  * Graceful degradation when mcp_server.mcp is None (SDK unavailable).
"""

import json

import pytest
from fastapi.testclient import TestClient
from models.capability import CapabilityManifest
from models.memory import ContextHit
from models.memory import SessionSummary

# ---------------------------------------------------------------------------
# Manifest contract
# ---------------------------------------------------------------------------


def test_build_core_manifest_round_trips_through_pydantic():
    import mcp_server

    manifest = mcp_server.build_core_manifest()
    assert isinstance(manifest, CapabilityManifest)
    assert manifest.id == "lumogis.core"
    assert manifest.transport.value == "mcp"
    # 6 community tools, exact set, in order
    names = [t.name for t in manifest.tools]
    assert names == [
        "memory.search",
        "memory.get_recent",
        "entity.lookup",
        "entity.search",
        "context.build",
        "recall",
    ]
    # Round-trip through JSON (proves model_dump and validators agree)
    reparsed = CapabilityManifest.model_validate_json(manifest.model_dump_json())
    assert reparsed == manifest


def test_capabilities_route_returns_valid_manifest_json():
    import main

    with TestClient(main.app) as client:
        resp = client.get("/capabilities")
    assert resp.status_code == 200
    body = resp.json()
    # JSON-mode dump serialises enums to their string values
    assert body["id"] == "lumogis.core"
    assert body["transport"] == "mcp"
    assert body["license_mode"] == "community"
    # Pydantic re-validates the wire format end-to-end
    CapabilityManifest.model_validate(body)


# ---------------------------------------------------------------------------
# Tool implementations — call the Python functions directly with the
# underlying services mocked. We exercise the real wrappers, not the MCP
# transport, because the transport is the SDK's responsibility.
# ---------------------------------------------------------------------------


def test_memory_search_tool_wraps_retrieve_context(monkeypatch):
    import mcp_server

    monkeypatch.setenv("MCP_DEFAULT_USER_ID", "test-user")
    fake_hits = [
        ContextHit(session_id="s1", summary="hello", score=0.91, scope="shared"),
    ]
    monkeypatch.setattr(
        "services.memory.retrieve_context",
        lambda query, limit, user_id: fake_hits,
    )
    out = mcp_server.memory_search(query="anything", limit=3)
    assert out == {
        "results": [
            {
                "session_id": "s1",
                "summary": "hello",
                "score": 0.91,
                "scope": "shared",
            },
        ],
    }


def test_memory_get_recent_tool_wraps_recent_sessions(monkeypatch):
    import mcp_server

    monkeypatch.setenv("MCP_DEFAULT_USER_ID", "test-user")
    monkeypatch.setattr(
        "services.memory.recent_sessions",
        lambda limit, user_id: [
            SessionSummary(
                session_id="s1",
                summary="x",
                topics=["a"],
                entities=["E"],
                scope="system",
            ),
        ],
    )
    out = mcp_server.memory_get_recent(limit=5)
    assert out == {
        "sessions": [
            {
                "session_id": "s1",
                "summary": "x",
                "topics": ["a"],
                "entities": ["E"],
                "scope": "system",
            },
        ],
    }


def test_entity_lookup_tool_wraps_lookup_by_name(monkeypatch):
    import mcp_server

    monkeypatch.setenv("MCP_DEFAULT_USER_ID", "test-user")
    fake = {
        "name": "Ada",
        "entity_type": "PERSON",
        "mention_count": 1,
        "aliases": [],
        "context_tags": [],
        "scope": "personal",
    }
    monkeypatch.setattr(
        "services.entities.lookup_by_name",
        lambda name, user_id: fake,
    )
    assert mcp_server.entity_lookup(name="Ada") == {"entity": fake}


def test_entity_lookup_tool_returns_none_entity_when_not_found(monkeypatch):
    import mcp_server

    monkeypatch.setenv("MCP_DEFAULT_USER_ID", "test-user")
    monkeypatch.setattr(
        "services.entities.lookup_by_name",
        lambda name, user_id: None,
    )
    assert mcp_server.entity_lookup(name="Nobody") == {"entity": None}


def test_entity_search_tool_wraps_search_by_name(monkeypatch):
    import mcp_server

    monkeypatch.setenv("MCP_DEFAULT_USER_ID", "test-user")
    rows = [
        {
            "name": "Lumogis",
            "entity_type": "PROJECT",
            "mention_count": 4,
            "aliases": [],
            "context_tags": [],
            "scope": "shared",
        }
    ]
    monkeypatch.setattr(
        "services.entities.search_by_name",
        lambda query, limit, user_id: rows,
    )
    assert mcp_server.entity_search(query="lum", limit=10) == {"entities": rows}


def test_context_build_combines_search_and_memory(monkeypatch):
    import mcp_server

    monkeypatch.setenv("MCP_DEFAULT_USER_ID", "test-user")

    class _DocHit:
        def __init__(self, text, source):
            self.text = text
            self.source = source

    monkeypatch.setattr(
        "services.search.semantic_search",
        lambda query, limit, user_id: [
            _DocHit("alpha", "doc-1"),
            _DocHit("beta", "doc-2"),
        ],
    )
    monkeypatch.setattr(
        "services.memory.retrieve_context",
        lambda query, limit, user_id: [
            ContextHit(session_id="s1", summary="gamma", score=0.5),
        ],
    )
    # Avoid pulling tiktoken / token-budget machinery into the assertion
    monkeypatch.setattr(
        "services.context_budget.truncate_text",
        lambda text, max_tokens: text,
    )
    out = mcp_server.context_build(query="x", max_tokens=2000)
    assert "alpha" in out["context"]
    assert "beta" in out["context"]
    assert "[session s1] gamma" in out["context"]
    assert out["sources"] == ["doc-1", "doc-2", "session:s1"]


def test_context_build_recovers_from_underlying_failures(monkeypatch):
    """semantic_search and retrieve_context failures must not raise."""
    import mcp_server

    monkeypatch.setenv("MCP_DEFAULT_USER_ID", "test-user")

    def boom(*a, **k):
        raise RuntimeError("backend down")

    monkeypatch.setattr("services.search.semantic_search", boom)
    monkeypatch.setattr("services.memory.retrieve_context", boom)
    monkeypatch.setattr(
        "services.context_budget.truncate_text",
        lambda text, max_tokens: text,
    )
    out = mcp_server.context_build(query="x", max_tokens=2000)
    assert out == {"context": "", "sources": []}


# ---------------------------------------------------------------------------
# GET / status_page — mcp_enabled / mcp_auth_required additions
# ---------------------------------------------------------------------------


def test_status_page_reports_mcp_enabled_when_sdk_present():
    import main

    with TestClient(main.app) as client:
        resp = client.get("/")
    body = resp.json()
    # mcp package is installed in the test env (declared in requirements-test.txt)
    assert body["mcp_enabled"] is True


def test_status_page_reports_mcp_auth_required_from_env(monkeypatch):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "secret-token")
    import main

    with TestClient(main.app) as client:
        resp = client.get("/")
    body = resp.json()
    assert body["mcp_auth_required"] is True


def test_status_page_mcp_auth_required_false_when_unset(monkeypatch):
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    import main

    with TestClient(main.app) as client:
        resp = client.get("/")
    body = resp.json()
    assert body["mcp_auth_required"] is False


def test_status_page_pre_existing_fields_unchanged():
    """Regression: every pre-existing GET / field is still present."""
    import main

    with TestClient(main.app) as client:
        resp = client.get("/")
    body = resp.json()
    for required in (
        "status",
        "embedding_model_ready",
        "documents_indexed",
        "sessions_stored",
        "entities_known",
        "services",
        "capability_services",
        "links",
        "setup_needed",
    ):
        assert required in body, f"missing pre-existing field: {required}"


# ---------------------------------------------------------------------------
# /mcp mount and MCP_AUTH_TOKEN middleware
# ---------------------------------------------------------------------------


def _mcp_initialize_payload() -> dict:
    """Minimal MCP `initialize` JSON-RPC request — the very first call any
    MCP client makes to a server. We use this as a smoke test because
    every conformant MCP server must respond to it."""
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "lumogis-test-client", "version": "0.1"},
        },
    }


def _mcp_post(client, payload, headers=None):
    base_headers = {
        "Content-Type": "application/json",
        # Streamable-HTTP requires the client to advertise it accepts both.
        "Accept": "application/json, text/event-stream",
        # FastMCP enables DNS-rebinding protection by default and only
        # allows localhost-family hosts. TestClient defaults Host to
        # `testserver` which gets rejected with 421 — override it here.
        "Host": "localhost:8000",
    }
    if headers:
        base_headers.update(headers)
    # Canonical endpoint is /mcp/ (with trailing slash) — see dashboard URL.
    # POSTing to /mcp triggers a 307 redirect that TestClient/httpx treats
    # as cross-origin (testserver vs the localhost Host we set above) and
    # therefore strips the Authorization header on the redirect, which
    # would mask real auth bugs in this test.
    return client.post("/mcp/", content=json.dumps(payload), headers=base_headers)


def test_mcp_endpoint_responds_to_initialize_when_no_token_set(monkeypatch):
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    import main

    with TestClient(main.app) as client:
        resp = _mcp_post(client, _mcp_initialize_payload())
    # Stateless JSON mode: should be a 200 with a JSON-RPC envelope, not 404
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body.get("jsonrpc") == "2.0"
    assert "result" in body, body


def test_mcp_endpoint_blocks_missing_token_when_token_required(monkeypatch):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "topsecret")
    import main

    with TestClient(main.app) as client:
        resp = _mcp_post(client, _mcp_initialize_payload())
    assert resp.status_code == 401
    assert resp.json() == {"error": "invalid mcp token"}


def test_mcp_endpoint_blocks_wrong_token(monkeypatch):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "topsecret")
    import main

    with TestClient(main.app) as client:
        resp = _mcp_post(
            client,
            _mcp_initialize_payload(),
            headers={"Authorization": "Bearer wrong"},
        )
    assert resp.status_code == 401


def test_mcp_endpoint_accepts_correct_token(monkeypatch):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "topsecret")
    import main

    with TestClient(main.app) as client:
        resp = _mcp_post(
            client,
            _mcp_initialize_payload(),
            headers={"Authorization": "Bearer topsecret"},
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body.get("jsonrpc") == "2.0"
    assert "result" in body


def test_capabilities_endpoint_not_gated_by_mcp_token(monkeypatch):
    """GET /capabilities is the public discovery contract — never gated."""
    monkeypatch.setenv("MCP_AUTH_TOKEN", "topsecret")
    import main

    with TestClient(main.app) as client:
        resp = client.get("/capabilities")
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# /mcp Origin-header DNS-rebinding guard (LUM-296)
# ---------------------------------------------------------------------------


def test_origin_host_is_local_unit():
    """Unit coverage for the host classifier behind the /mcp Origin guard."""
    from auth import _origin_host_is_local

    assert _origin_host_is_local("http://localhost:8000") is True
    assert _origin_host_is_local("http://127.0.0.1:3000") is True
    assert _origin_host_is_local("http://[::1]:9000") is True
    assert _origin_host_is_local("http://127.5.6.7") is True  # 127.0.0.0/8
    assert _origin_host_is_local("HTTP://LOCALHOST") is True  # case-insensitive
    assert _origin_host_is_local("https://evil.example") is False
    assert _origin_host_is_local("http://localhost.evil.com") is False  # no prefix over-match
    assert _origin_host_is_local("http://notlocalhost") is False
    assert _origin_host_is_local("http://127.0.0.1.evil.com") is False
    assert _origin_host_is_local("http://[") is False  # malformed bracket → fail closed, no raise
    assert _origin_host_is_local("null") is False  # sandboxed iframe / file://
    assert _origin_host_is_local("") is False


def test_mcp_endpoint_blocks_foreign_origin(monkeypatch):
    """A cross-origin browser fetch (foreign Origin) is rejected with 403,
    even when no token is required — the guard runs before the bearer gate."""
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    import main

    with TestClient(main.app) as client:
        resp = _mcp_post(
            client,
            _mcp_initialize_payload(),
            headers={"Origin": "https://evil.example"},
        )
    assert resp.status_code == 403
    assert resp.json() == {"error": "origin not allowed"}


def test_mcp_endpoint_allows_localhost_origin(monkeypatch):
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    import main

    with TestClient(main.app) as client:
        resp = _mcp_post(
            client,
            _mcp_initialize_payload(),
            headers={"Origin": "http://localhost:8000"},
        )
    assert resp.status_code == 200, resp.text


def test_mcp_endpoint_allows_loopback_ip_origin(monkeypatch):
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    import main

    with TestClient(main.app) as client:
        resp = _mcp_post(
            client,
            _mcp_initialize_payload(),
            headers={"Origin": "http://127.0.0.1:3000"},
        )
    assert resp.status_code == 200, resp.text


def test_mcp_endpoint_allows_ipv6_loopback_origin(monkeypatch):
    """Bracketed IPv6 loopback is the most parse-fragile loopback form —
    prove it passes end-to-end through the middleware, not just in the unit."""
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    import main

    with TestClient(main.app) as client:
        resp = _mcp_post(
            client,
            _mcp_initialize_payload(),
            headers={"Origin": "http://[::1]:9000"},
        )
    assert resp.status_code == 200, resp.text


def test_mcp_endpoint_allows_absent_origin(monkeypatch):
    """No Origin header (Cursor / curl / stdio bridge) is a deliberate
    pass-through — pin it so a future tightening can't silently break
    non-browser clients."""
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    import main

    with TestClient(main.app) as client:
        # _mcp_post sends no Origin header.
        resp = _mcp_post(client, _mcp_initialize_payload())
    assert resp.status_code == 200, resp.text


def test_mcp_origin_guard_precedes_bearer_check(monkeypatch):
    """A foreign Origin is rejected with 403 even with a VALID token —
    proving the rebinding guard runs ahead of _check_mcp_bearer."""
    monkeypatch.setenv("MCP_AUTH_TOKEN", "topsecret")
    import main

    with TestClient(main.app) as client:
        resp = _mcp_post(
            client,
            _mcp_initialize_payload(),
            headers={
                "Authorization": "Bearer topsecret",
                "Origin": "https://evil.example",
            },
        )
    assert resp.status_code == 403
    assert resp.json() == {"error": "origin not allowed"}


# ---------------------------------------------------------------------------
# Graceful degradation when the mcp SDK is unavailable
# ---------------------------------------------------------------------------


def test_status_page_reports_mcp_disabled_when_sdk_missing(monkeypatch):
    """If `mcp_server.mcp` is None (SDK absent), GET / still works and
    mcp_enabled is False — Core does not crash, /capabilities still serves."""
    import mcp_server

    monkeypatch.setattr(mcp_server, "mcp", None)
    import main

    with TestClient(main.app) as client:
        status_resp = client.get("/")
        cap_resp = client.get("/capabilities")
    assert status_resp.status_code == 200
    assert status_resp.json()["mcp_enabled"] is False
    # Manifest is still served from the hand-coded MCP_TOOLS_FOR_MANIFEST list
    assert cap_resp.status_code == 200
    assert cap_resp.json()["id"] == "lumogis.core"


# ---------------------------------------------------------------------------
# Read-tool bounds (LUM-914, AI-003)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("asked", "used"), [(10**9, 100), (100, 100), (7, 7), (0, 1), (-5, 1)])
def test_read_tools_clamp_limit(monkeypatch, asked, used):
    import mcp_server

    monkeypatch.setenv("MCP_DEFAULT_USER_ID", "test-user")
    seen = []

    def _record(**kw):
        seen.append(kw["limit"])
        return []

    monkeypatch.setattr("services.memory.retrieve_context", _record)
    monkeypatch.setattr("services.memory.recent_sessions", _record)
    monkeypatch.setattr("services.entities.search_by_name", _record)
    mcp_server.memory_search(query="x", limit=asked)
    mcp_server.memory_get_recent(limit=asked)
    mcp_server.entity_search(query="x", limit=asked)
    assert seen == [used] * 3


@pytest.mark.parametrize(("asked", "used"), [(10**9, 16_000), (2000, 2000), (-1, 100)])
def test_context_build_clamps_max_tokens(monkeypatch, asked, used):
    import mcp_server

    monkeypatch.setenv("MCP_DEFAULT_USER_ID", "test-user")
    seen = []
    monkeypatch.setattr("services.search.semantic_search", lambda **kw: [])
    monkeypatch.setattr("services.memory.retrieve_context", lambda **kw: [])
    monkeypatch.setattr(
        "services.context_budget.truncate_text",
        lambda text, max_tokens: seen.append(max_tokens) or text,
    )
    mcp_server.context_build(query="x", max_tokens=asked)
    assert seen == [used]


def test_manifest_declares_a_maximum_for_every_size_argument():
    """The manifest and the clamp share constants; a new tool must not skip both."""
    import mcp_server

    bounds = {
        (tool.name, arg): tool.input_schema["properties"][arg].get("maximum")
        for tool in mcp_server.MCP_TOOLS_FOR_MANIFEST
        for arg in ("limit", "max_tokens")
        if arg in tool.input_schema["properties"]
    }
    assert bounds == {
        ("memory.search", "limit"): 100,
        ("memory.get_recent", "limit"): 100,
        ("entity.search", "limit"): 100,
        ("context.build", "max_tokens"): 16_000,
        ("recall", "limit"): 100,
    }
