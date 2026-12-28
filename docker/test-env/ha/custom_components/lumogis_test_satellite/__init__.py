# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Test-only stand-in for a voice satellite (LUM-907).

Adds ``assist_satellite.test_kitchen`` to the test house. It plays nothing: each
announcement Home Assistant hands it is recorded on
``sensor.lumogis_test_announcements`` (attribute ``announcements``), so a test can
prove that a call with the household's user token reached a speaker.
"""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers.discovery import async_load_platform
from homeassistant.helpers.typing import ConfigType

DOMAIN = "lumogis_test_satellite"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    hass.async_create_task(async_load_platform(hass, "assist_satellite", DOMAIN, {}, config))
    return True
