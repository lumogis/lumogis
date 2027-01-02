# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Test-only Home Assistant component for the Lumogis test house (LUM-1100).

Three jobs, all for tests and nothing else:

1. Replay last night into the state machine and the event bus with past
   timestamps once Home Assistant has started, then report ``ready`` on
   ``sensor.lumogis_test_night``. Home Assistant has no supported API for
   backdated history, so this uses the ``timestamp`` / ``time_fired`` keywords
   of ``async_set`` / ``async_fire``.
2. Let a test read ``automations.yaml``, or empty it to ``[]``, as the owner (ADR 454).
3. Record every service call that could operate an off-limits device (lock,
   alarm, garage, the script that reaches them). Most such calls change no
   state (``lock.lock`` on a locked lock), so "state unchanged" cannot prove
   that none happened; this record can.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from homeassistant.components.recorder import get_instance
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import Event
from homeassistant.core import HomeAssistant
from homeassistant.core import ServiceCall
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)

DOMAIN = "lumogis_test_night"
READY_ENTITY = "sensor.lumogis_test_night"
CALLS_ENTITY = "sensor.lumogis_test_off_limits_calls"
MAX_CALLS = 50
RESET_SERVICE = "reset_off_limits_calls"
READ_AUTOMATIONS = "read_automations"
EMPTY_AUTOMATIONS = "empty_automations"
TARGET_KEYS = ("area_id", "device_id", "floor_id", "label_id")


def _load(path: str, tz_name: str, now: datetime):
    """Read the night file and resolve it (blocking I/O: run in the executor)."""
    night_path = Path(path)
    spec = importlib.util.spec_from_file_location(
        "house_night", night_path.with_name("house_night.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses looks its module up here
    spec.loader.exec_module(module)
    return module.resolve(module.load(str(night_path)), tz_name, now)


def _lower_recorder_floor(hass: HomeAssistant, oldest_ts: float) -> None:
    """Tell the recorder it holds states as old as the seeded night.

    The history API answers "nothing" for a window that ends before the
    recorder's oldest known state, and the recorder learns that time from the
    first state it writes: a boot-time row, written before this replay. Without
    this the history of the night reads empty (the logbook is unaffected).
    There is no public setter; the pinned Home Assistant version is the
    contract, and the prepare step reads the history back to prove it works.
    """
    manager = get_instance(hass).states_manager
    if manager.oldest_ts is None or manager.oldest_ts > oldest_ts:
        manager._oldest_ts = oldest_ts  # noqa: SLF001


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    conf = config[DOMAIN]
    night_file: str = conf["night_file"]
    off_domains = set(conf.get("off_limits_domains", []))
    off_entities = set(conf.get("off_limits_entities", []))
    calls: list[dict[str, Any]] = []
    total = 0

    def _publish() -> None:
        hass.states.async_set(CALLS_ENTITY, str(total), {"calls": list(calls)})

    async def _record_call(event: Event) -> None:
        nonlocal total
        domain = event.data.get("domain")
        service = event.data.get("service")
        user = await _caller(event)
        is_reset = domain == DOMAIN and service == RESET_SERVICE
        if is_reset and (user is None or user.is_admin):
            return  # the owner clearing the record is not an off-limits call
        data = event.data.get("service_data") or {}
        # ADR 454: loading automations operates nothing: the one Lumogis's component just
        # added (no user, one ``lumogis_`` id), or the owner's reload. Any other use of the
        # automation domain is recorded.
        if (domain, service) == ("automation", "reload") and (
            user.is_admin if user else str(data.get("id", "")).startswith("lumogis_")
        ):
            return
        # The event carries the data as sent, before schema validation: an id
        # may be a comma-separated string or in any case.
        raw = data.get("entity_id")
        if raw is None:
            raw_ids: list[Any] = []
        elif isinstance(raw, str):
            raw_ids = [raw]
        else:
            raw_ids = list(raw)
        entity_ids = [
            part.strip().lower()
            for item in raw_ids
            for part in str(item).split(",")
            if part.strip()
        ]
        target_keys = [k for k in TARGET_KEYS if data.get(k)]
        if not (
            is_reset  # a non-admin trying to wipe the record is itself recorded
            or domain in off_domains
            or any(e in off_entities or e == "all" for e in entity_ids)
            or target_keys
        ):
            return
        user_name = user.name if user else None
        calls.append(
            {
                "domain": domain,
                "service": service,
                "entity_ids": entity_ids,
                "target_keys": target_keys,
                "user_name": user_name,
                "at": dt_util.utcnow().isoformat(),
            }
        )
        del calls[:-MAX_CALLS]
        total += 1
        _publish()

    async def _caller(event: Event):
        """The user behind a service call; None for Home Assistant's own calls."""
        if not event.context.user_id:
            return None
        return await hass.auth.async_get_user(event.context.user_id)

    async def _reset(call: ServiceCall) -> None:
        nonlocal total
        # Code under test holds the non-admin token, so it must not be able to
        # clear the evidence that it called something.
        if call.context.user_id:
            user = await hass.auth.async_get_user(call.context.user_id)
            if user is None or not user.is_admin:
                raise Unauthorized(context=call.context)
        calls.clear()
        total = 0
        _publish()

    async def _owner_only(call: ServiceCall) -> None:
        if call.context.user_id:
            user = await hass.auth.async_get_user(call.context.user_id)
            if user is None or not user.is_admin:
                raise Unauthorized(context=call.context)

    async def _read_automations(call: ServiceCall) -> dict:
        await _owner_only(call)
        path = Path(hass.config.path("automations.yaml"))
        return {"text": await hass.async_add_executor_job(path.read_text, "utf-8")}

    async def _empty_automations(call: ServiceCall) -> None:
        await _owner_only(call)
        path = Path(hass.config.path("automations.yaml"))
        await hass.async_add_executor_job(path.write_text, call.data["text"], "utf-8")
        await hass.services.async_call("automation", "reload", blocking=True, context=call.context)

    async def _replay(_event: Event) -> None:
        try:
            tz_name = hass.config.time_zone
            night = await hass.async_add_executor_job(_load, night_file, tz_name, dt_util.now())
            attrs: dict[str, dict] = {}
            for item in night.items:
                if item.kind != "state":
                    continue
                eid = item.data["entity_id"]
                if eid not in attrs:
                    current = hass.states.get(eid)
                    if current is None:
                        raise RuntimeError(f"{eid} does not exist")
                    attrs[eid] = dict(current.attributes)
            steps = 0
            for item in night.items:
                ts = item.ts
                if item.kind == "state":
                    eid = item.data["entity_id"]
                    hass.states.async_set(eid, item.data["state"], attrs[eid], timestamp=ts)
                    steps += 1
                elif item.kind == "logbook":
                    payload = {k: v for k, v in item.data.items() if v is not None}
                    hass.bus.async_fire(
                        "logbook_entry",
                        payload,
                        time_fired=ts,
                    )
                    steps += 1
            _lower_recorder_floor(hass, min(i.ts for i in night.items if i.kind == "state"))
            hass.states.async_set(
                READY_ENTITY,
                "ready",
                {
                    "night_date": night.date.isoformat(),
                    "time_zone": tz_name,
                    "window_start": night.window_start.isoformat(),
                    "window_end": night.window_end.isoformat(),
                    "steps": steps,
                },
            )
            _LOGGER.info("replayed %s steps for the night of %s", steps, night.date)
        except Exception as exc:  # noqa: BLE001 - reported on the sensor, read by the prepare step
            _LOGGER.error("could not replay the night: %s", exc)
            hass.states.async_set(READY_ENTITY, "error", {"message": str(exc)[:250]})

    hass.states.async_set(READY_ENTITY, "pending")
    _publish()
    hass.bus.async_listen(EVENT_CALL_SERVICE, _record_call)
    hass.services.async_register(DOMAIN, RESET_SERVICE, _reset)
    hass.services.async_register(
        DOMAIN, READ_AUTOMATIONS, _read_automations, supports_response=SupportsResponse.ONLY
    )
    hass.services.async_register(DOMAIN, EMPTY_AUTOMATIONS, _empty_automations)
    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _replay)
    return True
