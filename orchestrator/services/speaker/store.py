# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Lumogis's own copy of a voice conversation, kept for ten minutes (LUM-907).

Keyed by Home Assistant's ``conversation_id``. Household tables, not a member's chat: nothing here
is saved to ``web_conversations``, summarised, or remembered. Each line belongs to whoever the turn
ran for (``user_id``, NULL = the household), and a turn reads only its own lines, so a visitor who
says "say that again" after a member's private answer hears nothing of it (LUM-1111). A
conversation is deleted ``CONVERSATION_TTL_SEC`` after its last turn, by a scheduler job and, as a
belt, at a turn.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from services.speaker import CONVERSATION_TTL_SEC

import config

_log = logging.getLogger(__name__)

HISTORY_LIMIT = 20
PURGE_BATCH = 500


def get_or_create(
    ha_conversation_id: str,
    satellite_id: str | None,
    device_id: str | None,
    area_id: str | None,
) -> str:
    """The copy's id for this Home Assistant conversation, refreshed for a new turn.

    A turn from a different known satellite deletes the stored copy and starts a fresh one under
    the same Home Assistant id: a conversation that moves rooms is not the same conversation.
    """
    ms = config.get_metadata_store()
    row = ms.fetch_one(
        "SELECT id, satellite_id FROM speaker_conversations WHERE ha_conversation_id = %s",
        (ha_conversation_id,),
    )
    # Only a turn from a *different, known* satellite starts over. A turn whose satellite could not
    # be read (Home Assistant slow) must not wipe the copy: it holds what marks later turns as
    # having read outside text.
    if (
        row is not None
        and satellite_id is not None
        and row["satellite_id"] is not None
        and row["satellite_id"] != satellite_id
    ):
        ms.execute("DELETE FROM speaker_conversations WHERE id = %s", (row["id"],))
    created = ms.fetch_one(
        "INSERT INTO speaker_conversations (ha_conversation_id, satellite_id, device_id, area_id) "
        "VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (ha_conversation_id) DO UPDATE SET last_turn_at = now() RETURNING id",
        (ha_conversation_id, satellite_id, device_id, area_id),
    )
    return str(created["id"])


def history(
    conversation_id: str, limit: int = HISTORY_LIMIT, *, member_id: str | None = None
) -> list[tuple[str, str, bool]]:
    """The last ``limit`` messages of one principal, oldest first, as ``(role, content, clean)``.

    ``member_id`` is the identified member, or ``None`` for the household."""
    rows = config.get_metadata_store().fetch_all(
        "SELECT role, content, clean FROM ("
        " SELECT role, content, clean, seq FROM speaker_messages WHERE conversation_id = %s"
        " AND user_id IS NOT DISTINCT FROM %s"
        " ORDER BY seq DESC LIMIT %s) m ORDER BY seq",
        (conversation_id, member_id, limit),
    )
    return [(r["role"], r["content"], bool(r["clean"])) for r in rows]


def append(
    conversation_id: str,
    role: str,
    content: str,
    *,
    clean: bool,
    claim: Any | None = None,
    member_id: str | None = None,
) -> None:
    """Add one message for the household or the identified member. ``claim`` (a parsed speaker
    claim) is stored with that turn only."""
    claim_json = json.dumps(claim.model_dump(mode="json")) if claim is not None else None
    config.get_metadata_store().execute(
        "INSERT INTO speaker_messages "
        "(conversation_id, seq, role, content, clean, speaker_claim, user_id) "
        "SELECT %s, COALESCE(MAX(seq), 0) + 1, %s, %s, %s, %s::jsonb, %s "
        "FROM speaker_messages WHERE conversation_id = %s",
        (conversation_id, role, content[:4000], clean, claim_json, member_id, conversation_id),
    )


def purge_old() -> int:
    """Delete conversations idle for ``CONVERSATION_TTL_SEC`` (their messages go with them)."""
    rows = config.get_metadata_store().fetch_all(
        "DELETE FROM speaker_conversations WHERE id IN ("
        " SELECT id FROM speaker_conversations"
        " WHERE last_turn_at < now() - make_interval(secs => %s) LIMIT %s) RETURNING id",
        (CONVERSATION_TTL_SEC, PURGE_BATCH),
    )
    return len(rows)


_last_purge = 0.0


def purge_tick_if_due(every_sec: float = 60.0) -> None:
    """The at-turn purge: a belt beside the scheduler job, at most once a minute.

    Never ends tokens: that can send notifications, which a voice turn must not wait for."""
    global _last_purge
    now = time.monotonic()
    if now - _last_purge < every_sec:
        return
    _last_purge = now
    from services.speaker import requests

    _run(purge_old, requests.expire_and_purge)


def purge_tick() -> None:
    """The scheduler entry. Never raises: a database outage must not kill the job."""
    from services.speaker import requests
    from services.speaker import tokens

    _run(purge_old, requests.expire_and_purge, tokens.end_orphans)


def _run(*jobs) -> None:
    for job in jobs:
        try:
            job()
        except Exception as exc:  # noqa: BLE001
            _log.warning("speaker purge failed (%s): %s", job.__name__, type(exc).__name__)
