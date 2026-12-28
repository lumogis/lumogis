# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Activate the embedder + Qdrant collections when Ollama becomes ready."""

from __future__ import annotations

import logging
import os
import threading
from typing import Any

import config
from services import search_refresh

_log = logging.getLogger(__name__)

_EMBED_COLLECTIONS = ("documents", "conversations", "entities", "signals", "memories")


# The retry job and the start-up model install (LUM-1009) can both reach here; Qdrant's
# create_collection checks then creates, a race between two threads.
_activate_lock = threading.Lock()


def try_activate_embedding(app_state: Any) -> bool:
    """Probe Ollama and initialise Qdrant collections; set ``embedding_ready`` when done."""
    with _activate_lock:
        return _try_activate_embedding(app_state)


def _try_activate_embedding(app_state: Any) -> bool:
    if getattr(app_state, "embedding_ready", False):
        return True

    embedder = config.get_embedder()
    if not embedder.ping():
        return False

    try:
        vs = config.get_vector_store()
        dim = embedder.vector_size
        for coll in _EMBED_COLLECTIONS:
            vs.create_collection(coll, dim)
            vs.ensure_payload_index(coll, "scope")
            vs.ensure_payload_index(coll, "user_id")
            vs.ensure_payload_index(coll, "embed_space")
            # file_path is filtered only on the documents collection (document-scoped
            # chat, LUM-175 Bridge A); index it there to keep that filter selective as
            # the library grows (LUM-505).
            if coll == "documents":
                vs.ensure_payload_index(coll, "file_path")
            # The project memory boundary (LUM-1040) matches chat ids in these two keys.
            if coll == "conversations":
                vs.ensure_payload_index(coll, "session_id")
                vs.ensure_payload_index(coll, "published_from")
                # LUM-1102: every chat turn filters on kind, every page purge on link_capture.
                vs.ensure_payload_index(coll, "kind")
                vs.ensure_payload_index(coll, "link_capture")
                vs.ensure_payload_index(coll, "link_id")
        # Before the flag: every write from here on is marked with the right space.
        search_refresh.activate(embedder, vs)
        app_state.embedding_ready = True
        _log.info(
            "Embedder ready (%s) — collections + payload indexes initialised "
            "(documents also indexed on file_path)",
            os.environ.get("EMBEDDING_MODEL", "nomic-embed-text"),
        )
        return True
    except Exception as exc:
        _log.warning(
            "Embedding activation failed (%s). Will retry while Ollama is starting.",
            exc,
        )
        return False
