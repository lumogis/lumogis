# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The two house tools: offered only while connected, and failing in fixed words."""

import json

import httpx
import pytest
from services.house import connection
from services.routing import ToolRouteGuard

from services import tools as tools_mod
from services import unified_tools
from tests import _house_fakes as fakes

HOUSE_NAMES = {"house_state", "house_timeline"}


def names_of(defs):
    return {d["name"] for d in defs}


@pytest.fixture
def house_off(monkeypatch):
    monkeypatch.setattr(connection, "house_available", lambda: False)


@pytest.fixture
def house_on(monkeypatch):
    monkeypatch.setattr(connection, "house_available", lambda: True)


@pytest.mark.parametrize("flag", ["true", "false"])
def test_tools_not_offered_when_not_connected(house_off, monkeypatch, flag):
    monkeypatch.setenv("LUMOGIS_TOOL_CATALOG_ENABLED", flag)
    tools, tok = unified_tools.prepare_llm_tools_for_request("u1")
    assert not names_of(tools) & HOUSE_NAMES and "search_files" in names_of(tools)
    assert not names_of(tools_mod.offered_tool_definitions("u1")) & HOUSE_NAMES
    assert tok is None


def test_read_only_image_turn_list_excludes_house_when_off(house_off):
    import loop

    assert not {s["name"] for s in loop._read_only_base_tools("u1")} & HOUSE_NAMES


def test_tools_offered_and_identity_preserved_when_connected(house_on, monkeypatch):
    monkeypatch.setenv("LUMOGIS_TOOL_CATALOG_ENABLED", "false")
    tools, _ = unified_tools.prepare_llm_tools_for_request("u1")
    assert tools is tools_mod.TOOLS and HOUSE_NAMES <= names_of(tools)
    import loop

    assert HOUSE_NAMES <= {s["name"] for s in loop._read_only_base_tools("u1")}


def test_except_fallback_excludes_house_tools(house_off, monkeypatch):
    monkeypatch.setenv("LUMOGIS_TOOL_CATALOG_ENABLED", "true")

    def boom(*a, **k):
        raise RuntimeError("registry down")

    monkeypatch.setattr(unified_tools, "_collect_oop_eligible", boom)
    tools, _ = unified_tools.prepare_llm_tools_for_request("u1", capability_registry=object())
    assert not names_of(tools) & HOUSE_NAMES


def test_capability_cannot_claim_hidden_house_name(house_off, monkeypatch):
    """The collision set is every spec name, offered or not."""
    seen = {}

    def spy(registry, base_names):
        seen["names"] = set(base_names)
        return {}, []

    monkeypatch.setenv("LUMOGIS_TOOL_CATALOG_ENABLED", "true")
    monkeypatch.setattr(unified_tools, "_collect_oop_eligible", spy)
    unified_tools.prepare_llm_tools_for_request("u1", capability_registry=object())
    assert HOUSE_NAMES <= seen["names"]


def test_run_tool_refuses_when_unavailable_without_network(house_off, monkeypatch):
    def no_network(req):
        raise AssertionError("a house tool made a request while Home Assistant is not connected")

    from services.house.ha_client import HAClient

    monkeypatch.setattr(HAClient, "default_transport", httpx.MockTransport(no_network))
    for name in HOUSE_NAMES:
        out = json.loads(tools_mod.run_tool(name, {}, user_id="u1"))
        assert out == {"error": "tool_unavailable", "detail": "Home Assistant is not connected"}


def test_catalog_lists_house_tools_unavailable_when_off(house_off):
    cat = unified_tools.build_tool_catalog_for_user("u1")
    rows = {e.name: e for e in cat.entries if e.name in HOUSE_NAMES}
    assert set(rows) == HOUSE_NAMES
    for e in rows.values():
        assert e.source == "core" and e.available is False
        assert e.why_not_available == "Home Assistant is not connected"


def test_catalog_lists_house_tools_available_when_on(house_on):
    cat = unified_tools.build_tool_catalog_for_user("u1")
    assert all(e.available for e in cat.entries if e.name in HOUSE_NAMES)


def test_run_tool_reads_house_through_permission_and_guards(house_on, monkeypatch):
    fakes.connect(monkeypatch, ha=fakes.FakeHA())
    monkeypatch.setattr(tools_mod, "_check_permission", lambda *a, **k: True)
    out = json.loads(tools_mod.run_tool("house_state", {"things": ["front door"]}, user_id="u1"))
    assert out["things"][0].startswith("Front door (lock): locked since ")


def test_handler_errors_are_fixed_strings(house_on, monkeypatch):
    def down(req):
        raise httpx.ConnectError("connect to http://10.0.0.5:8123 failed")

    fakes.connect(monkeypatch, ha=down)
    monkeypatch.setattr(tools_mod, "_check_permission", lambda *a, **k: True)
    for name in HOUSE_NAMES:
        raw = tools_mod.run_tool(name, {}, user_id="u1")
        assert json.loads(raw)["error"] == "house_read_failed"
        assert "10.0.0.5" not in raw and "8123" not in raw


def test_token_refused_names_the_cause(house_on, monkeypatch):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(fail={"/api/config": 401}))
    monkeypatch.setattr(tools_mod, "_check_permission", lambda *a, **k: True)
    out = json.loads(tools_mod.run_tool("house_state", {}, user_id="u1"))
    assert out == {"error": "house_read_failed", "note": "Home Assistant refused the saved token"}


def test_race_to_off_inside_the_handler_is_house_not_connected(house_on, monkeypatch):
    from services.house.errors import HouseNotConnected

    def off():
        raise HouseNotConnected("off")

    monkeypatch.setattr(connection, "load_home_assistant", off)
    monkeypatch.setattr(tools_mod, "_check_permission", lambda *a, **k: True)
    assert json.loads(tools_mod.run_tool("house_state", {}, user_id="u1")) == {
        "error": "house_not_connected"
    }


@pytest.mark.parametrize(
    "args",
    [
        {"window": "next_week"},
        {"start": "yesterday-ish"},
        {"end": "2026-12-23T01:00"},
        {"window": 5},
    ],
)
def test_bad_timeline_arguments_make_no_request(house_on, monkeypatch, args):
    ha = fakes.FakeHA()
    fakes.connect(monkeypatch, ha=ha)
    monkeypatch.setattr(tools_mod, "_check_permission", lambda *a, **k: True)
    out = json.loads(tools_mod.run_tool("house_timeline", args, user_id="u1"))
    assert out["error"] == "bad_arguments"
    assert not [r for r in ha.requests if "logbook" in r.url.path]


def test_bad_state_arguments(house_on, monkeypatch):
    fakes.connect(monkeypatch, ha=fakes.FakeHA())
    monkeypatch.setattr(tools_mod, "_check_permission", lambda *a, **k: True)
    for bad in ({"a": 1}, 5, ["garage", 3], "[garage", "[1]"):
        out = json.loads(tools_mod.run_tool("house_state", {"things": bad}, user_id="u1"))
        assert out["error"] == "bad_arguments", bad


def test_step_labels():
    assert tools_mod.tool_step("house_state") == ("Looked at the house", False)
    assert tools_mod.tool_step("house_timeline") == ("Read what happened at home", False)


def test_tool_definitions_match_the_contract():
    by = {s.name: s for s in tools_mod.TOOL_SPECS}
    for name in HOUSE_NAMES:
        spec = by[name]
        assert spec.connector == "homeassistant" and spec.action_type == name and not spec.is_write
        assert (
            spec.available is not None
            and spec.unavailable_reason == "Home Assistant is not connected"
        )
        assert "required" not in spec.definition["parameters"]
    assert by["house_state"].definition["parameters"]["properties"]["things"]["maxItems"] == 5
    assert "window" in by["house_timeline"].definition["parameters"]["properties"]


# --- routing ---------------------------------------------------------------------------


def test_route_guard_withholds_house_result_under_online_auto():
    guard = ToolRouteGuard(withhold=True)
    out = guard.apply("house_timeline", '{"lines":["22:40 Front door: unlocked"]}', user_id="u1")
    assert json.loads(out) == {"withheld": "stays_on_this_computer"}
    assert guard.seen_kept_local


def test_route_guard_marks_seen_kept_local_and_passes_result_when_not_withholding():
    guard = ToolRouteGuard(withhold=False)
    raw = '{"things":[]}'
    assert guard.apply("house_state", raw, user_id="u1") == raw
    assert guard.seen_kept_local


# --- availability and the outbound ceiling ---------------------------------------------


def test_availability_reads_metadata_only_and_is_cached_until_an_admin_write(monkeypatch):
    from services import credential_tiers

    reads = {"n": 0}

    def record(connector):
        reads["n"] += 1
        return object()

    monkeypatch.setattr(credential_tiers, "household_get_record", record)
    monkeypatch.setattr(connection, "enabled", lambda kind: True)
    monkeypatch.setattr(
        credential_tiers,
        "household_get_payload",
        lambda c: pytest.fail("availability must not decrypt"),
    )
    assert connection.house_available() and connection.house_available()
    assert reads["n"] == 1
    connection.clear_cache()
    assert connection.house_available() and reads["n"] == 2


def test_availability_false_when_the_check_raises(monkeypatch):
    from services import credential_tiers

    monkeypatch.setattr(
        credential_tiers,
        "household_get_record",
        lambda c: (_ for _ in ()).throw(RuntimeError("db")),
    )
    assert connection.house_available() is False


@pytest.mark.parametrize(
    "stored,expected", [("false", False), ("true", True), ("", True), (None, True), ("0", True)]
)
def test_off_only_when_the_value_is_exactly_false(monkeypatch, stored, expected):
    import settings_store

    monkeypatch.setattr(settings_store, "get_setting", lambda key, store: stored)
    assert connection.enabled("homeassistant") is expected


def test_ceiling_allowlist_includes_house_hosts(monkeypatch):
    from services import credential_tiers
    from services import egress_guard

    monkeypatch.setattr(
        credential_tiers,
        "household_get_payload",
        lambda c: {"base_url": "http://ha.lan:8123"} if c == "homeassistant" else None,
    )
    assert "ha.lan" in egress_guard._ceiling_extra_hosts()


def test_ceiling_survives_house_hosts_raising(monkeypatch, caplog):
    from services import egress_guard

    def boom():
        raise RuntimeError("x")

    monkeypatch.setattr(connection, "house_hosts", boom)
    assert isinstance(egress_guard._ceiling_extra_hosts(), frozenset)
    assert "house host enumeration failed" in caplog.text


def test_house_tools_ids_appear_nowhere_else_in_product_code():
    """The availability gate is the ``ToolSpec.available`` field; no module names a house tool."""
    from pathlib import Path

    root = Path(tools_mod.__file__).resolve().parents[1]
    # The catalog's core-name set and one routing comment (the label is deliberately absent).
    allowed = {
        "services/tools.py",
        "services/unified_tools.py",
        "services/routing.py",
        "services/speaker/tools.py",  # LUM-907: the speaker turn's fixed tool list names them
    }
    hits = []
    for path in root.rglob("*.py"):
        rel = path.relative_to(root).as_posix()
        if rel.startswith(("tests/", "services/house/")) or rel in allowed:
            continue
        text = path.read_text()
        if "house_state" in text or "house_timeline" in text:
            hits.append(rel)
    assert hits == []


def test_registry_hides_house_ids_and_the_generic_routers_refuse_them():
    from connectors.registry import DEDICATED_SURFACES
    from connectors.registry import OPERATOR_MANAGED_CONNECTORS
    from connectors.registry import iter_registered_with_descriptions
    from fastapi import HTTPException
    from routes.connector_credentials import _reject_operator_managed

    assert OPERATOR_MANAGED_CONNECTORS == frozenset(DEDICATED_SURFACES)
    listed = {row["id"] for row in iter_registered_with_descriptions()}
    assert not listed & {"homeassistant", "frigate", "system_smtp"}
    for cid in ("homeassistant", "frigate"):
        with pytest.raises(HTTPException) as exc:
            _reject_operator_managed(cid)
        assert exc.value.status_code == 422 and exc.value.detail["code"] == "use_house_admin"
        assert (
            "Settings → Apps → Home Assistant (/api/v1/admin/house)" in exc.value.detail["message"]
        )
    with pytest.raises(HTTPException) as exc:
        _reject_operator_managed("system_smtp")
    assert exc.value.detail == {
        "code": "use_system_mail_admin",
        "connector": "system_smtp",
        "message": (
            "'system_smtp' is operator-managed; configure it at "
            "Admin → System mail (/api/v1/admin/system-mail)."
        ),
    }


@pytest.mark.parametrize(
    ("sent", "read"),
    [
        ("garage", ["garage"]),
        ("['garage']", ["garage"]),
        ('["garage", "front door"]', ["garage", "front door"]),
        ("[]", []),
        ("", []),
        (None, []),
        (["garage"], ["garage"]),
    ],
)
def test_things_takes_one_name_or_a_list_written_as_text(monkeypatch, sent, read):
    import services.house as house

    seen = []
    monkeypatch.setattr(tools_mod, "spec_available", lambda _spec: True)
    monkeypatch.setattr(house, "read_state", lambda things: seen.append(things))
    monkeypatch.setattr(house, "render_state", lambda _result: '{"things":[]}')
    tools_mod.run_tool("house_state", {"things": sent}, user_id="u1")
    assert seen == [read]
