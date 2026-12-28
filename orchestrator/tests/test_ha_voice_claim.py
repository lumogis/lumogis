# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``voice_claim.py`` of the Home Assistant component against stub modules (LUM-1111).

Home Assistant is not in the test image; ``test_ha_voice_claim_live.py`` runs the same file in a
real one. These hold the rules that must not quietly change: when stored enrolment times count,
that a missing piece never becomes a claim, and that nothing here can fail a turn.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from types import SimpleNamespace

import pytest
from tests.test_ha_component_static import COMP

NOW = datetime(2026, 12, 23, 8, 0, tzinfo=timezone.utc)
OLD = NOW - timedelta(days=30)
SAT, VOICE = "assist_satellite.kitchen", "sensor.stimme"
COUNT, SWITCH, PHONE = "sensor.anna_count", "switch.anna_learn", "sensor.anna_area"
PKG = "lumogis_voice_test"


def row(entity_id, platform, unique_id, rid="r"):
    return SimpleNamespace(entity_id=entity_id, platform=platform, unique_id=unique_id, id=rid)


def state(entity_id, value, when=NOW, **attributes):
    return SimpleNamespace(
        entity_id=entity_id, state=value, attributes=attributes,
        last_changed=when, last_updated=when, last_reported=when,
    )  # fmt: skip


class Hass:
    def __init__(self, *, running: bool) -> None:
        self.is_running = running
        self.stored = None
        self.saved: list[dict] = []
        self.removed = False
        rows = [
            row(SAT, "esphome", "mac", "satreg"),
            row(VOICE, "voxprint", "entry-satreg"),
            row(COUNT, "voxprint", "anna-enrolled"),
            row(SWITCH, "voxprint", "anna-enrollment"),
            row("switch.lamp", "hue", "x-enrollment"),
            row(PHONE, "bermuda", "irk"),
        ]
        self.registry = SimpleNamespace(
            entities={r.entity_id: r for r in rows},
            async_get=lambda eid: self.registry.entities.get(eid),
        )
        found = [
            state(SAT, "processing"),
            state(VOICE, "Anna", person="person.anna", score=0.78,
                  scores={"Anna": 0.78, "Ben": 0.41, "Cleo": 0.2}, speech_s=2.6, error=None),
            state(PHONE, "Kitchen"),
        ]  # fmt: skip
        self.all = {s.entity_id: s for s in found}
        self.states = SimpleNamespace(
            get=self.all.get,
            async_all=lambda domain: [s for e, s in self.all.items() if e.startswith(domain + ".")],
        )
        self.listeners: list = []
        self.bus = SimpleNamespace(async_listen=self._listen)
        self.data = {"tts_manager": SimpleNamespace(use_file_cache=False)}
        self.version = "0.1.1"

    @property
    def loop(self):
        return asyncio.get_running_loop()

    def _listen(self, event, cb, event_filter):
        self.listeners.append((cb, event_filter))
        return self.listeners.clear

    def async_create_task(self, coro, name=None):
        return asyncio.get_running_loop().create_task(coro)

    def fire(self, entity_id, old, new):
        data = {"entity_id": entity_id, "old_state": old, "new_state": new}
        for cb, wanted in list(self.listeners):
            if wanted(data):
                cb(SimpleNamespace(data=data))


@pytest.fixture
def vc(monkeypatch):
    class Store:
        def __init__(self, hass, version, key, private=False):
            self.hass = hass

        async def async_load(self):
            if isinstance(self.hass.stored, Exception):
                raise self.hass.stored
            return self.hass.stored

        async def async_save(self, data):
            self.hass.saved.append(data)

        async def async_remove(self):
            self.hass.removed = True

    def parse(value):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None

    contents = {
        "homeassistant": {},
        "homeassistant.const": {"EVENT_STATE_CHANGED": "state_changed"},
        "homeassistant.core": {"HomeAssistant": object, "State": object, "callback": lambda f: f},
        "homeassistant.helpers": {},
        "homeassistant.helpers.entity_registry": {"async_get": lambda hass: hass.registry},
        "homeassistant.helpers.event": {
            "async_track_state_change_event": lambda hass, ids, cb: lambda: None
        },
        "homeassistant.helpers.storage": {
            "Store": type("S", (Store,), {"__class_getitem__": None})
        },
        "homeassistant.loader": {
            "async_get_loaded_integration": lambda hass, d: SimpleNamespace(version=hass.version)
        },
        "homeassistant.util": {},
        "homeassistant.util.dt": {"utcnow": lambda: NOW, "parse_datetime": parse},
    }
    for name, attrs in contents.items():
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, mod)
    m = sys.modules
    m["homeassistant.helpers"].entity_registry = m["homeassistant.helpers.entity_registry"]
    m["homeassistant.util"].dt = m["homeassistant.util.dt"]
    pkg = types.ModuleType(PKG)
    pkg.__path__ = [str(COMP)]
    monkeypatch.setitem(sys.modules, PKG, pkg)
    monkeypatch.delitem(sys.modules, f"{PKG}.const", raising=False)
    spec = importlib.util.spec_from_file_location(f"{PKG}.voice_claim", COMP / "voice_claim.py")
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "MAX_VOICE_WAIT_S", 0.05)
    return module


def claim(vc, hass, *, before=None, user_id=None, satellite=SAT):
    async def run():
        await vc.async_watch(hass)
        if before:
            before()
        out = await vc.async_claim(hass, satellite, user_id)
        await asyncio.sleep(0)
        return out

    return asyncio.run(run())


def test_the_whole_claim(vc):
    hass = Hass(running=True)
    heard = state(SAT, "listening", NOW - timedelta(seconds=4))
    got = claim(vc, hass, before=lambda: hass.fire(SAT, None, heard))
    assert got.pop("voice_wait_ms") < 50
    assert got == {
        "source": "voxprint",
        "voice_source_version": "0.1.1",
        "satellite_id": SAT,
        "speaker": "Anna",
        "ha_person": "person.anna",
        "score": 0.78,
        "runner_up_score": 0.41,
        "speech_seconds": 2.6,
        "observed_at": NOW.isoformat(),
        "listening_started_at": (NOW - timedelta(seconds=4)).isoformat(),
        "tts_disk_cache": False,
        "presence_alive_at": NOW.isoformat(),
        "enrolment_last_on": {COUNT: NOW.isoformat()},
    }


def test_stored_times_count_only_when_home_assistant_is_starting_too(vc):
    """Added to a running house, the component cannot know what was learned before it came."""
    for running, expected in ((False, OLD), (True, NOW)):
        hass = Hass(running=running)
        hass.stored = {"anna": OLD.isoformat()}
        assert claim(vc, hass)["enrolment_last_on"] == {COUNT: expected.isoformat()}


@pytest.mark.parametrize(
    "stored", [None, [], {"anna": 5}, {"anna": "x"}, {"anna": "2026-01-01T00:00:00"}, OSError()]
)
def test_an_unreadable_time_counts_as_now(vc, stored):
    hass = Hass(running=False)
    hass.stored = stored
    assert claim(vc, hass)["enrolment_last_on"] == {COUNT: NOW.isoformat()}
    assert hass.saved[-1] == {"anna": NOW.isoformat()}


@pytest.mark.parametrize(("old", "new"), [("off", "on"), ("on", "off"), ("on", None)])
def test_learning_moves_the_time_and_is_saved_at_once(vc, old, new):
    hass = Hass(running=False)
    hass.stored = {"anna": OLD.isoformat()}

    def switch():
        hass.fire(SWITCH, state(SWITCH, old), new and state(SWITCH, new))

    assert claim(vc, hass, before=switch)["enrolment_last_on"] == {COUNT: NOW.isoformat()}
    assert hass.saved == [{"anna": NOW.isoformat()}]


def test_a_switch_already_on_at_the_start_counts_and_another_makers_switch_does_not(vc):
    hass = Hass(running=False)
    hass.stored = {"anna": OLD.isoformat()}
    hass.all["switch.lamp"] = state("switch.lamp", "on")
    assert claim(vc, hass)["enrolment_last_on"] == {COUNT: OLD.isoformat()}
    hass = Hass(running=False)
    hass.stored = {"anna": OLD.isoformat()}
    hass.all[SWITCH] = state(SWITCH, "on")
    assert claim(vc, hass)["enrolment_last_on"] == {COUNT: NOW.isoformat()}


def test_a_typed_request_an_unknown_speaker_or_two_voice_sensors_give_no_claim(vc):
    assert claim(vc, Hass(running=True), user_id="someone") is None
    assert claim(vc, Hass(running=True), satellite=None) is None
    assert claim(vc, Hass(running=True), satellite="assist_satellite.other") is None
    hass = Hass(running=True)
    hass.registry.entities["sensor.b"] = row("sensor.b", "voxprint", "other-satreg")
    assert claim(vc, hass) is None


def test_a_score_that_does_not_come_in_time_names_nobody(vc):
    hass = Hass(running=True)
    hass.all[VOICE] = state(VOICE, "unknown", person=None, score=None, scores={}, error="listening")
    got = claim(vc, hass)
    assert "speaker" not in got and got["error"] == "listening" and got["voice_wait_ms"] >= 45


def test_an_unknown_setting_for_speech_files_is_left_out(vc):
    hass = Hass(running=True)
    hass.data["tts_manager"] = SimpleNamespace()
    assert "tts_disk_cache" not in claim(vc, hass)
    hass = Hass(running=True)
    hass.data["tts_manager"].use_file_cache = True
    assert claim(vc, hass)["tts_disk_cache"] is True


def test_phones_that_stopped_reporting_leave_their_last_time(vc):
    hass = Hass(running=True)
    hass.all[PHONE] = state(PHONE, "Kitchen", OLD)
    assert claim(vc, hass)["presence_alive_at"] == OLD.isoformat()
    hass.all[PHONE] = state(PHONE, "Kitchen", restored=True)
    assert "presence_alive_at" not in claim(vc, hass)
    hass.all[PHONE] = state(PHONE, "unavailable")
    assert "presence_alive_at" not in claim(vc, hass)


def test_nothing_that_breaks_here_reaches_the_turn(vc):
    hass = Hass(running=True)
    hass.registry.async_get = lambda eid: 1 / 0
    assert claim(vc, hass) is None
    hass = Hass(running=True)
    hass.bus = None  # the watch cannot start: no claim, and setup goes on
    assert claim(vc, hass) is None


def test_a_claim_that_is_too_big_is_dropped(vc):
    hass = Hass(running=True)
    for n in range(80):
        eid = f"sensor.a_rather_long_name_of_person_{n}"
        hass.registry.entities[eid] = row(eid, "voxprint", f"p{n}-enrolled")
    assert claim(vc, hass) is None


def test_removing_the_integration_stops_watching_and_deletes_the_times(vc):
    hass = Hass(running=True)

    async def run():
        await vc.async_watch(hass)
        await vc.async_forget(hass)
        await vc.async_forget(hass)

    asyncio.run(run())
    assert hass.removed and hass.listeners == [] and set(hass.data) == {"tts_manager"}


def test_the_claim_fits_cores_model(vc):
    from models.speaker import SpeakerClaim

    hass = Hass(running=True)
    got = claim(vc, hass)
    assert set(got) <= set(SpeakerClaim.model_fields)
    assert SpeakerClaim.model_validate(json.loads(json.dumps(got))).speaker == "Anna"
