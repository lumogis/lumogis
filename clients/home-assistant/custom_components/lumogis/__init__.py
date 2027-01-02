# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Lumogis as a Home Assistant conversation agent and voice.

Home Assistant keeps handling exact device commands itself. A sentence it does
not match goes to Lumogis Core as text, and Lumogis answers with text.
An assistant can also speak in Lumogis's voice (``tts.py``).
It also warns in Repairs when Assist can say who is home.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from . import automations
from . import exposure
from . import voice_claim
from .api import LumogisClient
from .const import CONF_TOKEN
from .const import CONF_URL

PLATFORMS = [Platform.CONVERSATION, Platform.TTS]

type LumogisConfigEntry = ConfigEntry[LumogisClient]


async def async_setup_entry(hass: HomeAssistant, entry: LumogisConfigEntry) -> bool:
    entry.runtime_data = LumogisClient(
        async_get_clientsession(hass), entry.data[CONF_URL], entry.data[CONF_TOKEN]
    )
    await voice_claim.async_watch(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    exposure.async_start(hass, entry)
    automations.async_setup(hass)
    entry.async_on_unload(entry.add_update_listener(_reload))
    return True


async def _reload(hass: HomeAssistant, entry: LumogisConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: LumogisConfigEntry) -> bool:
    automations.async_unload(hass, entry)
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: LumogisConfigEntry) -> None:
    await voice_claim.async_forget(hass)
