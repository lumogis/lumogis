# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Warns in Repairs when Assist can say who is home (LUM-1120).

Home Assistant answers "who is home" and "is anyone in the kitchen" itself for
anything exposed to Assist, so anyone at a speaker could ask. This module only
reads: it lists the exposed people, trackers and presence sensors
(``people.py``) and raises one Repairs issue. The one write, removing them from
Assist's Expose list, is the admin's submit in ``repairs.py``.

Everything under ``homeassistant.components.homeassistant`` is imported inside
the functions that use it, so a release that moves it cannot fail the import of
this module. ``async_start`` never raises: whatever Home Assistant moved, the
conversation platform keeps working and the issue says the check could not run.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.start import async_at_started

from . import people
from .const import ASSISTANT
from .const import DOMAIN
from .const import ISSUE_PEOPLE
from .const import ISSUE_UNCHECKED

_LOGGER = logging.getLogger(__name__)

# Folds the registry updates Home Assistant fires at start-up into one check.
_COOLDOWN_S = 2


def _store(hass: HomeAssistant) -> Any:
    """Home Assistant's exposed-entities store, if this release still has the helpers we use."""
    from homeassistant.components.homeassistant.const import DATA_EXPOSED_ENTITIES
    from homeassistant.components.homeassistant.exposed_entities import (  # noqa: F401
        async_expose_entity,
    )
    from homeassistant.components.homeassistant.exposed_entities import (  # noqa: F401
        async_listen_entity_updates,
    )

    store = hass.data[DATA_EXPOSED_ENTITIES]
    if not hasattr(store, "async_get_should_expose"):
        raise AttributeError("async_get_should_expose")
    return store


def exposed_personal(hass: HomeAssistant) -> list[str]:
    """The sorted ids of every person, tracker or presence sensor Assist can read.

    Read-only on purpose: ``async_get_should_expose`` never stores anything. The
    module-level ``async_should_expose`` stores a default for every entity it is
    asked about and fires a registry update, so it would write the household's
    settings and wake this check's own listener.
    """
    store = _store(hass)
    registry = er.async_get(hass)
    exposed: list[str] = []
    for state in hass.states.async_all():
        eid = state.entity_id
        row = registry.async_get(eid)
        # The household's override first, then the integration's, then (no registry row) the state.
        device_class = (
            (row.device_class or row.original_device_class) if row is not None else None
        ) or state.attributes.get("device_class")
        facts = people.EntityFacts(
            entity_id=eid,
            platform=row.platform if row is not None else None,
            device_class=device_class,
            name=state.name,
        )
        if people.is_personal(facts) and store.async_get_should_expose(ASSISTANT, eid):
            exposed.append(eid)
    return sorted(exposed)


def names_for(ids: list[str]) -> str:
    return people.names_line(ids[: people.MAX_LISTED], len(ids))


def _unchecked(hass: HomeAssistant) -> None:
    try:
        ir.async_create_issue(
            hass,
            DOMAIN,
            ISSUE_UNCHECKED,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_UNCHECKED,
        )
    except Exception as exc:  # noqa: BLE001 - the check must never break setup
        _LOGGER.warning("Could not raise the Repairs issue (%s)", type(exc).__name__)


@callback
def async_check(hass: HomeAssistant) -> None:
    """Raise the people issue when Assist can read people, and clear it when it cannot."""
    try:
        ids = exposed_personal(hass)
    except (ImportError, AttributeError, KeyError):
        _unchecked(hass)
        return
    except Exception as exc:  # noqa: BLE001 - the check must never break setup
        _LOGGER.warning("Could not check what Assist can read (%s)", type(exc).__name__)
        _unchecked(hass)
        return
    try:
        ir.async_delete_issue(hass, DOMAIN, ISSUE_UNCHECKED)
        if not ids:
            ir.async_delete_issue(hass, DOMAIN, ISSUE_PEOPLE)
            return
        ir.async_create_issue(
            hass,
            DOMAIN,
            ISSUE_PEOPLE,
            is_fixable=True,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_PEOPLE,
            translation_placeholders={"entities": names_for(ids)},
            data={"entity_ids": ids},
        )
    except Exception as exc:  # noqa: BLE001 - the check must never break setup
        _LOGGER.warning("Could not update the Repairs issue (%s)", type(exc).__name__)


def _delete_issues(hass: HomeAssistant) -> None:
    for issue_id in (ISSUE_PEOPLE, ISSUE_UNCHECKED):
        try:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("Could not delete a Repairs issue (%s)", type(exc).__name__)


@callback
def async_start(hass: HomeAssistant, entry: Any) -> None:
    """Check at start and whenever the Expose list or the entity registry changes. Never raises."""
    try:
        # Registered first, so it runs last: removing the integration leaves no stale issue.
        entry.async_on_unload(lambda: _delete_issues(hass))

        from homeassistant.components.homeassistant.exposed_entities import (
            async_listen_entity_updates,
        )

        @callback
        def _run() -> None:
            async_check(hass)

        debouncer = Debouncer(hass, _LOGGER, cooldown=_COOLDOWN_S, immediate=False, function=_run)
        entry.async_on_unload(debouncer.async_shutdown)
        entry.async_on_unload(
            async_listen_entity_updates(hass, ASSISTANT, debouncer.async_schedule_call)
        )

        @callback
        def _on_registry(_event: Any) -> None:
            debouncer.async_schedule_call()

        entry.async_on_unload(hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, _on_registry))

        @callback
        def _started(_hass: HomeAssistant) -> None:
            async_check(hass)

        entry.async_on_unload(async_at_started(hass, _started))
    except Exception as exc:  # noqa: BLE001 - whatever Home Assistant moved, setup goes on
        _LOGGER.warning("Could not watch what Assist can read (%s)", type(exc).__name__)
        _unchecked(hass)
