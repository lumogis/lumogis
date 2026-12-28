# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Live Postgres: MCP writes through a client session, joined and in parallel (LUM-973).

The real tools, services and store. Only the model's extraction, the embedder and
the vector store are fakes. A fake store cannot show that the name lookup finds an
entry by its other name, or what two writes at once leave behind.
"""

from __future__ import annotations

import asyncio
import time

import anyio
import mcp_server
import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from tests.integration._kg_live import live_pg  # noqa: F401 - fixture
from tests.integration._kg_live import world  # noqa: F401 - fixture

from services import mcp_write


@pytest.fixture
def alice(world, monkeypatch):  # noqa: F811
    monkeypatch.setenv("MCP_DEFAULT_USER_ID", world["alice"])
    import hooks

    monkeypatch.setattr(hooks, "fire_background", lambda ev, **kw: None)
    # The model call is what keeps a write open for seconds.
    monkeypatch.setattr(mcp_write, "extract_entities", lambda *a, **k: time.sleep(0.3) or [])
    yield world["ms"], world["alice"]
    for table in ("entity_relations", "memories"):
        world["ms"].execute(f"DELETE FROM {table} WHERE user_id = %s", (world["alice"],))  # noqa: S608


def _calls(*calls):
    async def run():
        server = mcp_server.build_fastmcp()
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            results = [None] * len(calls)

            async def one(i, name, args):
                results[i] = await client.call_tool(name, args)

            async with anyio.create_task_group() as group:
                for i, call in enumerate(calls):
                    group.start_soon(one, i, *call)
            return results

    return asyncio.run(run())


def _add(name, **extra):
    return ("add_entity", {"name": name, "entity_type": "PERSON", **extra})


def test_add_entity_joins_by_name_and_by_other_name(alice):
    (new,) = _calls(_add("Ada Lovelace", aliases=["Countess"]))
    (by_name,) = _calls(_add("ada lovelace"))
    (by_other,) = _calls(_add("countess"))

    assert new.structuredContent["joined_existing"] is False
    for reply in (by_name, by_other):
        assert reply.structuredContent["joined_existing"] is True
        assert reply.structuredContent["name"] == "Ada Lovelace"
        assert reply.structuredContent["entity_id"] == new.structuredContent["entity_id"]


def test_two_add_entity_calls_at_once_leave_one_entry(alice, monkeypatch):
    ms, uid = alice
    real = ms.fetch_one

    def slow_lookup(query, params=None):
        row = real(query, params)
        if row is None:
            time.sleep(0.3)  # between lookup and insert
        return row

    monkeypatch.setattr(ms, "fetch_one", slow_lookup)

    results = _calls(_add("Grace Hopper"), _add("Grace Hopper"))

    assert not any(r.isError for r in results), [r.content[0].text for r in results]
    rows = ms.fetch_all("SELECT entity_id FROM entities WHERE user_id = %s", (uid,))
    assert len(rows) == 1


def test_two_corrections_at_once_leave_one_current(alice):
    ms, uid = alice
    (added,) = _calls(("add_memory", {"content": "the meeting is Monday"}))
    args = {
        "memory_id": added.structuredContent["memory_id"],
        "content": "the meeting is Tuesday",
    }

    results = _calls(("update_observation", args), ("update_observation", args))

    assert sorted(r.isError for r in results) == [False, True]
    rows = ms.fetch_all(
        "SELECT id FROM memories WHERE user_id = %s AND valid_until IS NULL", (uid,)
    )
    assert len(rows) == 1
