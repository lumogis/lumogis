# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd

"""Stdio MCP server façade forwarding tools, resources and instructions to Core HTTP."""

from __future__ import annotations

import asyncio
import contextlib
import sys
from typing import Any

import httpx
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.server.lowlevel import Server
from mcp.server.lowlevel.helper_types import ReadResourceContents
from mcp.server.stdio import stdio_server
from mcp.shared.exceptions import McpError
from mcp.types import METHOD_NOT_FOUND
from mcp.types import TextResourceContents
from pydantic import AnyUrl

from lumogis_mcp.config import BridgeConfig


def _upstream_headers(config: BridgeConfig) -> dict[str, str]:
    if config.token is None:
        return {}
    return {"Authorization": f"Bearer {config.token}"}


def _stderr(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def _leaf_exception(exc: BaseException) -> BaseException:
    """Return the first non-group exception inside ``exc``.

    ``streamablehttp_client`` runs its requests in an anyio task group, so an
    upstream 401 or refused connection arrives wrapped in an ``ExceptionGroup``.
    Unwrap it, or every failure reports as a bare "transport error".
    """
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def _report_upstream_error(config: BridgeConfig, exc: BaseException) -> None:
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status == 401:
            _stderr(
                "MCP token rejected — mint a new lmcp_… token "
                "(Lumogis Web → Settings → Connected AI apps)"
            )
        elif status == 403:
            _stderr(
                "Unexpected Origin rejection — bridge must not send Origin; "
                "check proxy/httpx defaults"
            )
        else:
            _stderr(f"Lumogis Core HTTP error {status}")
    elif isinstance(exc, McpError) and exc.error.message == "Session terminated":
        # The MCP client turns a 404 into this error; Core answers 404 while
        # connected AI apps are switched off.
        _stderr(
            f"Lumogis Core answered 404 at {config.url}. Connected AI apps are switched off "
            "on this Lumogis unless LUMOGIS_MCP_ENABLED=true is set in its .env "
            "(then run: docker compose up -d)."
        )
    elif isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, OSError)):
        _stderr(
            f"Lumogis Core is not reachable at {config.url}. "
            "Start with: docker compose up -d"
        )
    else:
        _stderr(f"Lumogis Core transport error: {exc.__class__.__name__}")


async def run_stdio_proxy(config: BridgeConfig) -> None:
    """Run the stdio MCP bridge until stdin closes or the process is interrupted."""
    server = Server("lumogis-mcp")
    state: dict[str, Any] = {"session": None, "instructions": None}

    @server.list_tools()
    async def handle_list_tools():
        session: ClientSession | None = state["session"]
        if session is None:
            raise RuntimeError("Lumogis Core is not connected — retry shortly")
        return await session.list_tools()

    @server.call_tool()
    async def handle_call_tool(name: str, arguments: dict | None = None):
        session: ClientSession | None = state["session"]
        if session is None:
            raise RuntimeError("Lumogis Core is not connected — retry shortly")
        return await session.call_tool(name, arguments or {})

    @server.list_resources()
    async def handle_list_resources():
        session: ClientSession | None = state["session"]
        if session is None:
            raise RuntimeError("Lumogis Core is not connected — retry shortly")
        try:
            return (await session.list_resources()).resources
        except McpError as exc:
            if exc.error.code != METHOD_NOT_FOUND:
                raise
            return []  # a Core without resources

    @server.read_resource()
    async def handle_read_resource(uri: AnyUrl):
        session: ClientSession | None = state["session"]
        if session is None:
            raise RuntimeError("Lumogis Core is not connected — retry shortly")
        result = await session.read_resource(uri)
        return [
            ReadResourceContents(content=item.text, mime_type=item.mimeType)
            for item in result.contents
            if isinstance(item, TextResourceContents)
        ]

    async def maintain_upstream(shutdown: asyncio.Event) -> None:
        backoff = 0.1
        while not shutdown.is_set():
            headers = _upstream_headers(config)
            try:
                async with streamablehttp_client(config.url, headers=headers) as (
                    read,
                    write,
                    _get_session_id,
                ):
                    async with ClientSession(read, write) as session:
                        upstream = await session.initialize()
                        # Before ``session``: the connect wait below reads both.
                        state["instructions"] = upstream.instructions
                        state["session"] = session
                        backoff = 0.1
                        await shutdown.wait()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                state["session"] = None
                _report_upstream_error(config, _leaf_exception(exc))
            if shutdown.is_set():
                break
            await asyncio.sleep(min(backoff, 2.0))
            backoff = min(backoff * 2, 2.0)

    shutdown = asyncio.Event()
    upstream_task = asyncio.create_task(maintain_upstream(shutdown))

    try:
        for _ in range(200):
            if state["session"] is not None:
                break
            await asyncio.sleep(0.05)
        else:
            raise ConnectionRefusedError(
                f"Lumogis Core is not reachable at {config.url}. "
                "Start with: docker compose up -d"
            )

        # Built only now: Core's instructions are known after the first connect.
        server.instructions = state["instructions"]
        init_options = server.create_initialization_options()
        async with stdio_server() as (stdio_read, stdio_write):
            await server.run(stdio_read, stdio_write, init_options)
    finally:
        shutdown.set()
        upstream_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await upstream_task
