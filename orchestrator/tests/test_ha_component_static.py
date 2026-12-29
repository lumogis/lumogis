# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Static checks of the Home Assistant component in ``clients/home-assistant`` (LUM-907).

Home Assistant is not installed in the test image, so these read the component's files
and load its two pure helpers by path. The live path is ``test_ha_component_live.py``.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMP_ROOT = ROOT / "clients" / "home-assistant"
COMP = COMP_ROOT / "custom_components" / "lumogis"
SPDX = "SPDX-License-Identifier: AGPL-3.0-only"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"lumogis_component_{name}", COMP / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses looks its module up here
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def api():
    return _load("api")


def test_c1_manifest_fields():
    m = json.loads((COMP / "manifest.json").read_text())
    assert m["domain"] == "lumogis"
    assert m["name"] == "Lumogis"
    assert re.fullmatch(r"\d+\.\d+\.\d+", m["version"])
    assert m["config_flow"] is True
    assert "conversation" in m["dependencies"]
    assert m["documentation"] == (
        "https://github.com/lumogis/lumogis/blob/main/docs/guides/home-assistant.md"
    )
    assert m["issue_tracker"] == "https://github.com/lumogis/lumogis/issues"
    assert m["codeowners"] == []
    assert m["iot_class"] == "local_polling"
    assert not m.get("requirements")


def test_c2_hacs_names_the_minimum_home_assistant():
    h = json.loads((COMP_ROOT / "hacs.json").read_text())
    year, month, patch = (int(x) for x in h["homeassistant"].split("."))
    assert (year, month, patch) >= (2026, 12, 2)


def _py_files():
    return sorted(COMP.glob("*.py"))


def test_c3_the_component_runs_no_tools_and_calls_no_service():
    # The CONTROL flag is only allowed if the spike took that branch (D-A1); it did not.
    # ``automations.py`` alone may reach the services, and only as the next test says.
    for path in _py_files():
        src = path.read_text()
        tree = ast.parse(src)
        services = ("CONTROL",) if path.name == "automations.py" else ("services", "CONTROL")
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id == "llm":
                pytest.fail(f"{path.name}: names the llm API")
            if isinstance(node, ast.ImportFrom) and any(a.name == "llm" for a in node.names):
                pytest.fail(f"{path.name}: imports the llm API")
            if isinstance(node, ast.Attribute) and node.attr in services:
                pytest.fail(f"{path.name}: reaches {node.attr}")
            if path.name != "automations.py":
                if isinstance(node, ast.Attribute) and node.attr == "async_call":
                    pytest.fail(f"{path.name}: calls async_call")
        if path.name != "automations.py":
            assert "hass.services" not in src, path.name
        assert "ConversationEntityFeature" not in src, path.name


def test_c3_the_one_file_with_services_registers_one_and_calls_only_automation_reload():
    tree = ast.parse((COMP / "automations.py").read_text())
    used: dict[str, list[ast.Call]] = {}
    reaches = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "services":
            reaches += 1
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            of = node.func.value
            if isinstance(of, ast.Attribute) and of.attr == "services":
                used.setdefault(node.func.attr, []).append(node)
    assert sorted(used) == ["async_call", "async_register", "async_remove"]
    assert [len(calls) for calls in used.values()] == [1, 1, 1]
    assert reaches == 3  # no other hold on the services, e.g. under another name
    [call] = used["async_call"]
    assert [a.value for a in call.args[:2] if isinstance(a, ast.Constant)] == [
        "automation",
        "reload",
    ]
    # Nothing else in the file is called ``call`` or ``async_call``.
    others = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Attribute) and n.attr in ("async_call", "call") and n is not call.func
    ]
    assert others == []


def test_c3_the_entity_declares_no_features():
    src = (COMP / "conversation.py").read_text()
    assert "_attr_supported_features" not in src  # the base class default is none


def test_c5_every_file_has_the_licence_header_and_the_readme_names_no_tracker():
    for path in [*_py_files(), COMP_ROOT / "README.md"]:
        assert SPDX in path.read_text()[:300], path.name
    readme = (COMP_ROOT / "README.md").read_text()
    assert not re.search(r"LUM-\d", readme)
    assert "linear" + ".app" not in readme  # spelled in two parts: the export gate scans this file


def test_c7_reply_speech_is_the_fallback_for_anything_but_a_good_answer(api):
    fb = api.FALLBACK_SPEECH
    assert fb == "Lumogis isn't answering right now."
    json_t = "application/json"
    assert api.reply_speech(500, json_t, b'{"speech":"x"}') == fb
    assert api.reply_speech(200, "text/html", b"<html>hi</html>") == fb
    assert api.reply_speech(200, None, b'{"speech":"x"}') == fb
    assert api.reply_speech(200, json_t, b"{" + b" " * 9000 + b"}") == fb
    assert api.reply_speech(200, json_t, b'{"other":1}') == fb
    assert api.reply_speech(200, json_t, b'{"speech":5}') == fb
    assert api.reply_speech(200, json_t, b'{"speech":"  "}') == fb
    assert api.reply_speech(200, json_t, b"not json") == fb
    assert api.reply_speech(200, json_t, b'["speech"]') == fb
    assert (
        api.reply_speech(200, "application/json; charset=utf-8", b'{"speech":"Done."}') == "Done."
    )


def test_c8_flow_error_maps_each_answer_to_one_key(api):
    ok = '{"contract": 1}'
    assert api.flow_error(401, '{"error":"speaker_token_required"}', "2026.12.2") == "invalid_auth"
    assert api.flow_error(401, '{"error":"sign_in_required"}', "2026.12.2") == "sign_in_required"
    assert api.flow_error(401, None, "2026.12.2") == "invalid_auth"
    assert api.flow_error(200, '{"contract": 2}', "2026.12.2") == "unsupported_core"
    assert api.flow_error(200, "{}", "2026.12.2") == "unsupported_core"
    assert api.flow_error(200, ok, "2026.12.1") == "ha_too_old"
    assert api.flow_error(None, None, "2026.12.2") == "cannot_connect"
    assert api.flow_error(503, '{"error":"unavailable"}', "2026.12.2") == "cannot_connect"
    assert api.flow_error(200, ok, "2026.12.2") is None
    assert api.flow_error(200, ok.encode(), "2027.1.0") is None
    assert api.flow_error(200, ok, "2026.12.3.dev0") is None


def test_the_payload_keys_are_a_known_set_that_includes_the_required_ones():
    const = _load("const")
    assert {"v", "text", "conversation_id"} <= const.PAYLOAD_KEYS
    assert "exposed_entities" not in const.PAYLOAD_KEYS
    assert const.CONTRACT_VERSION == 1


def _speaker_model():
    from models import speaker

    return speaker


def test_c6_the_component_payload_keys_equal_the_request_model_fields():
    const = _load("const")
    speaker = _speaker_model()
    assert const.PAYLOAD_KEYS == frozenset(speaker.SpeakerTurnIn.model_fields)
    assert const.CONTRACT_VERSION == speaker.SpeakerTurnIn.model_fields["v"].default
    from services.speaker import CONTRACT_VERSION

    assert const.CONTRACT_VERSION == CONTRACT_VERSION


def _payload_dict_keys() -> tuple[set[str], set[str]]:
    """(always-sent keys, optional keys) of the dicts ``_payload`` builds, read from the AST."""
    tree = ast.parse((COMP / "conversation.py").read_text())
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_payload")
    dicts = [n for n in ast.walk(fn) if isinstance(n, ast.Dict)]
    assert len(dicts) == 2, "expected a base dict and an optional dict"
    keys = [{k.value for k in d.keys if isinstance(k, ast.Constant)} for d in dicts]
    base = next(k for k in keys if "text" in k)  # the dict that always goes out
    optional = next(k for k in keys if "text" not in k)
    return base, optional


def test_c4_the_payload_builder_sends_only_request_model_fields_and_drops_none():
    speaker = _speaker_model()
    fields = set(speaker.SpeakerTurnIn.model_fields)
    always, optional = _payload_dict_keys()
    assert {"text", "conversation_id", "v"} <= always
    assert always | optional <= fields
    assert not {"exposed_entities", "history", "messages", "chat_log"} & (always | optional)
    # the optional keys are filtered on `is not None`, so an unset one is left out
    src = (COMP / "conversation.py").read_text()
    assert re.search(r"if v is not None", src)


def test_c16_the_speak_path_is_cores_route_and_open_to_a_speaker_token():
    from auth import SPEAKER_PATHS
    from routes.api_v1 import house_conversation

    const = _load("const")
    assert const.SPEAK_PATH in {route.path for route in house_conversation.router.routes}
    assert const.SPEAK_PATH in SPEAKER_PATHS


def test_c17_the_voice_names_no_online_integration():
    # The only engines the fallback takes are those of the at-home integration.
    src = (COMP / "tts.py").read_text()
    assert '_AT_HOME = "wyoming"' in src
    for online in ("cloud", "google", "microsoft", "elevenlabs", "openai", "amazon"):
        assert online not in src.lower(), online


# ── LUM-1120: the Repairs check of what Assist can read ──────────────────────────────────────


def _facts(people, entity_id, platform=None, device_class=None):
    return people.EntityFacts(entity_id, platform, device_class, None)


def test_c9_the_classifier_marks_people_trackers_frigate_and_presence_sensors():
    people = _load("people")
    table = [
        (_facts(people, "person.anna"), True),
        (_facts(people, "device_tracker.phone"), True),
        (_facts(people, "sensor.x", platform="frigate"), True),
        (_facts(people, "binary_sensor.hall", device_class="motion"), True),
        (_facts(people, "binary_sensor.hall", device_class="occupancy"), True),
        (_facts(people, "binary_sensor.hall", device_class="presence"), True),
        (_facts(people, "binary_sensor.hall", device_class="door"), False),
        (_facts(people, "light.kitchen"), False),
        (_facts(people, "binary_sensor.x"), False),
        (_facts(people, "todo.shopping"), False),
        # a presence class on another domain is not a presence sensor
        (_facts(people, "sensor.hall", device_class="motion"), False),
    ]
    for facts, expected in table:
        assert people.is_personal(facts) is expected, facts


def test_c10_the_listing_is_sorted_cut_at_twenty_and_says_how_many_more():
    people = _load("people")
    facts = [_facts(people, f"person.p{n:02d}") for n in reversed(range(25))]
    facts.append(_facts(people, "light.kitchen"))
    ids, total = people.listing(facts)
    assert total == 25
    assert len(ids) == people.MAX_LISTED == 20
    assert ids == sorted(ids) and ids[0] == "person.p00"
    assert people.names_line(ids, total).endswith(" and 5 more")
    assert people.names_line(["person.anna", "binary_sensor.hall_motion"], 2) == (
        "person.anna, binary_sensor.hall_motion"
    )


def test_c11_the_component_still_declares_no_features_and_calls_no_service():
    # test_c3 scans every .py of the folder (exposure, repairs and people included).
    m = json.loads((COMP / "manifest.json").read_text())
    assert m["after_dependencies"] == ["assist_pipeline", "repairs", "wyoming"]
    assert "repairs" not in m["dependencies"]
    strings = json.loads((COMP / "strings.json").read_text())
    assert strings == json.loads((COMP / "translations" / "en.json").read_text())
    issues = strings["issues"]
    people_issue = issues["assist_reads_people"]
    confirm = people_issue["fix_flow"]["step"]["confirm"]
    assert "{entities}" in confirm["description"]
    assert people_issue["fix_flow"]["abort"]["cannot_unexpose"]
    assert issues["assist_check_failed"]["title"]
    const = _load("const")
    assert const.ISSUE_PEOPLE in issues and const.ISSUE_UNCHECKED in issues


def test_c12_the_exposure_check_reads_without_writing():
    exposure = (COMP / "exposure.py").read_text()
    assert "async_get_should_expose" in exposure
    assert "async_should_expose(" not in exposure
    for path in _py_files():
        if path.name != "repairs.py":
            assert "async_expose_entity(" not in path.read_text(), path.name
    assert "async_expose_entity(" in (COMP / "repairs.py").read_text()


def test_c13_no_moving_home_assistant_import_at_module_level():
    moving = "homeassistant.components.homeassistant"
    for name in ("__init__", "exposure", "repairs"):
        tree = ast.parse((COMP / f"{name}.py").read_text())
        for node in tree.body:
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith(moving), f"{name}: {node.module}"
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(moving), f"{name}: {alias.name}"
    # async_expose_entity is imported inside a function of repairs.py, nowhere else at all
    repairs = ast.parse((COMP / "repairs.py").read_text())
    inside = [
        n
        for fn in ast.walk(repairs)
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
        for n in ast.walk(fn)
        if isinstance(n, ast.ImportFrom) and any(a.name == "async_expose_entity" for a in n.names)
    ]
    assert inside, "repairs.py must import async_expose_entity inside the confirm step"
    assert not any(
        isinstance(n, ast.ImportFrom) and any(a.name == "async_expose_entity" for a in n.names)
        for n in repairs.body
    )


def test_c15_reconfigure_replaces_the_token_without_reloading_itself():
    strings = json.loads((COMP / "strings.json").read_text())
    english = json.loads((COMP / "translations" / "en.json").read_text())
    step = strings["config"]["step"]["reconfigure"]
    assert step == english["config"]["step"]["reconfigure"]
    assert step["title"] and step["description"] and step["data"]["token"]
    src = (COMP / "config_flow.py").read_text()
    calls = {n.attr for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Attribute)}
    assert "async_step_reconfigure" in src and "async_update_and_abort" in calls
    # The entry has an update listener that reloads; reloading here too is reported as misuse.
    assert "async_update_reload_and_abort" not in calls


# C14: exposure.py loaded by path inside a throwaway package, against stub Home Assistant modules.

_STUBBED = (
    "homeassistant",
    "homeassistant.core",
    "homeassistant.helpers",
    "homeassistant.helpers.issue_registry",
    "homeassistant.helpers.entity_registry",
    "homeassistant.helpers.debounce",
    "homeassistant.helpers.start",
    "homeassistant.components",
    "homeassistant.components.homeassistant",
    "homeassistant.components.homeassistant.const",
    "homeassistant.components.homeassistant.exposed_entities",
)
_PKG = "lumogis_c14"


class _Issues:
    def __init__(self):
        self.created: list[str] = []
        self.deleted: list[str] = []

    def async_create_issue(self, hass, domain, issue_id, **kwargs):
        self.created.append(issue_id)

    def async_delete_issue(self, hass, domain, issue_id):
        self.deleted.append(issue_id)


class _Entry:
    def __init__(self):
        self.unloads: list = []

    def async_on_unload(self, fn):
        self.unloads.append(fn)


class _Bus:
    def __init__(self, fail: bool):
        self.fail = fail

    def async_listen(self, event, cb):
        if self.fail:
            raise RuntimeError("no bus")
        return lambda: None


class _Hass:
    def __init__(self, bus_fails: bool = False):
        self.data: dict = {}
        self.bus = _Bus(bus_fails)


@pytest.fixture
def stubbed_ha(monkeypatch):
    import types

    issues = _Issues()
    mods: dict[str, types.ModuleType] = {n: types.ModuleType(n) for n in _STUBBED}
    mods["homeassistant.core"].HomeAssistant = object
    mods["homeassistant.core"].callback = lambda fn: fn
    ir = mods["homeassistant.helpers.issue_registry"]
    ir.async_create_issue = issues.async_create_issue
    ir.async_delete_issue = issues.async_delete_issue
    ir.IssueSeverity = types.SimpleNamespace(WARNING="warning")
    er = mods["homeassistant.helpers.entity_registry"]
    er.EVENT_ENTITY_REGISTRY_UPDATED = "entity_registry_updated"

    class Debouncer:
        def __init__(self, hass, logger, *, cooldown, immediate, function):
            self.function = function

        def async_schedule_call(self):
            pass

        async def async_shutdown(self):
            pass

    mods["homeassistant.helpers.debounce"].Debouncer = Debouncer
    mods["homeassistant.helpers.start"].async_at_started = lambda hass, cb: lambda: None
    mods["homeassistant.helpers"].issue_registry = ir
    mods["homeassistant.helpers"].entity_registry = er
    for name in _STUBBED:
        # The moving package is absent unless a test installs it: the import must then fail.
        monkeypatch.setitem(sys.modules, name, None if "components" in name else mods[name])
    pkg = types.ModuleType(_PKG)
    pkg.__path__ = [str(COMP)]
    monkeypatch.setitem(sys.modules, _PKG, pkg)
    for sub in ("exposure", "people", "const"):
        monkeypatch.delitem(sys.modules, f"{_PKG}.{sub}", raising=False)
    spec = importlib.util.spec_from_file_location(f"{_PKG}.exposure", COMP / "exposure.py")
    exposure = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, exposure)
    spec.loader.exec_module(exposure)

    def install_moving_package():
        const = types.ModuleType("homeassistant.components.homeassistant.const")
        const.DATA_EXPOSED_ENTITIES = "exposed_entities"
        ee = types.ModuleType("homeassistant.components.homeassistant.exposed_entities")
        ee.async_expose_entity = lambda *a, **k: None
        ee.async_listen_entity_updates = lambda *a, **k: lambda: None
        for name, mod in (
            ("homeassistant.components", types.ModuleType("homeassistant.components")),
            ("homeassistant.components.homeassistant", types.ModuleType("x")),
            ("homeassistant.components.homeassistant.const", const),
            ("homeassistant.components.homeassistant.exposed_entities", ee),
        ):
            mod.__path__ = []
            monkeypatch.setitem(sys.modules, name, mod)

    def remove_moving_package():
        for name in _STUBBED:
            if "components" in name:
                monkeypatch.setitem(sys.modules, name, None)

    return types.SimpleNamespace(
        exposure=exposure,
        issues=issues,
        install_moving_package=install_moving_package,
        remove_moving_package=remove_moving_package,
    )


def test_c14_the_check_never_breaks_setup(stubbed_ha):
    exposure, issues = stubbed_ha.exposure, stubbed_ha.issues
    from_const = _load("const")

    # (a) the exposed-entities store is not there: the check says so and does not raise
    exposure.async_check(_Hass())
    assert issues.created == [from_const.ISSUE_UNCHECKED]

    # (a2) the helpers import, but the store is not in hass.data (a moved key)
    issues.created.clear()
    stubbed_ha.install_moving_package()
    exposure.async_check(_Hass())
    assert issues.created == [from_const.ISSUE_UNCHECKED]

    # (b) the Home Assistant helpers cannot be imported: setup goes on, the issue is raised
    issues.created.clear()
    stubbed_ha.remove_moving_package()
    entry = _Entry()
    exposure.async_start(_Hass(), entry)
    assert issues.created == [from_const.ISSUE_UNCHECKED]

    # (c) listener registration fails after the helpers import fine
    issues.created.clear()
    stubbed_ha.install_moving_package()
    entry = _Entry()
    exposure.async_start(_Hass(bus_fails=True), entry)
    assert issues.created == [from_const.ISSUE_UNCHECKED]
    # the cleanup of the issues was registered before anything could fail
    assert entry.unloads
