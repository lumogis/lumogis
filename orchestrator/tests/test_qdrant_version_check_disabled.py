# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The Qdrant client's background version check stays off in tests.

Its daemon thread can abort Python at exit (see the note in ``conftest.py``).
The conftest replaces a private method of ``qdrant_client``, so an upgrade that
renames it would bring the thread's work back without a word; this test notices.
"""

from __future__ import annotations

import threading

from qdrant_client import QdrantClient
from qdrant_client import qdrant_remote


def test_building_a_client_does_not_ask_the_server_for_its_version(monkeypatch):
    asked = []
    monkeypatch.setattr(
        qdrant_remote, "get_server_version", lambda *args, **kwargs: asked.append(args)
    )
    before = set(threading.enumerate())
    client = QdrantClient(url="http://127.0.0.1:1")
    for thread in set(threading.enumerate()) - before:
        thread.join(timeout=5)
    client.close()
    assert asked == []
