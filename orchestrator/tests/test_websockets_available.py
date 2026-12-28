# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``websockets`` reaches Core through ``uvicorn[standard]``, not a line of its own (LUM-907).

``services/house/registry.py`` reads Home Assistant's room lists over a WebSocket. This test
makes that dependency visible: if the ``standard`` extra is dropped, CI fails here rather than
the house silently losing its rooms at runtime.
"""

import importlib.metadata


def test_websockets_sync_client_is_importable_and_a_known_major():
    from websockets.sync.client import connect  # noqa: F401

    major = int(importlib.metadata.version("websockets").split(".")[0])
    assert major >= 13  # the sync client and its `max_size` option exist from 13
