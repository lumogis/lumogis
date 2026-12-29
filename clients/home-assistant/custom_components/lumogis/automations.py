# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``lumogis.save_automation``: add one automation that a member saved in Lumogis (ADR 454).

Every Home Assistant account may call a service, so the call carries a one-time number only.
The automation is fetched from Lumogis with the component's own token, checked by
``automation_rules`` and Home Assistant, added to the end of ``automations.yaml`` and loaded
by itself. The one service called here is ``automation.reload``.

Logs hold the result only: no name, alias or number.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import os
import stat
from pathlib import Path

import voluptuous as vol
from homeassistant.components.automation.config import async_validate_config_item
from homeassistant.config import AUTOMATION_CONFIG_PATH
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.core import ServiceCall
from homeassistant.core import ServiceResponse
from homeassistant.core import SupportsResponse
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry
from homeassistant.helpers import device_registry
from homeassistant.helpers import entity_registry
from homeassistant.util.file import write_utf8_file_atomic
from homeassistant.util.yaml import Secrets
from homeassistant.util.yaml import dump
from homeassistant.util.yaml import load_yaml

from . import automation_rules as rules
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

SERVICE = "save_automation"
_SCHEMA = vol.Schema({vol.Required("ticket"): vol.All(str, vol.Length(min=43, max=43))})
_AGAIN = 2  # how often to start over when the file changed while we worked
_LOCK = asyncio.Lock()  # one save at a time, however many entries there are


@callback
def async_setup(hass: HomeAssistant) -> None:
    """One service for all entries; which of them it asks is decided when it is called."""

    async def save(call: ServiceCall) -> ServiceResponse:
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        payload = await _fetch(entries, call.data["ticket"])
        if payload is None:
            result = "no_ticket"
        else:
            async with _LOCK:
                result = await _save(hass, payload)
        _LOGGER.info("Lumogis save_automation: %s", result)
        return {"result": result}

    hass.services.async_register(
        DOMAIN, SERVICE, save, schema=_SCHEMA, supports_response=SupportsResponse.ONLY
    )


async def _fetch(entries: list[ConfigEntry], ticket: str) -> dict | None:
    """Ask every Lumogis at once: the one that knows the number answers, and an unreachable
    one does not hold it up."""
    tasks = [asyncio.ensure_future(e.runtime_data.fetch_automation(ticket)) for e in entries]
    try:
        for done in asyncio.as_completed(tasks):
            if (payload := await done) is not None:
                return payload
        return None
    finally:
        for task in tasks:
            task.cancel()


@callback
def async_unload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """The service goes with the last loaded entry."""
    others = hass.config_entries.async_loaded_entries(DOMAIN)
    if not any(other.entry_id != entry.entry_id for other in others):
        hass.services.async_remove(DOMAIN, SERVICE)


def _device(hass: HomeAssistant, entity_id: str) -> rules.Device | None:
    """What the house says of an entity now, with its device's and room's name."""
    state = hass.states.get(entity_id)
    if state is None:
        return None
    attributes = state.attributes
    entry = entity_registry.async_get(hass).async_get(entity_id)
    device = None
    if entry is not None and entry.device_id:
        device = device_registry.async_get(hass).async_get(entry.device_id)
    area_id = entry.area_id if entry is not None else None
    area_id = area_id or (device.area_id if device is not None else None)
    area = area_registry.async_get(hass).async_get_area(area_id) if area_id else None
    return rules.Device(
        attributes.get("device_class"),
        "entity_id" in attributes,
        str(attributes.get("friendly_name") or ""),
        str((device.name_by_user or device.name) if device is not None else ""),
        area.name if area is not None else "",
        state.state == STATE_UNAVAILABLE,
    )


async def _save(hass: HomeAssistant, payload: dict) -> str:
    """``saved``, ``already``, ``refused``, ``not_editable``, ``not_loaded`` or ``failed``."""

    def device(entity_id: str) -> rules.Device | None:
        return _device(hass, entity_id)

    fahrenheit = hass.config.units.temperature_unit == UnitOfTemperature.FAHRENHEIT
    try:
        item = rules.build(payload, device, fahrenheit=fahrenheit)
        # It renames keys in place, so it gets a copy.
        await async_validate_config_item(hass, item["id"], copy.deepcopy(item))
    except (rules.Refused, vol.Invalid, HomeAssistantError):
        return "refused"

    path = hass.config.path(AUTOMATION_CONFIG_PATH)
    secrets = Secrets(Path(hass.config.config_dir))
    try:
        outcome, before, after = await hass.async_add_executor_job(_add, path, secrets, item)
    except rules.NotEditable:
        return "not_editable"
    except (OSError, HomeAssistantError, UnicodeError):
        _LOGGER.warning("Lumogis could not edit %s", AUTOMATION_CONFIG_PATH)
        return "not_editable"
    if outcome == "present":
        if _loaded(hass, item["id"]):
            return "already"
        await _reload(hass, item["id"])
        return "already" if _loaded(hass, item["id"]) else "not_loaded"

    await _reload(hass, item["id"])
    try:
        kept = await hass.async_add_executor_job(_holds, path, secrets, item["id"])
    except (OSError, HomeAssistantError, UnicodeError):
        return "failed"
    if kept and _loaded(hass, item["id"]):
        return "saved"
    try:
        removed = await hass.async_add_executor_job(_take_back, path, before, after)
    except OSError:
        removed = False
    if not removed:
        return "failed"
    await _reload(hass, item["id"])
    return "not_loaded"


def _loaded(hass: HomeAssistant, automation_id: str) -> bool:
    return any(
        state.attributes.get("id") == automation_id and state.state != STATE_UNAVAILABLE
        for state in hass.states.async_all("automation")
    )


async def _reload(hass: HomeAssistant, automation_id: str) -> None:
    """Load this one automation, as Home Assistant's own editor does."""
    try:
        await hass.services.async_call("automation", "reload", {"id": automation_id}, blocking=True)
    except (HomeAssistantError, vol.Invalid):
        _LOGGER.warning("Lumogis could not reload an automation")


# -- the file, in an executor thread --------------------------------------------------------


def _read(path: str) -> bytes | None:
    try:
        with open(path, "rb") as file:
            return file.read()
    except FileNotFoundError:
        return None


def _load(path: str, secrets: Secrets) -> list:
    """The automations of the file, read the way Home Assistant reads them."""
    try:
        got = load_yaml(path, secrets)
    except FileNotFoundError:
        return []
    if not got:
        return []
    if not isinstance(got, list):
        raise rules.NotEditable
    return list(got)


def _holds(path: str, secrets: Secrets, automation_id: str) -> bool:
    return any(isinstance(a, dict) and a.get("id") == automation_id for a in _load(path, secrets))


def _add(path: str, secrets: Secrets, item: dict) -> tuple[str, bytes | None, bytes]:
    """``("added", before, after)``, or ``("present", None, b"")`` when the id is there."""
    block = dump([item]).encode()
    real = os.path.realpath(path)  # a link stays a link: its target is what gets written
    for _ in range(_AGAIN + 1):
        before = _read(path)
        old = _load(path, secrets)
        if any(isinstance(a, dict) and a.get("id") == item["id"] for a in old):
            return "present", None, b""
        after = rules.append(before or b"", block, empty=not old)
        # Beside the file, so that "!include" and secrets resolve as they do there.
        trial = f"{path}.lumogis-new"
        try:
            write_utf8_file_atomic(trial, after, private=True, mode="wb")
            if _load(trial, secrets) != [*old, item]:
                raise rules.NotEditable
        except HomeAssistantError as err:
            raise rules.NotEditable from err
        finally:
            if os.path.exists(trial):
                os.remove(trial)
        if _read(path) == before:
            _write(real, after)
            return "added", before, after
    raise rules.NotEditable


def _take_back(path: str, before: bytes | None, after: bytes) -> bool:
    current = _read(path)
    if current is None:
        return True
    real = os.path.realpath(path)
    if before is None and current == after:
        os.remove(real)
        return True
    restored = rules.take_back(current, before or b"", after)
    if restored is None:
        return False
    _write(real, restored)
    return True


def _write(path: str, data: bytes) -> None:
    """Atomically, and the file keeps the mode it had. A file only its owner may read is that
    from the first byte."""
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
    except FileNotFoundError:
        mode = None
    private = mode is not None and not mode & 0o077
    write_utf8_file_atomic(path, data, private=private, mode="wb")
    if mode is not None:
        os.chmod(path, mode)
