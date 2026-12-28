# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Lumogis as a conversation agent.

The entity declares no features, runs no tools and calls no Home Assistant
service: Home Assistant answers exact commands itself, and what it does not
match comes here as text. Lumogis answers with text.
"""

from __future__ import annotations

import re
from typing import Any

from homeassistant.components import conversation
from homeassistant.components.conversation import ChatLog
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import voice_claim
from .api import LumogisClient
from .const import CONF_TIMEOUT
from .const import CONTRACT_VERSION
from .const import DEFAULT_TIMEOUT_S

_AREA = re.compile(r"^[a-z0-9_]+$")
_SATELLITE = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([LumogisConversationEntity(entry)])


class LumogisConversationEntity(conversation.ConversationEntity):
    _attr_has_entity_name = False
    _attr_name = "Lumogis"

    def __init__(self, entry: ConfigEntry) -> None:
        self._entry = entry
        self._attr_unique_id = entry.entry_id

    @property
    def supported_languages(self) -> str:
        return MATCH_ALL

    def _client(self) -> LumogisClient:
        return self._entry.runtime_data

    def _area_for(self, device_id: str | None, satellite_id: str | None) -> str | None:
        """The area of the speaker, from Home Assistant's own registries (a hint to Core)."""
        area_id = None
        if satellite_id and (ent := er.async_get(self.hass).async_get(satellite_id)):
            area_id = ent.area_id
            device_id = device_id or ent.device_id
        if area_id is None and device_id and (dev := dr.async_get(self.hass).async_get(device_id)):
            area_id = dev.area_id
        return area_id if area_id and _AREA.match(area_id) else None

    def _payload(
        self,
        user_input: conversation.ConversationInput,
        conversation_id: str,
        timeout_s: int,
        claim: dict[str, Any] | None,
    ) -> dict[str, Any]:
        satellite_id = user_input.satellite_id
        payload: dict[str, Any] = {
            "v": CONTRACT_VERSION,
            "text": user_input.text,
            "conversation_id": conversation_id,
            "language": user_input.language,
            "timeout_s": timeout_s,
        }
        optional = {
            "device_id": user_input.device_id,
            "satellite_id": satellite_id
            if satellite_id and _SATELLITE.match(satellite_id)
            else None,
            "area_id": self._area_for(user_input.device_id, satellite_id),
            "speaker_claim": claim,
        }
        payload.update({k: v for k, v in optional.items() if v is not None})
        return payload

    async def _async_handle_message(
        self, user_input: conversation.ConversationInput, chat_log: ChatLog
    ) -> conversation.ConversationResult:
        timeout_s = int(self._entry.options.get(CONF_TIMEOUT, DEFAULT_TIMEOUT_S))
        claim = await voice_claim.async_claim(
            self.hass, user_input.satellite_id, user_input.context.user_id
        )
        payload = self._payload(user_input, chat_log.conversation_id, timeout_s, claim)
        speech = await self._client().converse(payload, timeout_s)
        chat_log.async_add_assistant_content_without_tools(
            conversation.AssistantContent(agent_id=user_input.agent_id, content=speech)
        )
        return conversation.async_get_result_from_chat_log(user_input, chat_log)
