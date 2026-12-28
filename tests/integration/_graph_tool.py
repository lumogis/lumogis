# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Helpers for calling the graph service's ``POST /tools/query_graph`` from live tests.

The graph service has no by-name browse routes (LUM-960); ``query_graph`` is the
reader the live tests use, next to Core's ``/api/v1/kg/*``.
"""

from __future__ import annotations

import json
import os
import uuid


def graph_auth_headers() -> dict[str, str]:
    """Bearer when GRAPH_WEBHOOK_SECRET is set; else rely on KG_ALLOW_INSECURE_WEBHOOKS."""
    secret = os.environ.get("GRAPH_WEBHOOK_SECRET", "").strip()
    if secret:
        return {"Authorization": f"Bearer {secret}"}
    return {}


def graph_query_envelope(arguments: dict) -> dict:
    return {
        "contract_version": "1.0",
        "tool": "graph.query",
        "arguments": arguments,
        "meta": {"user": "default", "request_id": f"rc-{uuid.uuid4().hex[:8]}"},
    }


def query_graph(kg_client, *, mode: str, user_id: str, **args) -> dict:
    """POST ``/tools/query_graph`` and return the parsed ``output``.

    Raises ``AssertionError`` with the envelope when the call answers ``ok: false``.
    """
    # auth=None: ``kg_api`` signs every request with the member's Bearer (an httpx auth
    # flow), which would replace this header. /tools/* takes the webhook secret only, so
    # with the client's auth left on every call answered 401 (LUM-1087).
    r = kg_client.post(
        "/tools/query_graph",
        json=graph_query_envelope({"mode": mode, "user_id": user_id, **args}),
        headers=graph_auth_headers(),
        auth=None,
    )
    assert r.status_code == 200, f"/tools/query_graph returned {r.status_code}: {r.text[:300]}"
    body = r.json()
    assert body.get("ok") is True, f"query_graph not ok: {body}"
    output = body["output"]
    return json.loads(output) if isinstance(output, str) else output
