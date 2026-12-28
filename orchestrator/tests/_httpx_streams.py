# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A streamed ``httpx`` response for tests of the bounded outbound readers (LUM-1139)."""

from __future__ import annotations

import httpx


def streamed_response(status=200, content=b"", headers=None) -> httpx.Response:
    """A response whose body is still a stream.

    ``httpx.Response(content=<bytes>)`` reads itself at construction, and the bounded
    readers (``fetch_page``, ``fetch_from``) stream with ``iter_raw``; an already-read
    response cannot be streamed (``StreamConsumed``). A real transport never hands one
    over.
    """
    if isinstance(content, (bytes, bytearray)):
        return httpx.Response(status, headers=headers, stream=httpx.ByteStream(bytes(content)))
    return httpx.Response(status, headers=headers, content=content)
