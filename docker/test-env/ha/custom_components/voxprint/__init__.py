# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Test-only stand-in for Voxprint and Bermuda in the Lumogis test house.

It contains none of their code. It registers entities with the unique ids those two give theirs
(Voxprint 0.1.1, Bermuda's ``sensor.py``) for one enrolled person, Anna, and plays one utterance at
``assist_satellite.test_kitchen`` the way the real ones do: the satellite turns ``listening``, the
voice sensor says ``listening``, the satellite turns ``processing``, and the score arrives when the
test says so. It has Voxprint's domain because the Lumogis component asks Home Assistant for the
version of the integration that is loaded under that name.

* ``voxprint.test_prepare``: make the entities (after the Lumogis config entry exists).
* ``voxprint.test_say``: one utterance, then one sentence to the conversation agent.
* ``voxprint.test_learn``: turn Anna's enrolment switch on and off again.
"""

from __future__ import annotations

import asyncio
from typing import Any

from homeassistant.components import conversation
from homeassistant.core import Context
from homeassistant.core import HomeAssistant
from homeassistant.core import ServiceCall
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.typing import ConfigType

DOMAIN = "voxprint"
SATELLITE = "assist_satellite.test_kitchen"
VOICE = "sensor.test_kitchen_stimme"  # unlike the default name on purpose
COUNT = "sensor.anna_voice_count"
SWITCH = "switch.anna_learn"
PHONE = "sensor.anna_phone_area"
DISTANCE = "sensor.anna_phone_how_far"
ANNA = "01TESTANNA"
PHONE_UID = "ab" * 16


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    ents = er.async_get(hass)

    def voice(error: str | None, **attrs: Any) -> None:
        known = attrs.pop("speaker", None)
        blank = {"person": None, "user_id": None, "score": None, "scores": {}, "speech_s": None}
        hass.states.async_set(
            VOICE, known or "unknown", {**blank, **attrs, "threshold": 0.5, "error": error}
        )

    async def prepare(call: ServiceCall) -> None:
        satellite = ents.async_get(SATELLITE)
        entry = hass.config_entries.async_entries("lumogis")[0]
        devices = {
            key: dr.async_get(hass)
            .async_get_or_create(
                config_entry_id=entry.entry_id, identifiers={(DOMAIN, key)}, name=name
            )
            .id
            for key, name in (("voice", "Anna"), ("phone", "Anna's phone"))
        }
        for entity_id, platform, unique_id, device in (
            (VOICE, DOMAIN, f"01TESTENTRY-{satellite.id}", None),
            (COUNT, DOMAIN, f"{ANNA}-enrolled", "voice"),
            (SWITCH, DOMAIN, f"{ANNA}-enrollment", "voice"),
            (PHONE, "bermuda", PHONE_UID, "phone"),
            (DISTANCE, "bermuda", f"{PHONE_UID}_range", "phone"),
        ):
            domain, _, name = entity_id.partition(".")
            row = ents.async_get_or_create(
                domain, platform, unique_id, suggested_object_id=name, device_id=devices.get(device)
            )
            if row.entity_id != entity_id:
                ents.async_update_entity(row.entity_id, new_entity_id=entity_id)
        hass.states.async_set(COUNT, "35", {})
        hass.states.async_set(SWITCH, "off", {})
        voice("no_utterance")
        presence()

    def presence() -> None:
        hass.states.async_set(PHONE, "Kitchen", {"area_id": "kitchen"})
        hass.states.async_set(DISTANCE, "1.8", {"unit_of_measurement": "m"})

    async def say(call: ServiceCall) -> dict[str, Any]:
        """``score_after``: seconds from the end of speech; ``user_id``: as if typed by that user."""
        satellite = hass.states.get(SATELLITE)

        def becomes(state: str) -> None:
            hass.states.async_set(SATELLITE, state, satellite.attributes)

        becomes("idle")
        if call.data.get("listen", True):
            becomes("listening")
            voice("listening")
            await asyncio.sleep(0.2)
        becomes("processing")

        async def score() -> None:
            await asyncio.sleep(call.data.get("score_after", 0))
            voice(None, speaker="Anna", person="person.anna", score=0.78,
                  scores={"Anna": 0.78, "Ben": 0.41}, speech_s=2.6)  # fmt: skip

        async def agent() -> Any:
            await asyncio.sleep(0.05)
            presence()
            return await conversation.async_converse(
                hass,
                text=call.data["text"],
                conversation_id=None,
                context=Context(user_id=call.data.get("user_id")),
                language="en",
                agent_id="conversation.lumogis",
                satellite_id=SATELLITE,
            )

        scoring = hass.async_create_task(score())
        result = await agent()
        await scoring
        if call.data.get("finish", True):
            becomes("idle")
        return {"speech": result.response.speech["plain"]["speech"]}

    async def learn(call: ServiceCall) -> None:
        hass.states.async_set(SWITCH, "on", {})
        await asyncio.sleep(0.05)
        hass.states.async_set(SWITCH, "off", {})

    hass.services.async_register(DOMAIN, "test_prepare", prepare)
    hass.services.async_register(DOMAIN, "test_say", say, supports_response="optional")
    hass.services.async_register(DOMAIN, "test_learn", learn)
    return True
