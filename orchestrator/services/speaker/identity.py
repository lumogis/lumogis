# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Who is asking at a speaker: the whole decision, as one pure function (LUM-1111).

No I/O, no clock and no settings here. ``services.speaker.identify`` gathers an :class:`Evidence`
(what the component claimed, what Core read from Home Assistant itself, what the member and the
admin set) and :func:`decide` answers. Every check must pass; anything missing, malformed or
unknown fails its check, and the first failure is the logged reason. ``not_identified`` is the
household turn a visitor gets.

The voice alone is never enough: the member's phone must be in the speaker's room too. A recording
of the voice while the phone is in the room passes both (accepted by the owner; the guide says so).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime

#: A label on every log row. A change that *loosens* a threshold must also restart every member's
#: trial in its migration: the trial evidence was collected under the stricter rule.
POLICY_VERSION = 1

MIN_SCORE = 0.60
MIN_LEAD = 0.10
MIN_SPEECH_S = 2.0
MAX_VOICE_AGE_S = 10.0
MAX_PHONE_AGE_S = 10.0
MAX_PHONE_DISTANCE_M = 4.0
CLOCK_TOLERANCE_S = 1.0

#: Versions of the voice add-on's integration this code was checked against. Another one may name
#: or time things differently, so it identifies nobody until someone has checked it.
TESTED_VOICE_VERSIONS: Mapping[str, frozenset[str]] = {"voxprint": frozenset({"0.1.1"})}

IDENTIFIED = "identified"


@dataclass(frozen=True)
class Claimed:
    """What the Home Assistant component says about this utterance. Never trusted on its own."""

    satellite_id: str | None
    source: str | None
    source_version: str | None
    observed_at: datetime | None
    listening_started_at: datetime | None
    presence_alive_at: datetime | None
    enrolment_last_on: Mapping[str, datetime] = field(default_factory=dict)
    tts_disk_cache: bool | None = None
    voice_wait_ms: int | None = None


@dataclass(frozen=True)
class VoiceReading:
    """The speaker-ID sensor, read by Core."""

    entity_id: str
    speaker: str | None
    person: str | None
    score: object
    runner_up: object  # None when only one voice is enrolled
    enrolled_voices: int
    speech_seconds: object
    error: str | None
    updated_at: datetime | None


@dataclass(frozen=True)
class VoiceprintReading:
    """The member's linked voiceprint: its name, sample count and enrolment switch."""

    name: str | None  # the add-on's own name, None when it is not unique
    count: int | None
    enrolling: bool | None


@dataclass(frozen=True)
class PhoneReading:
    area_id: str | None
    distance_m: object


@dataclass(frozen=True)
class Member:
    """The member whose Home Assistant person the voice named."""

    user_id: str
    active: bool
    opted_in: bool
    voiceprint_entity: str | None
    confirmed_count: int | None
    confirmed_enrolment_at: datetime | None


@dataclass(frozen=True)
class Evidence:
    speaker_allows: bool
    satellite_id: str | None
    claim: Claimed | None = None
    ha_time: datetime | None = None  # Home Assistant's own clock, from the ``Date`` header
    satellite_state: str | None = None
    satellite_area: str | None = None
    voice: VoiceReading | None = None
    member: Member | None = None
    voiceprint: VoiceprintReading | None = None
    phone: PhoneReading | None = None


@dataclass(frozen=True)
class IdentityDecision:
    reason: str
    member_id: str | None = None  # the member the row belongs to: named by voice and opted in

    @property
    def identified(self) -> bool:
        return self.reason == IDENTIFIED


def _number(value: object) -> float | None:
    if type(value) not in (int, float):  # a bool and a string are not numbers here
        return None
    try:
        number = float(value)  # type: ignore[arg-type]
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _age(moment: datetime | None, now: datetime | None) -> float | None:
    """Seconds before *now*, or None. Naive times never compare."""
    if moment is None or now is None or moment.tzinfo is None or now.tzinfo is None:
        return None
    return (now - moment).total_seconds()


def _fresh(moment: datetime | None, now: datetime | None, limit: float) -> bool:
    age = _age(moment, now)
    return age is not None and -CLOCK_TOLERANCE_S <= age <= limit


def check_reading(e: Evidence) -> str | None:
    """Checks 1 to 5: is this a fresh voice reading of this very utterance? The reason, or None."""
    if not e.speaker_allows:
        return "speaker_off"
    c = e.claim
    if c is None:
        return "no_claim"
    if c.source_version not in TESTED_VOICE_VERSIONS.get(c.source or "", frozenset()):
        return "voice_untested"
    if not e.satellite_id or c.satellite_id != e.satellite_id:
        return "unknown_satellite"
    if e.ha_time is None:
        return "ha_unreachable"
    v = e.voice
    if v is None:
        return "unknown_satellite"
    if v.error is not None:
        return f"voice_error:{v.error}"
    if e.satellite_state != "processing":
        return "not_a_voice_turn"
    if (
        v.updated_at is None
        or c.observed_at is None
        or c.listening_started_at is None
        or _age(c.observed_at, v.updated_at) != 0
        or (_age(c.listening_started_at, v.updated_at) or 0) <= 0
    ):
        return "reading_mismatch"
    if not _fresh(v.updated_at, e.ha_time, MAX_VOICE_AGE_S):
        return "stale_voice"
    return None


def _check_voice(v: VoiceReading) -> str | None:
    speech = _number(v.speech_seconds)
    if speech is None or speech < MIN_SPEECH_S:
        return "short_speech"
    score = _number(v.score)
    if score is None or not MIN_SCORE <= score <= 1:
        return "low_score"
    if v.enrolled_voices != 1:
        runner_up = _number(v.runner_up)
        # Rounded: 0.7 - 0.6 is 0.09999999999999998 in floating point.
        if runner_up is None or round(score - runner_up, 6) < MIN_LEAD:
            return "close_second"
    return None


def _check_voiceprint(e: Evidence, v: VoiceReading, m: Member) -> str | None:
    p = e.voiceprint
    if p is None or not p.name or p.name != v.speaker:
        return "voiceprint_mismatch"
    if p.enrolling is not False:
        return "enrolling"
    reported = e.claim.enrolment_last_on.get(m.voiceprint_entity or "") if e.claim else None
    if (
        p.count is None
        or reported is None
        or m.confirmed_enrolment_at is None
        or p.count != m.confirmed_count
        or _age(reported, m.confirmed_enrolment_at) != 0
    ):
        return "voiceprint_changed"
    return None


def _check_phone(e: Evidence) -> str | None:
    if not e.satellite_area:
        return "no_speaker_area"
    if (
        e.phone is None
        or not e.phone.area_id
        or e.claim is None
        or not _fresh(e.claim.presence_alive_at, e.ha_time, MAX_PHONE_AGE_S)
    ):
        return "phone_unknown"
    if e.phone.area_id != e.satellite_area:
        return "phone_elsewhere"
    distance = _number(e.phone.distance_m)
    if distance is None or not 0 <= distance <= MAX_PHONE_DISTANCE_M:
        return "phone_too_far"
    return None


def decide(e: Evidence) -> IdentityDecision:
    """The decision. The last check, one reading for one turn, is the log's unique key."""
    if reason := check_reading(e):
        return IdentityDecision(reason)
    assert e.voice is not None  # noqa: S101 - check_reading returned "unknown_satellite" otherwise
    m = e.member
    if not e.voice.speaker or not e.voice.person or m is None:
        return IdentityDecision("unknown_voice")
    if not m.active:
        return IdentityDecision("account_disabled")
    if not m.opted_in:
        return IdentityDecision("not_opted_in")
    reason = _check_voice(e.voice) or _check_voiceprint(e, e.voice, m) or _check_phone(e)
    return IdentityDecision(reason or IDENTIFIED, m.user_id)
