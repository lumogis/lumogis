# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Deterministic Qdrant point-id helpers (per-user namespaced).

Audit B11: every deterministic Qdrant ``point_id`` that derives from a
user-shared key (a file path, a session id, a CalDAV uid) MUST include
``user_id`` in its uuid5 input string. Without that, two users ingesting
the same path silently overwrite each other's vectors under the same
deterministic point id.

Rule for new surfaces: any new collection whose point ids are computed
from a user-shared key must add a function here. Do NOT scatter another
``uuid5(NAMESPACE_URL, f"...")`` at a call site — that pattern is the
B11 footgun this module exists to retire.

The functions are pure: no I/O, no config, no singletons. They take only
the values they need and return ``str`` (the shape every Qdrant adapter
expects for ``id=``).
"""

from __future__ import annotations

import uuid

_NS = uuid.NAMESPACE_URL


def document_chunk_point_id(user_id: str, file_path: str, chunk_index: int) -> str:
    """Deterministic point id for a chunk in the ``documents`` collection."""
    return str(uuid.uuid5(_NS, f"{user_id}::{file_path}::chunk-{chunk_index}"))


def session_conversation_point_id(user_id: str, session_id: str) -> str:
    """Deterministic point id for a session summary in ``conversations``."""
    return str(uuid.uuid5(_NS, f"session::{user_id}::{session_id}"))


def external_document_chunk_point_id(
    user_id: str,
    source_id: str,
    external_kind: str,
    external_document_id: str,
    chunk_index: int,
) -> str:
    """Deterministic point id for an external document chunk in ``documents``."""
    return str(
        uuid.uuid5(
            _NS,
            f"{user_id}::{source_id}::{external_kind}::{external_document_id}::chunk-{chunk_index}",
        )
    )


def email_attachment_chunk_point_id(
    user_id: str,
    signal_id: str,
    part_index: int,
    chunk_index: int,
) -> str:
    """Deterministic point id for an auto-filed email attachment chunk (LUM-702).

    Keyed on ``(signal, part)`` rather than on the filename: two different
    attachments can share a name, and the same attachment keeps its identity when
    a re-ingest rewrites its chunks. Determinism is what makes a re-ingest
    overwrite in place instead of accumulating a second copy.
    """
    return str(
        uuid.uuid5(
            _NS,
            f"{user_id}::email-attachment::{signal_id}::{part_index}::chunk-{chunk_index}",
        )
    )


def caldav_signal_id(user_id: str, caldav_uid: str, occurrence: str = "") -> str:
    """Deterministic ``signal_id`` for one occurrence of a CalDAV event.

    ``occurrence`` is the slot in a repeating series and ``""`` for a one-off
    event. The start time is not part of the id, so a moved event keeps it. A UID is
    chosen by whoever sent the invitation and never holds a NUL (the adapter strips
    it), so no UID can be made to look like another event's UID and slot.

    The signal_processor (services/signal_processor.py) keys its Qdrant
    ``signals`` point id off ``signal_id`` opaquely; namespacing here is
    sufficient to namespace the downstream point id.
    """
    suffix = f"\x00{occurrence}" if occurrence else ""
    return str(uuid.uuid5(_NS, f"caldav::{user_id}::{caldav_uid}{suffix}"))


def signal_point_id(signal_id: str) -> str:
    """Point id of a signal's own (personal) vector, as ``signal_processor`` writes it."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"signal::{signal_id}"))


def note_conversation_point_id(user_id: str, note_id: str) -> str:
    """Deterministic point id for an indexed capture note in ``conversations``.

    Used by ``POST /api/v1/captures/{id}/index`` (Phase 5G) when upserting
    the Qdrant ``conversations`` vector for a promoted capture (plan §12.3).
    Namespace prefix ``capture-note::`` keeps these ids distinct from
    ``session::`` prefixes produced by ``session_conversation_point_id``.
    """
    return str(uuid.uuid5(_NS, f"capture-note::{user_id}::{note_id}"))


def note_link_point_id(user_id: str, capture_id: str, url: str) -> str:
    """Deterministic point id for a page read from a link saved in a note (LUM-1102)."""
    return str(uuid.uuid5(_NS, f"note-link::{user_id}::{capture_id}::{url}"))
