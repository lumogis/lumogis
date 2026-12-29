# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What must hold around a lasting automation (ADR 454) when a device is offline, the room lists
are missing, a device's name gives it away, a number is guessed or a file is a link."""

# ruff: noqa: F811 - fixtures are imported from the modules that define them
from __future__ import annotations

import asyncio
import copy
import importlib.util
import os
import stat
import sys
import time
import types
from pathlib import Path

import pytest
import yaml
from auth import mint_access_token
from routes.api_v1 import chat as v1_chat
from services.house import automations
from services.house import off_limits
from services.house import registry
from services.house.errors import HouseReadError
from services.house.errors import HouseWriteError
from tests._automation_house import NO_ROOMS
from tests._automation_house import STATES
from tests._automation_house import house
from tests._automation_house import rooms
from tests._house_fakes import state
from tests.test_api_v1_house_automations import FETCH
from tests.test_api_v1_house_automations import SAVE
from tests.test_api_v1_house_automations import client  # noqa: F401 - fixture
from tests.test_api_v1_house_automations import request_body
from tests.test_api_v1_house_automations import speaker  # noqa: F401 - fixture
from tests.test_ha_component_automations import COMP
from tests.test_ha_component_automations import payload
from tests.test_ha_component_automations import rules
from tests.test_house_automations import _clean  # noqa: F401 - fixture
from tests.test_house_automations import audits  # noqa: F401 - fixture
from tests.test_house_automations import automation
from tests.test_house_automations import call
from tests.test_house_automations import make
from tests.test_house_automations import press
from tests.test_house_automations import refused
from tests.test_house_automations import shown
from tests.test_speaker_route import GOOD

from services import chat_automations

# -- an offline device hides what it switches --------------------------------------------------

#: Home Assistant leaves ``entity_id`` out while a group is unavailable.
OFFLINE = STATES + [
    state("switch.inner", "unavailable", "Inner"),
    state("switch.outer", "on", "Evening plugs", entity_id=["switch.fan_plug", "switch.inner"]),
    state("light.gone", "unavailable", "Attic light"),
]


@pytest.mark.parametrize(
    "device", ["switch.inner", "switch.outer", "light.gone"], ids=["group", "nested", "single"]
)
def test_no_press_saves_an_offline_action(monkeypatch, audits, device):
    fake = house(monkeypatch, states=OFFLINE)
    a = automation(call(device.split(".")[0], "turn_on", device))
    try:
        lines = shown(a)
    except (KeyError, HouseReadError):
        lines = None
    assert refused(a, lines) in ("refused", "changed", "off_limits")
    assert fake.tickets == [] and audits == [] and automations._tickets == {}


@pytest.mark.parametrize("name", ["Evening plugs", "Attic light", "Inner"])
def test_no_card_for_an_offline_action(monkeypatch, name):
    house(monkeypatch, states=OFFLINE)
    with pytest.raises(automations.Cannot):
        make(("turn_on", name, None))


def test_the_component_refuses_an_offline_action_but_not_an_offline_start():
    off = rules.Device(offline=True)
    with pytest.raises(rules.Refused):
        rules.build(payload(), lambda e: off)
    start = {"kind": "device", "entity_id": "binary_sensor.b", "to": "on", "for_minutes": 0}
    rules.build(payload(start=start), {"binary_sensor.b": off, "light.kitchen": rules.Device()}.get)


# -- the room lists --------------------------------------------------------------------------

RELAY = registry._build(
    [{"area_id": "g", "name": "Garage"}],
    [{"id": "d1", "area_id": "g", "name": "Shelly 1"}],
    {"entities": [{"ei": "switch.relay_3", "di": "d1"}]},
)


@pytest.mark.parametrize("lost", [None, registry.Registry("entities_only", {}, {})])
def test_no_press_without_the_full_room_lists(monkeypatch, lost):
    house(monkeypatch, states=STATES + [state("switch.relay_3", "off", "Relay 3")], rooms=RELAY)
    a = automation(call("switch", "turn_on", "switch.relay_3"))
    monkeypatch.setattr(registry, "load", lambda conn, deadline=None: lost)
    with pytest.raises(HouseReadError):
        press(a)
    assert automations._tickets == {}


def test_the_press_checks_with_the_room_lists_it_loaded(monkeypatch):
    house(monkeypatch, rooms=rooms(Kitchen=("light.kitchen",)))
    a = automation()
    lines = shown(a)
    loads: list[int] = []
    reg = rooms(Kitchen=("light.kitchen",))

    def load(conn, deadline=None):
        loads.append(1)
        return reg if len(loads) == 1 else None

    monkeypatch.setattr(registry, "load", load)
    assert press(a, lines) == "saved" and len(loads) == 1


# -- one device once, and every line whole ---------------------------------------------------


def test_one_device_in_two_actions(monkeypatch):
    house(monkeypatch)
    with pytest.raises(automations.Cannot) as got:
        make(("turn_on", "hall light", None), ("turn_off", "hall light", None))
    assert got.value.code == "twice"
    twice = automation(
        call("light", "turn_on", "light.hall"), call("light", "turn_off", "light.hall")
    )
    assert refused(twice, shown(twice)) == "refused"
    with pytest.raises(rules.Refused):
        rules.build(
            payload(
                call("light", "turn_on", "light.kitchen"),
                call("light", "turn_off", "light.kitchen"),
            ),
            lambda e: rules.Device(),
        )


def test_a_line_is_never_cut(monkeypatch):
    house(monkeypatch)
    a = automation(call("light", "turn_off", "light.kitchen", "light.hall"))
    lines = shown(a)
    monkeypatch.setattr(automations, "MAX_DOES", len(lines.does[0]) - 1)
    with pytest.raises(automations.Cannot) as got:
        shown(a)
    assert got.value.code == "too_many"
    assert refused(a, lines) == "refused"


# -- the component's own off limits ----------------------------------------------------------


def test_the_words_are_cores():
    assert rules.OFF_LIMITS_WORDS_ACTUATOR == (
        off_limits.OFF_LIMITS_WORDS_ACTUATOR | off_limits._WORDS_ACTUATOR_EXTRA
    )
    assert set(rules.RUN_TOGETHER_ANY) == set(off_limits._RUN_TOGETHER_ANY)
    assert set(rules.RUN_TOGETHER_ACTUATOR) == set(off_limits._RUN_TOGETHER_ACTUATOR)
    assert set(rules.AREA_WORDS) == set(off_limits._AREA_WORDS)
    assert set(rules._ACTUATORS) == set(off_limits._ACTUATOR_DOMAINS)


NAMED = [
    ("switch.garage_door_opener", "", "", ""),
    ("switch.relay", "GarageDoor", "", ""),
    ("switch.relay", "Front door unlock", "", ""),
    ("switch.relay", "Haust\u00fcr \u00d6ffner", "", ""),
    ("switch.siren", "", "", ""),
    ("switch.relay", "", "Gate controller", ""),
    ("switch.relay", "", "Door strike", ""),
    ("switch.relay", "Relay 3", "Shelly 1", "Garage"),
    ("cover.front_gate", "", "", ""),
    ("switch.phone_enrollment", "", "", ""),
    ("light.garage", "Garage light", "", ""),
    ("switch.outdoor_socket", "Outdoor socket", "", ""),
    ("switch.doorbell_light", "Doorbell light", "", ""),
    ("switch.clock", "Clock", "", ""),
    ("light.back_door", "Back door light", "", ""),
    ("switch.fan_plug", "Desk plug", "Plug", "Office"),
]


@pytest.mark.parametrize(("entity_id", "name", "device_name", "area_name"), NAMED)
def test_the_component_and_core_agree_on_names(entity_id, name, device_name, area_name):
    facts = off_limits.EntityFacts(
        entity_id=entity_id,
        domain=entity_id.split(".")[0],
        name=name,
        device_class=None,
        state="off",
        device_name=device_name,
        area_name=area_name,
    )
    device = rules.Device(name=name, device_name=device_name, area_name=area_name)
    assert rules.off_limits(entity_id, device) == off_limits.is_off_limits(facts, frozenset())


@pytest.mark.parametrize(
    ("domain", "service", "entity_id"),
    [
        ("switch", "turn_on", "switch.garage_door_opener"),
        ("cover", "open_cover", "cover.garage"),
        ("cover", "open_cover", "cover.front_gate"),
        ("switch", "turn_on", "switch.front_door_unlock"),
        ("switch", "turn_on", "switch.siren"),
    ],
)
def test_the_component_refuses_by_the_id_alone(domain, service, entity_id):
    with pytest.raises(rules.Refused):
        rules.build(payload(call(domain, service, entity_id)), lambda e: rules.Device())


def test_a_huge_number_is_refused_not_a_crash():
    p = payload(call("light", "turn_on", "light.kitchen", brightness_pct=10**400))
    with pytest.raises(rules.Refused):
        rules.build(p, lambda e: rules.Device())


# -- guessed numbers, the audit, the errors --------------------------------------------------


def test_junk_numbers_never_block_a_real_fetch(speaker, client, monkeypatch):  # noqa: F811
    fetched: list[int] = []
    auth = {"Authorization": f"Bearer {GOOD}"}

    def component(ticket):
        fetched.append(speaker.post(FETCH, json={"ticket": ticket}, headers=auth).status_code)

    house(monkeypatch, component=component)
    junk = [
        speaker.post(FETCH, json={"ticket": "A" * 42 + chr(65 + n % 26)}, headers=auth).status_code
        for n in range(40)
    ]
    assert junk[0] == 404 and junk[-1] == 429
    member = {"Authorization": f"Bearer {mint_access_token('m', 'user')}"}
    speaker.post(SAVE, json=request_body(), headers=member)
    assert fetched == [200]


@pytest.mark.parametrize(
    "result",
    [HouseWriteError("timeout"), "failed", "something new"],
    ids=["no answer", "failed", "unrecognised"],
)
def test_an_unknown_result_is_audited(monkeypatch, audits, result):
    fake = house(monkeypatch)
    fake.result = result
    a = automation()
    assert refused(a, shown(a)) == "save_unknown"
    assert len(audits) == 1 and '"result": "unknown"' in str(audits[0])


def test_not_fetched_reaches_the_web(client, monkeypatch):  # noqa: F811
    house(monkeypatch).result = "no_ticket"
    r = client.post(SAVE, json=request_body())
    assert (r.status_code, r.json()["detail"]) == (409, {"code": "not_fetched"})


# -- the component's service and file, Home Assistant stubbed ---------------------------------

STUBS = (
    "voluptuous homeassistant homeassistant.components homeassistant.components.automation "
    "homeassistant.components.automation.config homeassistant.config homeassistant.config_entries "
    "homeassistant.const homeassistant.core homeassistant.exceptions homeassistant.helpers "
    "homeassistant.helpers.area_registry homeassistant.helpers.device_registry "
    "homeassistant.helpers.entity_registry homeassistant.util homeassistant.util.file "
    "homeassistant.util.yaml"
).split()


class _HAError(Exception):
    pass


def _atomic(path, data, private=False, mode="w"):
    beside = f"{path}.tmp"
    with open(beside, mode) as file:
        file.write(data)
    os.chmod(beside, 0o600 if private else 0o644)
    os.replace(beside, path)


def _load_yaml(path, secrets=None):
    with open(path, "rb") as file:
        return yaml.safe_load(file.read())


@pytest.fixture
def component(monkeypatch):
    """``automations.py`` itself, with just enough of Home Assistant to import."""
    for name in STUBS:
        module = types.ModuleType(name)
        module.__getattr__ = lambda attr: types.SimpleNamespace()
        monkeypatch.setitem(sys.modules, name, module)
    vol = sys.modules["voluptuous"]
    vol.Schema = vol.Required = vol.All = vol.Length = lambda *a, **k: str(a)
    vol.Invalid = _HAError
    core = sys.modules["homeassistant.core"]
    core.callback = lambda f: f
    core.SupportsResponse = types.SimpleNamespace(ONLY=1)
    sys.modules["homeassistant.exceptions"].HomeAssistantError = _HAError
    sys.modules["homeassistant.util.file"].write_utf8_file_atomic = _atomic
    util = sys.modules["homeassistant.util.yaml"]
    util.load_yaml, util.Secrets = _load_yaml, lambda path: None
    util.dump = lambda data: yaml.safe_dump(data, sort_keys=False)

    package = types.ModuleType("lumogis_stubbed")
    package.__path__ = [str(COMP)]
    monkeypatch.setitem(sys.modules, "lumogis_stubbed", package)
    for name in ("const", "automation_rules", "automations"):
        spec = importlib.util.spec_from_file_location(
            f"lumogis_stubbed.{name}", COMP / f"{name}.py"
        )
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, spec.name, module)
        spec.loader.exec_module(module)
        setattr(package, name, module)
    return package.automations


class _Services:
    def __init__(self):
        self.there = {}

    def async_register(self, domain, name, handler, **kw):
        self.there[domain, name] = handler

    def async_remove(self, domain, name):
        self.there.pop((domain, name), None)


def test_two_entries_one_service(component):
    asked: list[str] = []
    loaded: list = []

    def entry(n):
        async def fetch(ticket):
            asked.append(n)
            return None

        return types.SimpleNamespace(
            entry_id=n, runtime_data=types.SimpleNamespace(fetch_automation=fetch)
        )

    old, new = entry("old"), entry("new")
    hass = types.SimpleNamespace(
        services=_Services(),
        config_entries=types.SimpleNamespace(async_loaded_entries=lambda domain: list(loaded)),
    )
    for one in (old, new):
        loaded.append(one)
        component.async_setup(hass)
    component.async_unload(hass, old)  # still listed while it unloads
    loaded.remove(old)
    [save] = hass.services.there.values()
    got = asyncio.run(save(types.SimpleNamespace(data={"ticket": "x"})))
    assert got == {"result": "no_ticket"} and asked == ["new"]
    component.async_unload(hass, new)
    assert hass.services.there == {}


HAND = b"- id: '1'\n  alias: Hand\n  triggers: []\n  actions: []\n"


@pytest.mark.parametrize("mode", [0o600, 0o664])
@pytest.mark.parametrize("link", [False, True], ids=["plain", "link"])
def test_the_file_stays_a_link_and_keeps_its_mode(component, tmp_path, link, mode):
    path = tmp_path / "automations.yaml"
    real = tmp_path / "git" / "a.yaml" if link else path
    real.parent.mkdir(exist_ok=True)
    real.write_bytes(HAND)
    if link:
        path.symlink_to(Path("git") / "a.yaml")
    real.chmod(mode)

    def as_before():
        assert path.is_symlink() == link and stat.S_IMODE(real.stat().st_mode) == mode

    item = {"id": "lumogis_x", "alias": "Ours"}
    outcome, before, after = component._add(str(path), None, item)
    assert outcome == "added" and real.read_bytes().startswith(HAND)
    as_before()
    assert component._take_back(str(path), before, after) and real.read_bytes() == HAND
    as_before()


# -- one time budget for the two questions ----------------------------------------------------


@pytest.mark.parametrize("spent", [0, 45, 90])
def test_the_second_question_gets_what_the_first_left(monkeypatch, spent):
    limits: list[float] = []

    def within(limit, *a):
        limits.append(limit)
        raise TimeoutError

    monkeypatch.setattr(v1_chat, "_within", within)
    monkeypatch.setattr(v1_chat.house_connection, "house_available", lambda: True)
    monkeypatch.setattr(v1_chat.chat_actions, "home_model", lambda user_id: "m")
    monkeypatch.setattr(v1_chat.chat_actions, "is_loaded", lambda model: True)
    body = types.SimpleNamespace(
        stream=True,
        attachment_ids=None,
        web_search=False,
        messages=[
            types.SimpleNamespace(
                content="Look at the letter and put the payment date down for Monday", role="user"
            )
        ],
    )
    v1_chat._prepared_turn(
        body,
        None,
        user_id="u",
        turn_ids=None,
        project_id=None,
        asking_since=time.monotonic() - spent,
    )
    assert limits and limits[0] == pytest.approx(max(v1_chat._ASK_LIMIT_S - spent, 0), abs=1)


# -- the gate ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("message", "asks"),
    [
        ("turn off the kitchen light at 11pm", True),
        ("Am Wochenende um 9 Uhr Kitchen light an", True),
        ("switch the lights off at 11pm", True),
        ("turn off the thingy at 11pm", False),
        ("Send me the recipe when you find it", False),
        ("Set a timer for 10 minutes at 7pm", False),
        ("Put the dentist on the calendar for Monday 3pm", False),
        ("don't turn off the kitchen light at 11pm", False),
        ("never turn on the porch lamp at 7am", False),
        ("stop turning on the lamp at 7am", False),
        ("Schalte das Kitchen light nicht mehr um 7 an", False),
    ],
)
def test_the_gate(monkeypatch, message, asks):
    house(monkeypatch, rooms=rooms(Kitchen=("light.kitchen",)))
    got = chat_automations.may_be_wish(message) and chat_automations.about_the_house(message)
    assert got is asks


@pytest.mark.parametrize("fail", [{"/api/states": 500}, {"/api/states": 401}])
def test_a_house_that_fails_closes_the_gate(monkeypatch, fail):
    house(monkeypatch, rooms=NO_ROOMS).fail = copy.deepcopy(fail)
    assert chat_automations.about_the_house("turn off the kitchen light at 11pm") is False
