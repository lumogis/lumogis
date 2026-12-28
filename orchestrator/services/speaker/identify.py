# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Gather the evidence for one speaker turn, decide, and log the decision first (LUM-1111).

The component's claim only says which utterance this is. Core reads the voice sensor, the phone,
the voiceprint and the speaker itself, through its own read-only connection, so a copied speaker
token cannot invent a person. Any error anywhere is "not identified", which is the household turn.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from models.speaker import SpeakerClaim
from services.house import connection
from services.house import registry
from services.house.ha_client import HAClient
from services.speaker import identity
from services.speaker import identity_log
from services.speaker import identity_settings
from services.speaker import settings as speaker_settings
from services.speaker import signals
from services.speaker.identity import Evidence
from services.speaker.identity import IdentityDecision
from services.speaker.settings import Speaker

_log = logging.getLogger(__name__)

REGISTRY_SEC = 3.0
READ_SEC = 1.5
_WARN_EVERY_SEC = 300.0
_last_warned: dict[str, float] = {}


@dataclass(frozen=True)
class Asker:
    """Who a turn runs for. ``member_id`` is set only when the answer may be personal *now*."""

    member_id: str | None = None
    notify: bool = False
    speaker_label: str = ""


NOBODY = Asker()


def _warn(what: str, detail: str) -> None:
    """At most one line per kind in five minutes; never a name, an id or a score."""
    now = time.monotonic()
    if now - _last_warned.get(what, -_WARN_EVERY_SEC) >= _WARN_EVERY_SEC:
        _last_warned[what] = now
        _log.warning("speaker identity: %s (%s)", what, detail)


def _member(voice: identity.VoiceReading | None) -> identity_settings.MemberIdentity | None:
    if voice is None or voice.person is None:
        return None
    return identity_settings.member_for_person(voice.person)


def _active(user_id: str) -> bool:
    from services import users

    user = users.get_user_by_id(user_id)
    return user is not None and not user.disabled


def _gather(
    speaker: Speaker, claim: identity.Claimed
) -> tuple[Evidence, identity_settings.MemberIdentity | None]:
    """Core's own reading of Home Assistant. Raises on any failed read."""
    conn = connection.load_home_assistant()
    reg = registry.load_identity(conn, deadline=time.monotonic() + REGISTRY_SEC)
    if reg is None:
        raise RuntimeError("registry")
    sat = speaker.satellite_id
    voice_id = signals.voice_sensor_for(reg, sat)
    # Every candidate's entities come from one reading, so the member can be looked up after it.
    linked = {
        m.user_id: signals.Entities(
            satellite=sat,
            voice=voice_id,
            voiceprint=m.voiceprint_entity,
            switch=signals.enrolment_switch_for(reg, m.voiceprint_entity),
            phone=m.presence_entity,
            distance=signals.distance_sensor_for(reg, m.presence_entity),
        )
        for m in identity_settings.linked_members()
    }
    ids = frozenset({sat, *([voice_id] if voice_id else [])}).union(
        *(e.ids for e in linked.values())
    )
    states, clock = HAClient(conn).raw_states(ids, deadline=time.monotonic() + READ_SEC)
    voice = signals.read_voice(states, voice_id)
    m = _member(voice)
    entities = linked.get(m.user_id) if m else None
    evidence = Evidence(
        speaker_allows=speaker.personal_answers,
        satellite_id=sat,
        claim=claim,
        ha_time=clock,
        satellite_state=signals.satellite_state(states, sat),
        satellite_area=reg.area_of(sat),
        voice=voice,
        member=identity.Member(
            user_id=m.user_id,
            active=_active(m.user_id),
            opted_in=m.enabled,
            voiceprint_entity=m.voiceprint_entity,
            confirmed_count=m.confirmed_count,
            confirmed_enrolment_at=m.confirmed_enrolment_at,
        )
        if m
        else None,
        voiceprint=signals.read_voiceprint(states, reg, entities) if entities else None,
        phone=signals.read_phone(states, entities) if entities else None,
    )
    return evidence, m


def _is_live(
    house: identity_settings.Household,
    speaker: Speaker,
    e: Evidence,
    m: identity_settings.MemberIdentity,
) -> bool:
    """May this identified turn speak personal things? Off in trial, for an untested speaker, while
    Home Assistant keeps speech files, and during the recording test."""
    return (
        not house.trial_mode
        and speaker.tested_at is not None
        and e.voice is not None
        and speaker.tested_voice_entity == e.voice.entity_id
        and e.claim is not None
        and e.claim.tts_disk_cache is False
        and m.test_window != "recording"
        and (m.live_since is not None or m.test_window == "live")
    )


def identify(satellite_id: str | None, raw_claim: SpeakerClaim | None) -> Asker:
    """Who is asking, for a satellite Core knows. Never raises; the log row is written first."""
    if satellite_id is None:
        return NOBODY
    try:
        house = identity_settings.household()
        if house.voice_source == "none":
            return NOBODY
        speaker = speaker_settings.get_speaker(satellite_id)
        if speaker is None:
            return NOBODY
        claim = signals.claimed(raw_claim)
        if claim is not None and claim.source != house.voice_source:
            claim = None
        evidence = Evidence(speaker.personal_answers, satellite_id, claim)
        m = None
        if speaker.personal_answers and claim is not None:
            try:
                evidence, m = _gather(speaker, claim)
            except Exception as exc:  # noqa: BLE001 - logged below as ha_unreachable
                _warn("Home Assistant could not be read", type(exc).__name__)
        decision = identity.decide(evidence)
        if evidence.ha_time is not None and identity.check_reading(evidence) is None:
            identity_settings.record_report(
                dict(claim.enrolment_last_on), claim.tts_disk_cache, ha_time=evidence.ha_time
            )
        live = decision.identified and m is not None and _is_live(house, speaker, evidence, m)
        test_run = m is not None and m.enabled and m.test_window == "recording"
        first_use = identity_log.record(evidence, decision, live=live, test_run=test_run)
        if not (live and first_use):
            return NOBODY
        return Asker(m.user_id, m.notify, speaker.label)
    except Exception as exc:  # noqa: BLE001 - fail closed, and never put claim values in a log
        _log.error("speaker identity: %s", type(exc).__name__)
        return NOBODY


__all__ = ["Asker", "IdentityDecision", "NOBODY", "identify"]
