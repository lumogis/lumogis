# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd

"""Unit tests for proxy forwarding (mocked upstream)."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import patch

import httpx
import pytest
from mcp import types
from mcp.client.session import ClientSession as RealClientSession
from mcp.shared.exceptions import McpError
from mcp.shared.memory import create_client_server_memory_streams
from mcp.types import CallToolResult
from mcp.types import ListToolsResult
from mcp.types import TextContent
from mcp.types import Tool

from lumogis_mcp.config import BridgeConfig
from lumogis_mcp.proxy import _leaf_exception
from lumogis_mcp.proxy import _report_upstream_error
from lumogis_mcp.proxy import _upstream_headers
from lumogis_mcp.proxy import run_stdio_proxy


@pytest.fixture
def bridge_config():
    return BridgeConfig(url="http://127.0.0.1:8000/mcp/", token="lmcp_secret")


@pytest.mark.asyncio
async def test_proxy_list_tools_delegates(bridge_config):
    upstream_result = ListToolsResult(tools=[Tool(name="recall", description="d", inputSchema={})])
    mock_session = AsyncMock()
    mock_session.list_tools.return_value = upstream_result
    mock_session.initialize = AsyncMock()

    server_handlers: dict = {}

    class FakeServer:
        def __init__(self, name):
            self.name = name

        def list_tools(self):
            def deco(fn):
                server_handlers["list_tools"] = fn
                return fn

            return deco

        def call_tool(self, **kwargs):
            def deco(fn):
                server_handlers["call_tool"] = fn
                return fn

            return deco

        def list_resources(self):
            return lambda fn: fn

        def read_resource(self):
            return lambda fn: fn

        def create_initialization_options(self):
            return MagicMock()

        async def run(self, *args, **kwargs):
            return None

    shutdown = __import__("asyncio").Event()
    shutdown.set()

    with (
        patch("lumogis_mcp.proxy.Server", FakeServer),
        patch("lumogis_mcp.proxy.stdio_server") as mock_stdio,
        patch("lumogis_mcp.proxy.streamablehttp_client") as mock_http,
        patch("lumogis_mcp.proxy.ClientSession") as mock_cs,
    ):
        mock_stdio.return_value.__aenter__ = AsyncMock(return_value=(MagicMock(), MagicMock()))
        mock_stdio.return_value.__aexit__ = AsyncMock(return_value=False)
        mock_http.return_value.__aenter__ = AsyncMock(return_value=(MagicMock(), MagicMock(), lambda: None))
        mock_http.return_value.__aexit__ = AsyncMock(return_value=False)
        mock_cs.return_value.__aenter__ = AsyncMock(return_value=mock_session)
        mock_cs.return_value.__aexit__ = AsyncMock(return_value=False)

        task = __import__("asyncio").create_task(run_stdio_proxy(bridge_config))
        for _ in range(50):
            if "list_tools" in server_handlers:
                break
            await __import__("asyncio").sleep(0.02)
        assert "list_tools" in server_handlers
        result = await server_handlers["list_tools"]()
        assert result == upstream_result
        mock_session.list_tools.assert_awaited_once()
        task.cancel()
        with pytest.raises(__import__("asyncio").CancelledError):
            await task


@pytest.mark.asyncio
async def test_proxy_call_tool_delegates(bridge_config):
    structured = {"memories": [{"id": "m1"}]}
    upstream_result = CallToolResult(
        content=[TextContent(type="text", text="ok")],
        structuredContent=structured,
        isError=False,
    )
    mock_session = AsyncMock()
    mock_session.list_tools.return_value = ListToolsResult(tools=[])
    mock_session.call_tool.return_value = upstream_result
    mock_session.initialize = AsyncMock()

    server_handlers: dict = {}

    class FakeServer:
        def __init__(self, name):
            self.name = name

        def list_tools(self):
            def deco(fn):
                server_handlers["list_tools"] = fn
                return fn

            return deco

        def call_tool(self, **kwargs):
            def deco(fn):
                server_handlers["call_tool"] = fn
                return fn

            return deco

        def list_resources(self):
            return lambda fn: fn

        def read_resource(self):
            return lambda fn: fn

        def create_initialization_options(self):
            return MagicMock()

        async def run(self, *args, **kwargs):
            return None

    with (
        patch("lumogis_mcp.proxy.Server", FakeServer),
        patch("lumogis_mcp.proxy.stdio_server") as mock_stdio,
        patch("lumogis_mcp.proxy.streamablehttp_client") as mock_http,
        patch("lumogis_mcp.proxy.ClientSession") as mock_cs,
    ):
        mock_stdio.return_value.__aenter__ = AsyncMock(return_value=(MagicMock(), MagicMock()))
        mock_stdio.return_value.__aexit__ = AsyncMock(return_value=False)
        mock_http.return_value.__aenter__ = AsyncMock(return_value=(MagicMock(), MagicMock(), lambda: None))
        mock_http.return_value.__aexit__ = AsyncMock(return_value=False)
        mock_cs.return_value.__aenter__ = AsyncMock(return_value=mock_session)
        mock_cs.return_value.__aexit__ = AsyncMock(return_value=False)

        task = __import__("asyncio").create_task(run_stdio_proxy(bridge_config))
        for _ in range(50):
            if "call_tool" in server_handlers:
                break
            await __import__("asyncio").sleep(0.02)
        result = await server_handlers["call_tool"]("recall", {"query": "x"})
        assert result.structuredContent == structured
        mock_session.call_tool.assert_awaited_once_with("recall", {"query": "x"})
        task.cancel()
        with pytest.raises(__import__("asyncio").CancelledError):
            await task


def test_upstream_headers_omits_token_when_none():
    assert _upstream_headers(BridgeConfig(url="http://127.0.0.1:8000/mcp/", token=None)) == {}


def test_upstream_headers_includes_bearer():
    headers = _upstream_headers(BridgeConfig(url="http://127.0.0.1:8000/mcp/", token="lmcp_x"))
    assert headers == {"Authorization": "Bearer lmcp_x"}
    assert "Origin" not in headers


def test_main_connection_refused(monkeypatch):
    from lumogis_mcp import __main__ as entry

    monkeypatch.setenv("LUMOGIS_MCP_URL", "http://127.0.0.1:1/mcp/")
    monkeypatch.setenv("LUMOGIS_MCP_TOKEN", "t")

    with patch("lumogis_mcp.__main__.asyncio.run", side_effect=ConnectionRefusedError("nope")):
        with pytest.raises(SystemExit) as exc:
            entry.main()
        assert exc.value.code == 1


@pytest.mark.parametrize(
    ("status", "expected"),
    [(401, "MCP token rejected"), (403, "Unexpected Origin rejection"), (500, "HTTP error 500")],
)
def test_upstream_status_error_reported_through_exception_group(
    bridge_config, capsys, status, expected
):
    """streamablehttp_client raises upstream errors inside an anyio ExceptionGroup (LUM-904)."""
    request = httpx.Request("POST", bridge_config.url)
    response = httpx.Response(status, request=request)
    err = httpx.HTTPStatusError("upstream", request=request, response=response)
    wrapped = ExceptionGroup("unhandled errors in a TaskGroup", [ExceptionGroup("inner", [err])])

    _report_upstream_error(bridge_config, _leaf_exception(wrapped))

    assert expected in capsys.readouterr().err


def test_upstream_connect_error_reported_through_exception_group(bridge_config, capsys):
    wrapped = ExceptionGroup("tg", [httpx.ConnectError("refused")])

    _report_upstream_error(bridge_config, _leaf_exception(wrapped))

    assert "not reachable at http://127.0.0.1:8000/mcp/" in capsys.readouterr().err


class _SwitchedOffCore(BaseHTTPRequestHandler):
    """What Core does on ``/mcp/`` while connected AI apps are switched off."""

    def do_POST(self):  # noqa: N802 - http.server's name
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.send_response(404)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"error": "Connected AI apps are switched off on this Lumogis."}')

    def log_message(self, *_args):
        pass


async def test_switched_off_core_is_named_on_stderr(capsys):
    """Through the real MCP client, which raises no HTTP error for a 404 (LUM-1192)."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SwitchedOffCore)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    config = BridgeConfig(url=f"http://127.0.0.1:{server.server_port}/mcp/", token="lmcp_x")
    task = asyncio.create_task(run_stdio_proxy(config))
    err = ""
    try:
        for _ in range(200):
            err += capsys.readouterr().err
            if "switched off" in err:
                break
            await asyncio.sleep(0.02)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        server.shutdown()
        server.server_close()
    assert "Connected AI apps are switched off" in err
    assert "LUMOGIS_MCP_ENABLED=true" in err


@asynccontextmanager
async def _client_through_bridge(bridge_config, upstream_session):
    """A real MCP client session talking to the real bridge; only the upstream is faked."""
    with (
        patch("lumogis_mcp.proxy.streamablehttp_client") as mock_http,
        patch("lumogis_mcp.proxy.ClientSession") as mock_cs,
        patch("lumogis_mcp.proxy.stdio_server") as mock_stdio,
    ):
        mock_http.return_value.__aenter__ = AsyncMock(return_value=(None, None, None))
        mock_http.return_value.__aexit__ = AsyncMock(return_value=False)
        mock_cs.return_value.__aenter__ = AsyncMock(return_value=upstream_session)
        mock_cs.return_value.__aexit__ = AsyncMock(return_value=False)
        async with create_client_server_memory_streams() as (client_streams, server_streams):
            mock_stdio.return_value.__aenter__ = AsyncMock(return_value=server_streams)
            mock_stdio.return_value.__aexit__ = AsyncMock(return_value=False)
            bridge = asyncio.create_task(run_stdio_proxy(bridge_config))
            try:
                async with RealClientSession(*client_streams) as client:
                    yield client
            finally:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)


def _upstream(instructions):
    session = AsyncMock()
    session.initialize.return_value = types.InitializeResult(
        protocolVersion="2025-06-18",
        capabilities=types.ServerCapabilities(),
        serverInfo=types.Implementation(name="lumogis-core", version="1"),
        instructions=instructions,
    )
    return session


@pytest.mark.asyncio
async def test_bridge_forwards_instructions_and_resources(bridge_config):
    uri = "lumogis://graph-guide"
    upstream = _upstream("How Lumogis works.")
    upstream.list_resources.return_value = types.ListResourcesResult(
        resources=[types.Resource(uri=uri, name="graph-guide", mimeType="text/markdown")]
    )
    upstream.read_resource.return_value = types.ReadResourceResult(
        contents=[types.TextResourceContents(uri=uri, mimeType="text/markdown", text="# Guide")]
    )
    async with _client_through_bridge(bridge_config, upstream) as client:
        assert (await client.initialize()).instructions == "How Lumogis works."
        (listed,) = (await client.list_resources()).resources
        (content,) = (await client.read_resource(listed.uri)).contents
    assert (content.text, content.mimeType) == ("# Guide", "text/markdown")


@pytest.mark.asyncio
async def test_bridge_works_with_a_core_without_either(bridge_config):
    upstream = _upstream(None)
    upstream.list_resources.side_effect = McpError(
        types.ErrorData(code=types.METHOD_NOT_FOUND, message="Method not found")
    )
    async with _client_through_bridge(bridge_config, upstream) as client:
        assert (await client.initialize()).instructions is None
        assert (await client.list_resources()).resources == []


@pytest.mark.asyncio
async def test_bridge_reports_a_failed_resource_list(bridge_config):
    """An empty list would tell the client that Core has no resources."""
    upstream = _upstream(None)
    upstream.list_resources.side_effect = McpError(
        types.ErrorData(code=types.INTERNAL_ERROR, message="Timed out")
    )
    async with _client_through_bridge(bridge_config, upstream) as client:
        await client.initialize()
        with pytest.raises(McpError, match="Timed out"):
            await client.list_resources()
