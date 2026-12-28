# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What Home Assistant knows about the voice of one utterance, for Lumogis to check.

Lumogis reads the voice and phone sensors from Home Assistant itself and never relies on what is
sent here alone. This module adds what only code inside Home Assistant can see: when the speaker
began to listen, when a voiceprint was last being learned, when the phones were last heard, and
whether Home Assistant keeps spoken answers as files.

Entities are found through the registry's unique ids, never by name:

* Voxprint: a speaker's voice sensor is ``<entry>-<satellite's registry id>``; a voiceprint is a
  ``<id>-enrolled`` sensor with a ``<id>-enrollment`` switch.
* Bermuda: any sensor's last report shows that Bermuda is alive.

Nothing here calls a service or changes a state, and nothing here can fail a turn: a claim that
cannot be built is left out, and Lumogis then answers as it does for a visitor.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import Any

from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import HomeAssistant
from homeassistant.core import State
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.storage import Store
from homeassistant.loader import async_get_loaded_integration
from homeassistant.util import dt as dt_util

from .const import MAX_CLAIM_BYTES
from .const import MAX_VOICE_WAIT_S

_LOGGER = logging.getLogger(__name__)

VOICE = "voxprint"
PRESENCE = "bermuda"
_ENROLLED = "-enrolled"
_ENROLLMENT = "-enrollment"
_NO_STATE = ("unknown", "unavailable")

_DATA = "lumogis_voice_watch"
_STORE_KEY = "lumogis.voice_enrolment"
_STORE_VERSION = 1


class VoiceWatch:
    """Remembers when each speaker began to listen and when each voiceprint was last learning.

    One per Home Assistant process. It keeps watching while the config entry reloads or is off,
    because an enrolment it missed would leave an old, trusted time behind.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._store: Store[dict[str, str]] = Store(hass, _STORE_VERSION, _STORE_KEY, private=True)
        self._listening: dict[str, datetime] = {}
        # Voxprint's own id of a voiceprint -> the last moment its switch may have been on.
        self._learning: dict[str, datetime] = {}
        self._stop: Any = None

    async def async_start(self, *, trust_stored: bool) -> None:
        """Watch. Stored times count only when Home Assistant is starting too: Voxprint cannot
        learn while Home Assistant is down, but it can while this component is not loaded."""
        self._stop = self._hass.bus.async_listen(
            EVENT_STATE_CHANGED, self._on_state, event_filter=self._wanted
        )
        stored: Any = None
        if trust_stored:
            try:
                stored = await self._store.async_load()
            except Exception as exc:  # noqa: BLE001 - unreadable: every voiceprint starts at now
                _LOGGER.warning("Could not read the voice enrolment times (%s)", type(exc).__name__)
        for key, value in (stored if isinstance(stored, dict) else {}).items():
            moment = dt_util.parse_datetime(value) if isinstance(value, str) else None
            if moment is not None and moment.tzinfo is not None:
                self._learning[key] = max(moment, self._learning.get(key, moment))
        for state in self._hass.states.async_all("switch"):
            if state.state == "on" and (key := self._voiceprint_of(state.entity_id)):
                self._learned(key)

    async def async_remove(self) -> None:
        if self._stop is not None:
            self._stop()
            self._stop = None
        await self._store.async_remove()

    @callback
    def _wanted(self, data: Any) -> bool:
        return str(data["entity_id"]).startswith(("switch.", "assist_satellite."))

    def _voiceprint_of(self, switch: str) -> str | None:
        row = er.async_get(self._hass).async_get(switch)
        if row is None or row.platform != VOICE or not row.unique_id.endswith(_ENROLLMENT):
            return None
        return row.unique_id.removesuffix(_ENROLLMENT)

    @callback
    def _on_state(self, event: Any) -> None:
        entity_id = event.data["entity_id"]
        old, new = event.data["old_state"], event.data["new_state"]
        if entity_id.startswith("assist_satellite."):
            if new is not None and new.state == "listening":
                self._listening[entity_id] = new.last_changed
            return
        if "on" in (old and old.state, new and new.state):
            if key := self._voiceprint_of(entity_id):
                self._learned(key)

    @callback
    def _learned(self, key: str) -> datetime:
        self._learning[key] = now = dt_util.utcnow()
        times = {k: v.isoformat() for k, v in self._learning.items()}
        self._hass.async_create_task(self._store.async_save(times), "lumogis voice enrolment")
        return now

    def listening_since(self, satellite_id: str) -> datetime | None:
        return self._listening.get(satellite_id)

    @callback
    def learning_times(self) -> dict[str, str]:
        """Count sensor -> last learning. A voiceprint seen for the first time counts as now."""
        return {
            row.entity_id: (self._learning.get(key) or self._learned(key)).isoformat()
            for row in er.async_get(self._hass).entities.values()
            if row.platform == VOICE
            and row.unique_id.endswith(_ENROLLED)
            and (key := row.unique_id.removesuffix(_ENROLLED))
        }


async def async_watch(hass: HomeAssistant) -> None:
    """Start watching, once per Home Assistant process. Never raises."""
    if _DATA in hass.data:
        return
    watch = hass.data[_DATA] = VoiceWatch(hass)
    try:
        await watch.async_start(trust_stored=not hass.is_running)
    except Exception as exc:  # noqa: BLE001 - conversation keeps working without voice claims
        _LOGGER.warning("Could not watch the voice sensors (%s)", type(exc).__name__)
        hass.data.pop(_DATA, None)


async def async_forget(hass: HomeAssistant) -> None:
    """The integration was removed: stop, and delete what was stored."""
    if (watch := hass.data.pop(_DATA, None)) is not None:
        await watch.async_remove()


def _voice_sensor(hass: HomeAssistant, satellite_id: str) -> str | None:
    registry = er.async_get(hass)
    satellite = registry.async_get(satellite_id)
    if satellite is None:
        return None
    found = [
        row.entity_id
        for row in registry.entities.values()
        if row.platform == VOICE and row.unique_id.endswith(f"-{satellite.id}")
    ]
    return found[0] if len(found) == 1 else None


def _presence_alive_at(hass: HomeAssistant) -> datetime | None:
    """When any Bermuda sensor last reported, also when it reported the same value again."""
    seen = [
        state.last_reported
        for row in er.async_get(hass).entities.values()
        if row.platform == PRESENCE
        and (state := hass.states.get(row.entity_id)) is not None
        and state.state != "unavailable"
        and not state.attributes.get("restored")
    ]
    return max(seen, default=None)


def _keeps_speech_files(hass: HomeAssistant) -> bool | None:
    value = getattr(hass.data.get("tts_manager"), "use_file_cache", None)
    return value if isinstance(value, bool) else None


async def _settled(hass: HomeAssistant, sensor: str) -> State | None:
    """The sensor's state, waiting briefly when the voice is still being scored."""

    def scoring() -> bool:
        state = hass.states.get(sensor)
        return state is not None and state.attributes.get("error") == "listening"

    if scoring():
        done = asyncio.Event()

        @callback
        def _changed(_event: Any) -> None:
            if not scoring():
                done.set()

        stop = async_track_state_change_event(hass, [sensor], _changed)
        try:
            async with asyncio.timeout(MAX_VOICE_WAIT_S):
                await done.wait()
        except TimeoutError:
            pass
        finally:
            stop()
    return hass.states.get(sensor)


def _runner_up(scores: Any, speaker: str | None) -> float | None:
    if not isinstance(scores, dict):
        return None
    others = [v for name, v in scores.items() if name != speaker and isinstance(v, (int, float))]
    return max(others, default=None)


async def async_claim(
    hass: HomeAssistant, satellite_id: str | None, user_id: str | None
) -> dict[str, Any] | None:
    """The claim for one utterance, or None. A signed-in user typed it: that is no voice."""
    if satellite_id is None or user_id is not None:
        return None
    try:
        return await _claim(hass, satellite_id)
    except Exception as exc:  # noqa: BLE001 - a turn without a claim is a household turn
        _LOGGER.warning("Could not describe the voice of this request (%s)", type(exc).__name__)
        return None


async def _claim(hass: HomeAssistant, satellite_id: str) -> dict[str, Any] | None:
    watch: VoiceWatch | None = hass.data.get(_DATA)
    sensor = _voice_sensor(hass, satellite_id)
    if watch is None or sensor is None:
        return None
    # Read before the wait: a new utterance during it must not lend this one its start.
    listening = watch.listening_since(satellite_id)
    began = hass.loop.time()
    state = await _settled(hass, sensor)
    if state is None:
        return None
    a = state.attributes
    speaker = None if state.state in _NO_STATE else state.state
    alive = _presence_alive_at(hass)
    claim = {
        "source": VOICE,
        "voice_source_version": str(async_get_loaded_integration(hass, VOICE).version),
        "satellite_id": satellite_id,
        "speaker": speaker,
        "ha_person": a.get("person"),
        "score": a.get("score"),
        "runner_up_score": _runner_up(a.get("scores"), speaker),
        "speech_seconds": a.get("speech_s"),
        "error": a.get("error"),
        "observed_at": state.last_updated.isoformat(),
        "listening_started_at": listening.isoformat() if listening else None,
        "voice_wait_ms": int((hass.loop.time() - began) * 1000),
        "tts_disk_cache": _keeps_speech_files(hass),
        "presence_alive_at": alive.isoformat() if alive else None,
        "enrolment_last_on": watch.learning_times(),
    }
    claim = {k: v for k, v in claim.items() if v is not None}
    return claim if len(json.dumps(claim)) <= MAX_CLAIM_BYTES else None
