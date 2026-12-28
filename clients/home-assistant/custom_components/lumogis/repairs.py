# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The fix of the people issue: remove them from Assist's Expose list (LUM-1120).

Home Assistant imports this module only through the repairs platform. Only the
admin's submit here writes; nothing else in the component changes exposure.
"""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.components.repairs import ConfirmRepairFlow
from homeassistant.components.repairs import RepairsFlow
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult

from . import exposure
from .const import ASSISTANT
from .const import ISSUE_PEOPLE

_LOGGER = logging.getLogger(__name__)


class UnexposePeopleFlow(RepairsFlow):
    """One confirm step; submitting removes the listed entities from Assist."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        # Recomputed both times: the issue's own data may be stale.
        try:
            ids = exposure.exposed_personal(self.hass)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("Could not list what Assist can read (%s)", type(exc).__name__)
            if user_input is not None:  # never report success for a change that was not made
                return self.async_abort(reason="cannot_unexpose")
            ids = []
        if user_input is None:
            return self.async_show_form(
                step_id="confirm",
                data_schema=vol.Schema({}),
                description_placeholders={"entities": exposure.names_for(ids)},
            )
        from homeassistant.components.homeassistant.exposed_entities import async_expose_entity

        try:
            for eid in ids:
                async_expose_entity(self.hass, ASSISTANT, eid, False)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("Could not remove them from Assist (%s)", type(exc).__name__)
            return self.async_abort(reason="cannot_unexpose")
        exposure.async_check(self.hass)  # deletes the issue when nothing is left
        return self.async_create_entry(data={})


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, str | int | float | None] | None
) -> RepairsFlow:
    if issue_id == ISSUE_PEOPLE:
        return UnexposePeopleFlow()
    return ConfirmRepairFlow()
