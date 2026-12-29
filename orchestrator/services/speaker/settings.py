# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Speakers Core has seen and what the admin set for them (LUM-907, LUM-1120)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime

import settings_store
from services.speaker import MAX_SPEAKERS

import config

OFF_LIMITS_SETTING = "house.off_limits_entities"
MAX_OFF_LIMITS = 200
_ENTITY_ID = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
_SATELLITE = re.compile(r"^assist_satellite\.[a-z0-9_]+$")


@dataclass(frozen=True)
class Speaker:
    satellite_id: str
    area_id: str | None
    label: str
    last_seen: datetime
    personal_answers: bool = True  # LUM-1111: may identify people here
    tested_at: datetime | None = None
    tested_voice_entity: str | None = None  # the voice sensor the tested mark was made for


def _speaker(row: dict) -> Speaker:
    return Speaker(
        satellite_id=row["satellite_id"],
        area_id=row["area_id"],
        label=row["label"] or "",
        last_seen=row["last_seen"],
        personal_answers=row["personal_answers"],
        tested_at=row["tested_at"],
        tested_voice_entity=row["tested_voice_entity"],
    )


def touch_speaker(
    satellite_id: str | None, area_id: str | None, *, known_ids: frozenset[str]
) -> bool:
    """Record that a speaker was heard. ``True`` when ``satellite_id`` is a known Assist satellite.

    A new row is made only for an ``assist_satellite.*`` entity Home Assistant's own index lists
    (``known_ids``) and only while fewer than ``MAX_SPEAKERS`` rows exist: a row never comes from
    client input alone. An existing row only gets its ``last_seen``.
    """
    if not satellite_id or not _SATELLITE.fullmatch(satellite_id) or satellite_id not in known_ids:
        return False
    ms = config.get_metadata_store()
    ms.execute(
        "UPDATE house_speakers SET last_seen = now(), area_id = COALESCE(%s, area_id) "
        "WHERE satellite_id = %s",
        (area_id, satellite_id),
    )
    ms.execute(
        "INSERT INTO house_speakers (satellite_id, area_id) "
        "SELECT %s, %s WHERE (SELECT count(*) FROM house_speakers) < %s "
        "ON CONFLICT (satellite_id) DO NOTHING",
        (satellite_id, area_id, MAX_SPEAKERS),
    )
    return True


def get_speaker(satellite_id: str) -> Speaker | None:
    row = config.get_metadata_store().fetch_one(
        "SELECT * FROM house_speakers WHERE satellite_id = %s", (satellite_id,)
    )
    return _speaker(row) if row else None


def speaker_label(satellite_id: str | None, area_id: str | None) -> str:
    """What a speaker is called: its own label, else its room, else "Home"."""
    sp = get_speaker(satellite_id) if satellite_id else None
    return (sp.label if sp and sp.label else None) or (
        (area_id or "").replace("_", " ").title() or "Home"
    )


def list_speakers() -> list[Speaker]:
    rows = config.get_metadata_store().fetch_all(
        "SELECT * FROM house_speakers ORDER BY last_seen DESC, satellite_id"
    )
    return [_speaker(r) for r in rows]


def set_speaker(satellite_id: str, *, label: str) -> Speaker | None:
    row = config.get_metadata_store().fetch_one(
        "UPDATE house_speakers SET label = %s WHERE satellite_id = %s RETURNING *",
        (label.strip()[:40], satellite_id),
    )
    return _speaker(row) if row else None


def set_identity(
    satellite_id: str,
    *,
    personal_answers: bool,
    tested: bool | None,
    tested_voice_entity: str | None = None,
) -> Speaker | None:
    """LUM-1111: may this speaker identify people, and is it tested (with which voice sensor).
    ``tested=None`` leaves the mark alone, so the other switch can never renew it."""
    ms = config.get_metadata_store()
    if tested is None:
        row = ms.fetch_one(
            "UPDATE house_speakers SET personal_answers = %s WHERE satellite_id = %s RETURNING *",
            (personal_answers, satellite_id),
        )
        return _speaker(row) if row else None
    voice = tested_voice_entity if tested else None
    row = ms.fetch_one(
        "UPDATE house_speakers SET personal_answers = %s, "
        "tested_at = CASE WHEN %s::text IS NULL THEN NULL "
        "WHEN tested_voice_entity = %s THEN tested_at ELSE now() END, "
        "tested_voice_entity = %s WHERE satellite_id = %s RETURNING *",
        (personal_answers, voice, voice, voice, satellite_id),
    )
    return _speaker(row) if row else None


def forget_unlinked_voiceprints(ms) -> None:
    """Drop what is kept about voiceprints no member is linked to; the entity id can hold a name."""
    ms.execute(
        "DELETE FROM speaker_identity_voiceprint v WHERE NOT EXISTS (SELECT 1 "
        "FROM speaker_member_identity m WHERE m.voiceprint_entity = v.voiceprint_entity)"
    )


def forget_member(ms, user_id: str) -> None:
    """Remove a deleted member from the speaker tables, inside the caller's transaction.

    They stop being a candidate on a pending request; a request they had claimed is closed and its
    utterance is erased. Their speaker identification goes too (LUM-1111): the link, the log and
    what is left of their ten-minute conversation copies.
    """
    for table in ("speaker_member_identity", "speaker_identity_log", "speaker_messages"):
        # SCOPE-EXEMPT: the deleted member's own rows, keyed by user_id only.
        ms.execute(f"DELETE FROM {table} WHERE user_id = %s", (user_id,))  # noqa: S608 - fixed names
    forget_unlinked_voiceprints(ms)
    ms.execute(
        "UPDATE speaker_requests SET state = 'expired', claimed_by = NULL, "
        "utterance = NULL, updated_at = now() WHERE claimed_by = %s",
        (user_id,),
    )
    ms.execute(
        "UPDATE speaker_requests SET candidates = array_remove(candidates, %s) "
        "WHERE %s = ANY(candidates)",
        (user_id, user_id),
    )


def off_limits_entities() -> list[str]:
    """The admin's own always-off-limits list. Raises when the stored value is unreadable."""
    raw = settings_store.get_setting(OFF_LIMITS_SETTING, config.get_metadata_store())
    value = json.loads(raw) if raw else []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError("house.off_limits_entities is not a list of entity ids")
    return value


def set_off_limits_entities(ids: list[str]) -> list[str]:
    """Store the list, lower-cased and de-duplicated. Raises ``ValueError`` on a bad id or size."""
    cleaned = list(dict.fromkeys(i.strip().lower() for i in ids))
    if len(cleaned) > MAX_OFF_LIMITS or not all(_ENTITY_ID.fullmatch(i) for i in cleaned):
        raise ValueError("every entry must be an entity id, at most 200")
    settings_store.put_settings(
        config.get_metadata_store(), {OFF_LIMITS_SETTING: json.dumps(cleaned)}
    )
    return cleaned
