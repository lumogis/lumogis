# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Add Lumogis: the address of Core and a speaker token."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.config_entries import OptionsFlow
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import LumogisClient
from .const import CONF_TIMEOUT
from .const import CONF_TOKEN
from .const import CONF_URL
from .const import DEFAULT_TIMEOUT_S
from .const import DOMAIN
from .const import MAX_TIMEOUT_S
from .const import MIN_TIMEOUT_S


def _clean_url(raw: str) -> str | None:
    parts = urlsplit(raw.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc}{parts.path}".rstrip("/")


class LumogisConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url = _clean_url(user_input[CONF_URL])
            if url is None:
                errors[CONF_URL] = "invalid_url"
            else:
                client = LumogisClient(
                    async_get_clientsession(self.hass), url, user_input[CONF_TOKEN].strip()
                )
                error = await client.check(HA_VERSION)
                if error is None:
                    await self.async_set_unique_id(url)
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title="Lumogis",
                        data={CONF_URL: url, CONF_TOKEN: user_input[CONF_TOKEN].strip()},
                    )
                errors["base"] = error
        schema = vol.Schema({vol.Required(CONF_URL): str, vol.Required(CONF_TOKEN): str})
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Replace the speaker token; the stored one stays until the new one is accepted."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            token = user_input[CONF_TOKEN].strip()
            client = LumogisClient(
                async_get_clientsession(self.hass), entry.data[CONF_URL], token
            )
            error = await client.check(HA_VERSION)
            if error is None:
                # The entry's update listener reloads it.
                return self.async_update_and_abort(entry, data_updates={CONF_TOKEN: token})
            errors["base"] = error
        schema = vol.Schema({vol.Required(CONF_TOKEN): str})
        return self.async_show_form(step_id="reconfigure", data_schema=schema, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: Any) -> OptionsFlow:
        return LumogisOptionsFlow()


class LumogisOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        current = self.config_entry.options.get(CONF_TIMEOUT, DEFAULT_TIMEOUT_S)
        schema = vol.Schema(
            {
                vol.Required(CONF_TIMEOUT, default=current): vol.All(
                    int, vol.Range(min=MIN_TIMEOUT_S, max=MAX_TIMEOUT_S)
                )
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
