# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The one way Core opens an HTTP client to Home Assistant.

Reads (``HAClient``), the one writer (``ha_write``) and Talk's speech recognition (``speech``)
all build their client here, so the checked base URL, the no-redirect rule, the timeouts and the
token header cannot drift apart.
"""

from __future__ import annotations

import httpx
from services.house.connection import HomeAssistantConnection

CONNECT_SEC = 3.0


def ha_http_client(
    conn: HomeAssistantConnection,
    *,
    read_timeout: float,
    transport: httpx.BaseTransport | None = None,
) -> httpx.Client:
    """A client for *conn*: checked base URL, bearer token, no redirects, bounded timeouts."""
    return httpx.Client(
        base_url=conn.base_url,
        headers={"Authorization": f"Bearer {conn.token}", "Accept": "application/json"},
        timeout=httpx.Timeout(
            connect=CONNECT_SEC, read=read_timeout, write=read_timeout, pool=CONNECT_SEC
        ),
        follow_redirects=False,
        transport=transport,
    )
