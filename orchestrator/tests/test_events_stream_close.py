# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``close_streams_for_user`` ends a member's open /events streams (LUM-917).

A stream authenticates once, when it opens, so a credential revocation has to
end it explicitly. These tests drive the real ``sse_stream`` handler and its
body iterator; only the authentication lookup and the connection registry are
replaced.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from routes import events as events_mod


class _Req:
    headers: dict = {}

    async def is_disconnected(self) -> bool:
        return False


@pytest.fixture
def registry(monkeypatch):
    conns: list = []
    monkeypatch.setattr(events_mod, "_connections", conns)
    return conns


async def _open(monkeypatch, user_id: str):
    monkeypatch.setattr(events_mod, "get_user", lambda r: SimpleNamespace(user_id=user_id))
    resp = await events_mod.sse_stream(_Req())
    return resp.body_iterator


async def _ended(it) -> bool:
    try:
        await asyncio.wait_for(it.__anext__(), 2)
    except StopAsyncIteration:
        return True
    return False


async def test_close_streams_ends_only_that_members_streams(monkeypatch, registry):
    m1 = await _open(monkeypatch, "m")
    m2 = await _open(monkeypatch, "m")
    b = await _open(monkeypatch, "b")
    assert len(registry) == 3

    assert events_mod.close_streams_for_user("m") == 2
    assert await _ended(m1)
    assert await _ended(m2)
    assert [c[0] for c in registry] == ["b"]

    events_mod.enqueue_user_sse("x", {"k": 1}, user_id="b")
    item = await asyncio.wait_for(b.__anext__(), 2)
    assert "event: x" in item

    assert events_mod.close_streams_for_user("nobody") == 0
    await b.aclose()


async def test_close_stream_when_queue_is_full(monkeypatch, registry):
    it = await _open(monkeypatch, "m")
    for i in range(200):
        events_mod.enqueue_user_sse("fill", {"i": i}, user_id="m")
    await asyncio.sleep(0)  # let call_soon_threadsafe deliveries run
    assert registry[0][1].full()

    assert events_mod.close_streams_for_user("m") == 1
    await asyncio.sleep(0)  # the sentinel is offered on the stream's loop, while the queue is full

    seen = 0
    while True:
        try:
            await asyncio.wait_for(it.__anext__(), 2)
        except StopAsyncIteration:
            break
        seen += 1
    assert seen < 200
