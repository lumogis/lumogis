# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Tell the graph that an item is gone (LUM-969, ADR 412)."""

from __future__ import annotations

import logging
from typing import Iterable

import hooks
from events import Event

import config

_log = logging.getLogger(__name__)


def core_graph_store():
    """The graph store Core may write itself, or ``None``.

    ``GRAPH_BACKEND=falkordb`` in ``.env`` gives Core a store in ``GRAPH_MODE=service``
    too, but the standard image has no graph writer, so the graph service must do it.
    """
    return None if config.get_graph_mode() == "service" else config.get_graph_store()


def fire_item_removed(*, user_id: str, evidence_type: str, evidence_ids: Iterable) -> None:
    """Fire ``EVIDENCE_REMOVED`` for items already deleted or unshared, and committed.

    ``evidence_type`` is ``DOCUMENT``, ``SESSION``, ``NOTE`` or ``AUDIO``; the ids are
    the source items' own (a document's is its file path). Never raises: a failed fire
    must not fail a delete whose work has committed (the hourly graph cleanup removes
    the node). With the graph off there is no listener.
    """
    refs = [{"evidence_type": evidence_type, "evidence_id": str(i)} for i in evidence_ids if i]
    if not refs:
        return
    try:
        hooks.fire_background(Event.EVIDENCE_REMOVED, user_id=str(user_id), refs=refs)
    except Exception as exc:
        # Type only and no ids: a document's id is its path.
        _log.warning("item removed: fire failed refs=%d error=%s", len(refs), type(exc).__name__)
