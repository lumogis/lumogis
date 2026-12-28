# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""How the MCP tools fail, run off the event loop, keep callers apart and check hosts."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from datetime import datetime
from datetime import timezone
from unittest.mock import Mock

import anyio
import mcp_server
import psycopg2
import pytest
from fastapi.testclient import TestClient
from mcp.shared.memory import create_connected_server_and_client_session
from models.recall import RecalledMemory
from pydantic import BaseModel
from services.mcp_tool_runner import ToolRunner
from tests.test_mcp_write_e2e import _post

import config
from services import mcp_write
from services import recall as recall_service

SECRET = "host postgres:5432 SELECT secret_column FROM entities"
MAY_BE_SAVED = "part of it may be saved"


def _calls(*calls):
    """Send ``(tool, args)`` calls at once through one client session."""

    async def run():
        server = mcp_server.build_fastmcp()
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            results = [None] * len(calls)

            async def one(i, name, args):
                results[i] = await client.call_tool(name, args)

            async with anyio.create_task_group() as group:
                for i, (name, args) in enumerate(calls):
                    group.start_soon(one, i, name, args)
            return results

    return asyncio.run(run())


def _call(name, args):
    return _calls((name, args))[0]


def _error(name, args) -> str:
    result = _call(name, args)
    assert result.isError, result.content[0].text
    return result.content[0].text


def _untouched(monkeypatch, *names):
    spies = []
    for name in names:
        spies.append(Mock())
        monkeypatch.setattr(mcp_write, name, spies[-1])
    return spies


@pytest.fixture(autouse=True)
def _member(monkeypatch):
    monkeypatch.setenv("MCP_DEFAULT_USER_ID", "u1")


# ── errors the model can act on ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "name,args,expected",
    [
        (
            "add_memory",
            {"content": "x", "bank": "work"},
            ["bank: 'work' is not a bank. Use coding, default or personal."],
        ),
        (
            "add_entity",
            {"name": "Ada", "entity_type": "ROBOT"},
            ["entity_type: 'ROBOT' is not an entity type.", "CONCEPT", "PERSON"],
        ),
        (
            "add_relation",
            {"src": "a", "dst": "b", "relation_type": "LIKES"},
            ["relation_type: 'LIKES' is not a relation type.", "PART_OF"],
        ),
        ("add_entity", {"name": "  ", "entity_type": "PERSON"}, ["name: name must not be blank"]),
        (
            "add_relation",
            {"src": "  ", "dst": " ", "relation_type": "PART_OF"},
            ["src: src must not be blank", "dst: dst must not be blank"],
        ),
        ("add_memory", {"content": "x" * 9000}, ["content:", "at most 8000"]),
        (
            "add_memory",
            {"content": "x", "bank": "b" * 500},
            ["is not a bank", "'" + "b" * 80 + "...'"],
        ),
    ],
)
def test_bad_input_names_the_field_and_the_valid_values(monkeypatch, name, args, expected):
    spies = _untouched(monkeypatch, "add_memory", "add_entity", "add_relation")

    text = _error(name, args)

    for part in expected:
        assert part in text
    assert "errors.pydantic.dev" not in text and "[type=" not in text
    assert "b" * 81 not in text
    assert not any(spy.called for spy in spies)


@pytest.mark.parametrize("bank", ["coding", "not-a-bank"])
def test_missing_scope_is_said_before_anything_else(monkeypatch, bank):
    (spy,) = _untouched(monkeypatch, "add_memory")
    token = mcp_server._set_current_mcp_scopes(["mcp:read"])
    try:
        text = _error("add_memory", {"content": "x", "bank": bank})
    finally:
        mcp_server._reset_current_mcp_scopes(token)

    assert "mcp:write" in text and "bank" not in text
    assert not spy.called


def _memory_row(**over):
    row = {
        "id": "m1",
        "user_id": "u1",
        "bank": "coding",
        "content": "old",
        "tags": [],
        "metadata": {},
        "valid_from": datetime.now(timezone.utc),
        "valid_until": None,
        "created_at": datetime.now(timezone.utc),
    }
    return {**row, **over}


@pytest.mark.parametrize(
    "row,name,args,expected",
    [
        (None, "forget", {"memory_id": "m1"}, "memory not found"),
        (None, "update_observation", {"memory_id": "m1", "content": "n"}, "memory not found"),
        (
            _memory_row(valid_until=datetime.now(timezone.utc)),
            "update_observation",
            {"memory_id": "m1", "content": "n"},
            "already-superseded memory; update the current one",
        ),
        (
            _memory_row(),
            "update_observation",
            {"memory_id": "m1", "content": "n", "metadata": {"k": "v" * 4070}},
            "exceeds 4096-byte limit",
        ),
    ],
    ids=["forget-missing", "update-missing", "superseded", "metadata"],
)
def test_memory_errors_reach_the_model(monkeypatch, row, name, args, expected):
    ms = Mock()
    ms.fetch_one.return_value = row
    monkeypatch.setattr(config, "get_metadata_store", lambda: ms)

    assert expected in _error(name, args)


@pytest.mark.parametrize(
    "args,expected",
    [
        ({"bank": "work"}, ["bank: 'work' is not a bank", "coding, default, personal", "*"]),
        ({"as_of": "last week"}, ["as_of: 'last week'", "ISO 8601"]),
        ({"retrieval_strategies": ["magic"]}, ["semantic, bm25, graph, temporal"]),
    ],
)
def test_recall_refuses_what_the_service_would_answer_empty(monkeypatch, args, expected):
    service = Mock(return_value=[])
    monkeypatch.setattr("services.recall.recall", service)

    text = _error("recall", {"query": "x", **args})

    for part in expected:
        assert part in text
    assert not service.called


@pytest.mark.parametrize("args", [{"bank": "*"}, {"retrieval_strategies": ["bm25", "magic"]}, {}])
def test_recall_accepts_all_banks_and_partly_known_strategies(monkeypatch, args):
    monkeypatch.setattr("services.recall.recall", lambda **k: [])

    assert not _call("recall", {"query": "x", **args}).isError


def test_connection_without_a_member_says_how_to_get_one(monkeypatch):
    monkeypatch.delenv("MCP_DEFAULT_USER_ID")
    spies = _untouched(monkeypatch, "add_memory")

    for name, args in (("memory.get_recent", {}), ("add_memory", {"content": "x"})):
        assert "Create a token in Lumogis" in _error(name, args)
    # The tool's own order holds: its input is checked before the member.
    assert "is not a bank" in _error("add_memory", {"content": "x", "bank": "work"})
    assert not spies[0].called


# ── errors the model must not see ────────────────────────────────────────────


def _broken(*a, **k):
    raise RuntimeError(SECRET)


def test_unexpected_read_error_hides_internals_and_logs_them(monkeypatch, caplog):
    # The embedder raises through memory.search: retrieve_context does not catch it.
    monkeypatch.setattr(config, "get_embedder", lambda: Mock(embed=_broken))

    with caplog.at_level(logging.DEBUG):
        text = _error("memory.search", {"query": "private words"})

    assert "Lumogis could not finish this. Try again" in text
    assert SECRET not in text and MAY_BE_SAVED not in text
    assert SECRET in caplog.text and "memory_search" in caplog.text
    assert "private words" not in caplog.text


def test_unexpected_write_error_says_part_may_be_saved(monkeypatch, caplog):
    ms = Mock()
    ms.fetch_one.side_effect = _broken
    monkeypatch.setattr(config, "get_metadata_store", lambda: ms)

    with caplog.at_level(logging.DEBUG):
        text = _error("add_relation", {"src": "Zelda", "dst": "b", "relation_type": "PART_OF"})

    assert MAY_BE_SAVED in text and SECRET not in text
    assert "recall or entity.lookup" in text
    assert SECRET in caplog.text and "Zelda" not in caplog.text


def _invalid_inside(**kwargs):
    RecalledMemory(id="PRIVATE-CONTENT")


def _invalid_cause(**kwargs):
    try:
        _invalid_inside()
    except ValueError as exc:
        raise RuntimeError("could not build the result") from exc


@pytest.mark.parametrize("service", [_invalid_inside, _invalid_cause], ids=["direct", "cause"])
def test_validation_error_inside_a_service_is_unexpected(monkeypatch, caplog, service):
    monkeypatch.setattr("services.recall.recall", service)

    with caplog.at_level(logging.DEBUG):
        text = _error("recall", {"query": "x"})

    assert "Lumogis could not finish this" in text
    for leak in ("PRIVATE-CONTENT", "input_value", "errors.pydantic.dev", "valid_from"):
        assert leak not in text
    assert "PRIVATE-CONTENT" not in caplog.text and "input_value" not in caplog.text
    assert "RecalledMemory did not validate" in caplog.text
    assert "in _invalid_inside" in caplog.text and __file__ in caplog.text


class _QuotingDbError(psycopg2.errors.InvalidTextRepresentation):
    pgcode = "22P02"  # only the server can set it on the base class


def _db_inside(**kwargs):
    raise _QuotingDbError("invalid input syntax\nLINE 1: ... 'PRIVATE-CONTENT'")


def _db_cause(**kwargs):
    try:
        _db_inside()
    except psycopg2.Error as exc:
        raise RuntimeError(f"could not read: {exc}") from exc


@pytest.mark.parametrize("service", [_db_inside, _db_cause], ids=["direct", "cause"])
def test_database_error_text_is_not_logged(monkeypatch, caplog, service):
    monkeypatch.setattr("services.recall.recall", service)

    with caplog.at_level(logging.DEBUG):
        text = _error("recall", {"query": "x"})

    assert "PRIVATE-CONTENT" not in text and "PRIVATE-CONTENT" not in caplog.text
    assert "_QuotingDbError, pgcode 22P02" in caplog.text
    assert "in _db_inside" in caplog.text and __file__ in caplog.text


@pytest.mark.parametrize(
    "name,args,target,out,writes",
    [
        (
            "entity.lookup",
            {"name": "Ada"},
            "services.entities.lookup_by_name",
            {"name": ["PRIVATE-CONTENT"]},
            False,
        ),
        (
            "add_memory",
            {"content": "x"},
            "services.mcp_write.add_memory",
            {"memory_id": ["PRIVATE-CONTENT"]},
            True,
        ),
    ],
    ids=["read", "write"],
)
def test_result_that_does_not_fit_is_unexpected(
    monkeypatch, caplog, name, args, target, out, writes
):
    monkeypatch.setattr(target, lambda **k: out)

    with caplog.at_level(logging.DEBUG):
        text = _error(name, args)

    assert (MAY_BE_SAVED in text) is writes
    for leak in ("PRIVATE-CONTENT", "input_value", "errors.pydantic.dev"):
        assert leak not in text and leak not in caplog.text
    assert "did not validate" in caplog.text


# ── threads and callers ──────────────────────────────────────────────────────


def _tokens(monkeypatch, *members):
    """A fake token store; returns one bearer per ``(user_id, scopes)``."""
    from tests.test_mcp_tokens_routes import _RoutesFakeStore

    from services import mcp_tokens

    store = _RoutesFakeStore()
    monkeypatch.setitem(config._instances, "metadata_store", store)
    monkeypatch.setattr(config, "get_metadata_store", lambda: store)
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    mcp_tokens._LAST_STAMP_CACHE.clear()
    return [mcp_tokens.mint(user, user, scopes=scopes)[1] for user, scopes in members]


def _tool_call(client, bearer, name, args, host="localhost:8000", **headers):
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": args},
    }
    return _post(client, payload, {"Authorization": f"Bearer {bearer}", "Host": host, **headers})


def test_slow_tool_does_not_block_core(monkeypatch):
    import main

    entered, release = threading.Event(), threading.Event()
    finished = []

    def slow(**kwargs):
        entered.set()
        release.wait(5)
        finished.append(1)
        return {"memory_id": "m", "entity_ids": [], "relation_ids": [], "entities_skipped": False}

    monkeypatch.setattr(mcp_write, "add_memory", slow)
    (bearer,) = _tokens(monkeypatch, ("u1", ["mcp:read", "mcp:write"]))

    with TestClient(main.app) as client, ThreadPoolExecutor(1) as pool:
        client.get("/healthz")
        call = pool.submit(_tool_call, client, bearer, "add_memory", {"content": "x"})
        assert entered.wait(5)
        started = time.monotonic()
        assert client.get("/healthz").status_code == 200
        elapsed, still_running = time.monotonic() - started, not finished
        release.set()
        assert call.result().status_code == 200
    assert still_running and elapsed < 0.2


def test_parallel_calls_keep_their_caller(monkeypatch):
    import main

    def seen(user_id):
        time.sleep(0.02)
        return user_id

    monkeypatch.setattr(
        mcp_write,
        "add_memory",
        lambda **k: {
            "memory_id": seen(k["user_id"]),
            "entity_ids": [],
            "relation_ids": [],
            "entities_skipped": False,
        },
    )
    monkeypatch.setattr(
        "services.entities.search_by_name",
        lambda **k: [
            {
                "name": seen(k["user_id"]),
                "entity_type": "PERSON",
                "mention_count": 1,
                "scope": "personal",
            }
        ],
    )
    writer, reader = _tokens(
        monkeypatch, ("writer", ["mcp:read", "mcp:write"]), ("reader", ["mcp:read"])
    )
    jobs = [
        (bearer, who, name, args)
        for _ in range(5)
        for bearer, who in ((writer, "writer"), (reader, "reader"))
        for name, args in (("add_memory", {"content": "x"}), ("entity.search", {"query": "a"}))
    ]

    with TestClient(main.app) as client, ThreadPoolExecutor(20) as pool:
        replies = list(pool.map(lambda j: _tool_call(client, j[0], j[2], j[3]).json(), jobs))

    assert len(jobs) == 20
    for (_, who, name, _), reply in zip(jobs, replies):
        result = reply["result"]
        if who == "reader" and name == "add_memory":
            assert result["isError"] and "mcp:write" in result["content"][0]["text"]
        elif name == "add_memory":
            assert result["structuredContent"]["memory_id"] == who
        else:
            assert result["structuredContent"]["entities"][0]["name"] == who


class _Out(BaseModel):
    value: str


def _runner():
    who: ContextVar[str] = ContextVar("who", default="a")
    return ToolRunner(member=who.get), who


def test_read_answers_while_all_write_slots_are_busy():
    release = threading.Event()
    running = []

    def write() -> dict:
        running.append(1)
        release.wait(5)
        return {"value": "w"}

    def read() -> dict:
        return {"value": "r"}

    async def main():
        runner, who = _runner()
        slow = runner.wrap(write, result=_Out, writes=True)
        async with anyio.create_task_group() as group:
            for member in "abc":
                who.set(member)
                group.start_soon(slow)
            await anyio.sleep(0.2)
            assert len(running) == 2  # the third member waits for a write slot
            with anyio.fail_after(1):
                out = await runner.wrap(read, result=_Out, writes=False)()
            assert len(running) == 2
            release.set()
        return out

    assert asyncio.run(main()) == {"value": "r"}


def test_writes_of_two_members_do_not_wait_for_each_other():
    release = threading.Event()

    def write(block: bool) -> dict:
        if block:
            release.wait(5)
        return {"value": "done"}

    async def main():
        runner, who = _runner()
        run = runner.wrap(write, result=_Out, writes=True)
        async with anyio.create_task_group() as group:
            who.set("a")
            group.start_soon(lambda: run(block=True))
            await anyio.sleep(0.1)
            who.set("b")
            with anyio.fail_after(1):
                await run(block=False)
            release.set()

    asyncio.run(main())


def test_cancelled_write_keeps_the_lock_until_it_has_ended():
    release = threading.Event()
    order = []

    def write(tag: str) -> dict:
        order.append(f"start {tag}")
        if tag == "first":
            release.wait(5)
        order.append(f"end {tag}")
        return {"value": tag}

    async def main():
        runner, _ = _runner()
        run = runner.wrap(write, result=_Out, writes=True)
        async with anyio.create_task_group() as group:
            scope = anyio.CancelScope()

            async def first():
                with scope:
                    await run(tag="first")

            group.start_soon(first)
            await anyio.sleep(0.1)
            scope.cancel()  # the client went away
            group.start_soon(lambda: run(tag="second"))
            await anyio.sleep(0.2)
            assert order == ["start first"]
            release.set()

    asyncio.run(main())
    assert order == ["start first", "end first", "start second", "end second"]


class _Memories:
    """The SQL ``services.memories`` runs, over a dict."""

    def __init__(self):
        self.rows = {"m1": _memory_row()}

    def fetch_one(self, query, params=None):
        row = self.rows.get(params[0])
        return dict(row) if row else None

    def execute(self, query, params=None):
        if query.startswith("INSERT INTO memories"):
            self.rows[params[0]] = _memory_row(id=params[0], content=params[3])
        elif query.startswith("UPDATE memories"):
            self.rows[params[0]]["valid_until"] = datetime.now(timezone.utc)


def test_two_corrections_of_one_memory_leave_one_current(monkeypatch):
    ms = _Memories()
    monkeypatch.setattr(config, "get_metadata_store", lambda: ms)
    monkeypatch.setattr(config, "get_vector_store", lambda: Mock())
    monkeypatch.setattr(config, "get_embedder", lambda: Mock(embed=lambda t: [0.1]))
    # The model call is what keeps a correction open for seconds.
    monkeypatch.setattr(mcp_write, "extract_entities", lambda *a, **k: time.sleep(0.2) or [])
    edges = mcp_write.entity_edges
    monkeypatch.setattr(edges, "fetch_active_edges_for_memory", lambda *a, **k: [])
    monkeypatch.setattr(edges, "archive_edges_for_memory", lambda *a, **k: None)
    monkeypatch.setattr(edges, "purge_graph_projections_for_edges", lambda *a, **k: None)
    args = {"memory_id": "m1", "content": "corrected"}

    results = _calls(("update_observation", args), ("update_observation", args))

    assert sorted(r.isError for r in results) == [False, True]
    assert len([r for r in ms.rows.values() if r["valid_until"] is None]) == 1


def test_two_add_entity_calls_leave_one_entry(monkeypatch):
    from tests.test_mcp_results import _Entries

    class _SlowLookup(_Entries):
        def fetch_one(self, query, params=None):
            row = super().fetch_one(query, params)
            if row is None:
                time.sleep(0.2)  # between lookup and insert
            return row

    ms = _SlowLookup()
    monkeypatch.setattr(config, "get_metadata_store", lambda: ms)
    monkeypatch.setattr(config, "get_embedder", lambda: Mock(embed=lambda t: [0.1]))
    monkeypatch.setattr(config, "get_vector_store", lambda: Mock())
    monkeypatch.setattr("services.entities.hooks.fire_background", Mock())
    monkeypatch.setattr("services.entities.entity_constraints.run_batch_constraints", lambda *a: 0)
    args = {"name": f"Ada {uuid.uuid4().hex[:4]}", "entity_type": "PERSON"}

    first, second = _calls(("add_entity", args), ("add_entity", args))

    assert len(ms.entries) == 1
    assert sorted(r.structuredContent["joined_existing"] for r in (first, second)) == [
        False,
        True,
    ]


def test_parallel_recalls_load_the_reranker_once(monkeypatch):
    loads, active, overlaps = [], [], []

    class _Reranker:
        def __init__(self, model_name):
            loads.append(model_name)
            time.sleep(0.2)

        def rerank(self, query, candidates, limit):
            active.append(1)
            overlaps.append(len(active) > 1)
            time.sleep(0.05)
            active.pop()
            return candidates

    monkeypatch.setattr("adapters.bge_reranker.BGEReranker", _Reranker)
    monkeypatch.delenv("RECALL_RERANKER_BACKEND", raising=False)
    monkeypatch.delitem(config._instances, "recall_reranker", raising=False)
    row = {"id": "m1", "content": "c", "bank": "coding", "valid_from": datetime.now(timezone.utc)}
    ms = Mock()
    ms.fetch_all.side_effect = lambda query, params: [] if "evidence_id" in query else [row]

    def one(_):
        return recall_service.recall(
            user_id="u1",
            query="q",
            retrieval_strategies=["temporal"],
            ms=ms,
            embedder=Mock(),
            vs=Mock(),
        )

    try:
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(one, range(4)))
    finally:
        config._instances.pop("recall_reranker", None)

    assert [r[0].id for r in results] == ["m1"] * 4
    assert len(loads) == 1 and not any(overlaps)


# ── hosts ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "host,status",
    [
        ("localhost", 200),
        ("localhost:8000", 200),
        ("127.0.0.1", 200),
        ("[::1]:8000", 200),
        ("192.168.1.5:8000", 421),
        ("lumogis.home", 421),
        ("localhost.evil.example", 421),
    ],
)
def test_mcp_answers_loopback_hosts_only(monkeypatch, host, status):
    import main

    (bearer,) = _tokens(monkeypatch, ("u1", ["mcp:read"]))
    monkeypatch.setattr("services.entities.search_by_name", lambda **k: [])
    with TestClient(main.app) as client:
        reply = _tool_call(client, bearer, "entity.search", {"query": "a"}, host=host)
    assert reply.status_code == status, reply.text


@pytest.mark.parametrize(
    "origin,status", [("http://localhost", 200), ("https://evil.example", 403)]
)
def test_mcp_origin_check(monkeypatch, origin, status):
    import main

    (bearer,) = _tokens(monkeypatch, ("u1", ["mcp:read"]))
    monkeypatch.setattr("services.entities.search_by_name", lambda **k: [])
    with TestClient(main.app) as client:
        reply = _tool_call(
            client, bearer, "entity.search", {"query": "a"}, host="localhost", Origin=origin
        )
    assert reply.status_code == status, reply.text
