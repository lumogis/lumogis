# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What the settings pages read from Home Assistant for speaker identification (LUM-1111).

Names of people, phones and voiceprints only: never a state, a room or a score. Every function
raises on a failed read; the routes answer 503.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from services.house import connection
from services.house import registry
from services.house.errors import HouseReadError
from services.house.ha_client import HAClient
from services.speaker import signals
from services.speaker.identity_settings import MemberIdentity

READ_SEC = 6.0


@dataclass(frozen=True)
class Options:
    persons: list[tuple[str, str]]
    phones: list[tuple[str, str]]
    voiceprints: list[tuple[str, str]]


def _registry(deadline: float) -> tuple[HAClient, registry.IdentityRegistry]:
    conn = connection.load_home_assistant()
    reg = registry.load_identity(conn, deadline=deadline)
    if reg is None:
        raise HouseReadError("unreachable")
    return HAClient(conn), reg


def _device_name(reg: registry.IdentityRegistry, entity_id: str | None) -> str | None:
    e = reg.entry(entity_id)
    return reg.device_names.get(e.device_id) if e and e.device_id else None


def load() -> Options:
    """The choices for a link. A voiceprint whose name another one shares is left out: it could
    never be told apart."""
    deadline = time.monotonic() + READ_SEC
    client, reg = _registry(deadline)
    index = client.states_index(deadline=deadline)
    persons = [(r.entity_id, r.name) for r in index.values() if r.domain == "person"]
    phones = [(e.entity_id, _device_name(reg, e.entity_id)) for e in signals.phones(reg)]
    voices = [
        (e.entity_id, signals.voiceprint_name(reg, e.entity_id)) for e in signals.voiceprints(reg)
    ]
    return Options(
        sorted(persons, key=lambda p: p[1].casefold()),
        sorted(((e, n or e) for e, n in phones), key=lambda p: p[1].casefold()),
        sorted(((e, n) for e, n in voices if n), key=lambda p: p[1].casefold()),
    )


def names_for(m: MemberIdentity) -> tuple[str | None, str | None, str | None]:
    """(person, phone, voiceprint) as the member knows them."""
    deadline = time.monotonic() + READ_SEC
    client, reg = _registry(deadline)
    ref = client.states_index(deadline=deadline).get(m.ha_person_entity or "")
    return (
        ref.name if ref else None,
        _device_name(reg, m.presence_entity),
        _device_name(reg, m.voiceprint_entity),
    )


def voiceprint_count(voiceprint: str) -> int | None:
    """How many utterances the voiceprint holds now."""
    deadline = time.monotonic() + READ_SEC
    conn = connection.load_home_assistant()
    states, _clock = HAClient(conn).raw_states(frozenset({voiceprint}), deadline=deadline)
    return signals.read_count(states, voiceprint)


def voice_sensor(satellite_id: str) -> str | None:
    """The speaker's voice sensor, or None when the voice add-on doesn't listen there."""
    _client, reg = _registry(time.monotonic() + READ_SEC)
    return signals.voice_sensor_for(reg, satellite_id)
