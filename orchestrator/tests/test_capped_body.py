# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``read_capped_body``: the byte cap and the wall-clock deadline hold mid-stream."""

import httpx
import pytest
from services.capped_body import BodyDeadline
from services.capped_body import BodyTooLarge
from services.capped_body import read_capped_body

from services import capped_body


def _stream(chunks):
    def handler(request):
        return httpx.Response(200, content=chunks)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return client.stream("GET", "http://x.test/")


def test_read_capped_body_when_under_cap_then_returns_all_bytes():
    with _stream(iter([b"ab", b"cd"])) as resp:
        assert read_capped_body(resp, max_bytes=10, deadline=None) == b"abcd"


def test_read_capped_body_when_over_cap_then_stops_within_one_chunk():
    pulled = []

    def gen():
        for _ in range(200):
            pulled.append(1)
            yield b"x" * 65536

    with _stream(gen()) as resp:
        with pytest.raises(BodyTooLarge):
            read_capped_body(resp, max_bytes=8 * 1024 * 1024, deadline=None)
    assert len(pulled) <= (8 * 1024 * 1024) // 65536 + 2


def test_slow_drip_body_trips_deadline(monkeypatch):
    now = {"t": 0.0}
    monkeypatch.setattr(capped_body.time, "monotonic", lambda: now["t"])

    def gen():
        for _ in range(100):
            now["t"] += 7.0  # one byte every 7 s: no single read ever times out
            yield b"."

    with _stream(gen()) as resp:
        with pytest.raises(BodyDeadline):
            read_capped_body(resp, max_bytes=1000, deadline=15.0)


def test_both_errors_are_value_errors():
    assert issubclass(BodyTooLarge, ValueError) and issubclass(BodyDeadline, ValueError)
