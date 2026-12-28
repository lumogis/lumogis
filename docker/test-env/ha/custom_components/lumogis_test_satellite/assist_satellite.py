# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The stand-in satellite entity (LUM-907). Tests only."""

from __future__ import annotations

from typing import Any

from homeassistant.components.assist_satellite import AssistSatelliteConfiguration
from homeassistant.components.assist_satellite import AssistSatelliteEntity
from homeassistant.components.assist_satellite import AssistSatelliteEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

SENSOR = "sensor.lumogis_test_announcements"


async def async_setup_platform(
    hass: HomeAssistant,
    config: Any,
    async_add_entities: AddEntitiesCallback,
    discovery_info: Any = None,
) -> None:
    hass.states.async_set(SENSOR, "0", {"announcements": []})
    async_add_entities([TestSatellite()])


class TestSatellite(AssistSatelliteEntity):
    __test__ = False  # not a pytest class

    _attr_name = "Test kitchen"
    _attr_unique_id = "lumogis_test_kitchen"
    _attr_supported_features = AssistSatelliteEntityFeature.ANNOUNCE

    def async_get_configuration(self) -> AssistSatelliteConfiguration:
        return AssistSatelliteConfiguration(
            available_wake_words=[], active_wake_words=[], max_active_wake_words=0
        )

    async def async_set_configuration(self, config: AssistSatelliteConfiguration) -> None:
        return None

    def on_pipeline_event(self, event: Any) -> None:
        return None

    async def async_internal_announce(
        self,
        message: str | None = None,
        media_id: str | None = None,
        preannounce: bool = True,
        preannounce_media_id: str | None = None,
    ) -> None:
        """Record the announcement. No audio: there is no text-to-speech engine in the fixture."""
        state = self.hass.states.get(SENSOR)
        seen = list(state.attributes.get("announcements", [])) if state else []
        seen.append({"message": message, "media_id": media_id, "at": dt_util.utcnow().isoformat()})
        self.hass.states.async_set(SENSOR, str(len(seen)), {"announcements": seen})
