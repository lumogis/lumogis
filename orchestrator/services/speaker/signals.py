# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Voxprint and Bermuda as Home Assistant shows them, read by Core itself (LUM-1111).

The pairing of entities goes through the registry's unique ids, never through names:

* Voxprint: a speaker's voice sensor is ``<entry>-<satellite's registry id>``; a voiceprint is a
  ``<id>-enrolled`` count sensor with a ``<id>-enrollment`` switch on the same device.
* Bermuda: a phone's room sensor is ``<uid>`` and its distance ``<uid>_range``. Every receiver has
  a ``..._range`` sensor of its own on that device, so only the exact id is the phone's distance.

Checked against Voxprint 0.1.1 and Bermuda's ``sensor.py``; ``identity.TESTED_VOICE_VERSIONS``
refuses another Voxprint.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from models.speaker import SpeakerClaim
from services.house.registry import IdentityEntry
from services.house.registry import IdentityRegistry
from services.speaker.identity import Claimed
from services.speaker.identity import PhoneReading
from services.speaker.identity import VoiceprintReading
from services.speaker.identity import VoiceReading

VOICE = "voxprint"
PRESENCE = "bermuda"
_ENROLLED = "-enrolled"
_ENROLLMENT = "-enrollment"
_RANGE = "_range"
_CODE = re.compile(r"[a-z_]{1,32}")
_NO_STATE = frozenset(("unknown", "unavailable", ""))
#: Home Assistant shows a distance in the household's own unit.
_METRES = {
    "m": 1.0,
    "cm": 0.01,
    "mm": 0.001,
    "km": 1000.0,
    "ft": 0.3048,
    "in": 0.0254,
    "yd": 0.9144,
}


def parse_time(value: object) -> datetime | None:
    """An ISO time with a zone, or None."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def claimed(claim: SpeakerClaim | None) -> Claimed | None:
    if claim is None:
        return None
    return Claimed(
        satellite_id=claim.satellite_id,
        source=claim.source,
        source_version=claim.voice_source_version,
        observed_at=claim.observed_at,
        listening_started_at=claim.listening_started_at,
        presence_alive_at=claim.presence_alive_at,
        enrolment_last_on=dict(claim.enrolment_last_on or {}),
        tts_disk_cache=claim.tts_disk_cache,
        voice_wait_ms=claim.voice_wait_ms,
    )


# -- pairing ------------------------------------------------------------------------------------


def _sensors(reg: IdentityRegistry, platform: str) -> list[IdentityEntry]:
    return [e for e in reg.entries if e.platform == platform and e.entity_id.startswith("sensor.")]


def voice_sensor_for(reg: IdentityRegistry, satellite_id: str) -> str | None:
    """The one voice sensor of this speaker; None when there is none, or more than one."""
    satellite = reg.entry(satellite_id)
    if satellite is None:
        return None
    found = [
        e.entity_id
        for e in _sensors(reg, VOICE)
        if e.unique_id.endswith(f"-{satellite.registry_id}")
    ]
    return found[0] if len(found) == 1 else None


def voiceprints(reg: IdentityRegistry) -> list[IdentityEntry]:
    return [e for e in _sensors(reg, VOICE) if e.unique_id.endswith(_ENROLLED)]


def enrolment_switch_for(reg: IdentityRegistry, voiceprint: str | None) -> str | None:
    e = reg.entry(voiceprint)
    if e is None or e.platform != VOICE or not e.unique_id.endswith(_ENROLLED):
        return None
    wanted = e.unique_id.removesuffix(_ENROLLED) + _ENROLLMENT
    return next(
        (x.entity_id for x in reg.entries if x.platform == VOICE and x.unique_id == wanted), None
    )


def voiceprint_name(reg: IdentityRegistry, voiceprint: str | None) -> str | None:
    """The voiceprint's name in the add-on, or None when another voiceprint has the same one.

    The add-on reports scores by name, so two voices with one name cannot be told apart."""

    def name_of(e: IdentityEntry) -> str | None:
        return reg.device_names.get(e.device_id) if e.device_id else None

    e = reg.entry(voiceprint)
    if e is None or not e.unique_id.endswith(_ENROLLED):
        return None
    name = name_of(e)
    same = [x for x in voiceprints(reg) if name_of(x) == name]
    return name if name and len(same) == 1 else None


def distance_sensor_for(reg: IdentityRegistry, phone: str | None) -> str | None:
    e = reg.entry(phone)
    if e is None or e.platform != PRESENCE:
        return None
    return next(
        (
            x.entity_id
            for x in _sensors(reg, PRESENCE)
            if x.unique_id == e.unique_id + _RANGE and x.device_id == e.device_id
        ),
        None,
    )


def phones(reg: IdentityRegistry) -> list[IdentityEntry]:
    return [e for e in _sensors(reg, PRESENCE) if distance_sensor_for(reg, e.entity_id) is not None]


# -- reading ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Entities:
    """The entity ids one member's identification reads."""

    satellite: str
    voice: str | None
    voiceprint: str | None
    switch: str | None
    phone: str | None
    distance: str | None

    @property
    def ids(self) -> frozenset[str]:
        parts = (
            self.satellite, self.voice, self.voiceprint, self.switch, self.phone, self.distance,
        )  # fmt: skip
        return frozenset(p for p in parts if p)


def _attrs(states: Mapping[str, dict], entity_id: str | None) -> dict:
    return states[entity_id]["attributes"] if entity_id and entity_id in states else {}


def _state(states: Mapping[str, dict], entity_id: str | None) -> str | None:
    if not entity_id or entity_id not in states:
        return None
    value = states[entity_id]["state"]
    return None if value in _NO_STATE else value


def satellite_state(states: Mapping[str, dict], satellite_id: str) -> str | None:
    return _state(states, satellite_id)


def read_voice(states: Mapping[str, dict], entity_id: str | None) -> VoiceReading | None:
    if entity_id is None or entity_id not in states:
        return None
    raw = states[entity_id]
    a = raw["attributes"]
    speaker = _state(states, entity_id)
    error = a.get("error")
    if error is not None:
        error = error if isinstance(error, str) and _CODE.fullmatch(error) else "other"
    elif raw["state"] == "unavailable":
        error = "unavailable"
    scores = a.get("scores") if isinstance(a.get("scores"), dict) else {}
    others = [v for name, v in scores.items() if name != speaker]
    # One unreadable score makes the runner-up unreadable, which fails the check.
    numeric = all(type(v) in (int, float) and math.isfinite(v) for v in others)
    person = a.get("person")
    return VoiceReading(
        entity_id=entity_id,
        speaker=speaker,
        person=person if isinstance(person, str) and person.startswith("person.") else None,
        score=a.get("score"),
        runner_up=max(others) if others and numeric else None,
        enrolled_voices=len(scores),
        speech_seconds=a.get("speech_s"),
        error=error,
        updated_at=parse_time(raw.get("last_updated")),
    )


def read_count(states: Mapping[str, dict], voiceprint: str | None) -> int | None:
    value = _state(states, voiceprint)
    return int(value) if value is not None and re.fullmatch(r"\d{1,6}", value) else None


def read_voiceprint(
    states: Mapping[str, dict], reg: IdentityRegistry, e: Entities
) -> VoiceprintReading:
    switch = _state(states, e.switch)
    return VoiceprintReading(
        name=voiceprint_name(reg, e.voiceprint),
        count=read_count(states, e.voiceprint),
        enrolling={"on": True, "off": False}.get(switch or ""),
    )


def read_phone(states: Mapping[str, dict], e: Entities) -> PhoneReading:
    area = _attrs(states, e.phone).get("area_id") if _state(states, e.phone) else None
    distance: float | None = None
    factor = _METRES.get(str(_attrs(states, e.distance).get("unit_of_measurement")))
    raw = _state(states, e.distance)
    if factor is not None and raw is not None:
        try:
            distance = float(raw) * factor
        except ValueError:
            distance = None
    return PhoneReading(area if isinstance(area, str) and area else None, distance)
