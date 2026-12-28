# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Lumogis's Home Assistant component against the fixture, with a stub for Core (LUM-907).

Live: needs ``scripts/test-env.sh run --with home-assistant`` (``make test-env-home-assistant``).
Home Assistant here is the real pinned release with Lumogis's own component loaded and a
pipeline ``Lumogis test`` (conversation agent = the component, "prefer handling commands
locally" on). The component talks to ``lumogis-stub``, which records what reaches it.

``test_p0*`` are the Pass 0 probes: they record what Home Assistant does and assert only what
the plan's decisions rest on. Run with ``-s`` to see the record.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from websockets.sync.client import connect

from tests.integration import _ha_guard as guard

pytest_plugins = ["tests.integration._ha_fixtures"]

STUB_URL = os.environ.get("LUMOGIS_TEST_STUB_URL", "http://lumogis-stub:5100")
FALLBACK = "Lumogis isn't answering right now."
SATELLITE = "assist_satellite.test_kitchen"
ANNOUNCEMENTS = "sensor.lumogis_test_announcements"


def _ws_url() -> str:
    return (
        guard.ha_url().replace("http://", "ws://", 1).replace("https://", "wss://", 1)
        + "/api/websocket"
    )


class Socket:
    """One authenticated Home Assistant WebSocket; frames are kept in order."""

    def __init__(self, token: str) -> None:
        self.ws = connect(_ws_url(), open_timeout=10, max_size=None)
        self.frames: list[str] = []
        self.largest = 0
        self.n = 0
        first = json.loads(self.ws.recv(timeout=10))
        self.frames.append(first["type"])
        self.ws.send(json.dumps({"type": "auth", "access_token": token}))
        second = json.loads(self.ws.recv(timeout=10))
        self.frames.append(second["type"])

    def close(self) -> None:
        self.ws.close()

    def call(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, **payload}))
        raw = self.ws.recv(timeout=15)
        self.largest = max(self.largest, len(raw))
        return json.loads(raw)

    def run_pipeline(self, pipeline: str, text: str) -> list[dict[str, Any]]:
        """Run the intent stage on text; return every event up to ``run-end``."""
        self.n += 1
        self.ws.send(
            json.dumps(
                {
                    "id": self.n,
                    "type": "assist_pipeline/run",
                    "start_stage": "intent",
                    "end_stage": "intent",
                    "input": {"text": text},
                    "pipeline": pipeline,
                    "timeout": 30,
                }
            )
        )
        events: list[dict[str, Any]] = []
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            msg = json.loads(self.ws.recv(timeout=40))
            if msg.get("id") != self.n:
                continue
            if msg.get("type") == "result" and not msg.get("success"):
                events.append({"type": "result-error", "data": msg.get("error")})
                break
            if msg.get("type") == "event":
                events.append(msg["event"])
                if msg["event"]["type"] in ("run-end", "error"):
                    break
        return events


@pytest.fixture
def owner_ws(ha) -> Iterator[Socket]:
    sock = Socket(guard.ha_token())
    yield sock
    sock.close()


@pytest.fixture
def user_ws(ha_user) -> Iterator[Socket]:
    sock = Socket(guard.ha_user_token())
    yield sock
    sock.close()


@pytest.fixture
def stub() -> Iterator[httpx.Client]:
    with httpx.Client(base_url=STUB_URL, timeout=10) as client:
        try:
            client.post("/api/stub/reset").raise_for_status()
        except httpx.HTTPError as exc:
            guard.require_ha(exc, what="lumogis-stub")
        yield client
        client.post("/api/stub/reset")


@pytest.fixture
def pipeline_id(owner_ws: Socket) -> str:
    listing = owner_ws.call({"type": "assist_pipeline/pipeline/list"})
    assert listing["success"], listing
    found = [p for p in listing["result"]["pipelines"] if p["name"] == "Lumogis test"]
    assert found, listing["result"]["pipelines"]
    assert found[0]["conversation_engine"] == "conversation.lumogis"
    assert found[0].get("prefer_local_intents") is True
    return found[0]["id"]


def _speech(events: list[dict[str, Any]]) -> tuple[str | None, bool | None]:
    for ev in events:
        if ev["type"] == "intent-end":
            out = ev["data"]["intent_output"]
            speech = (out.get("response") or {}).get("speech", {}).get("plain", {}).get("speech")
            return speech, ev["data"].get("processed_locally")
    return None, None


def _record(label: str, **facts: Any) -> None:
    print(f"[P0] {label}: " + json.dumps(facts, default=str, sort_keys=True))


# ── Pass 0a: probes on the existing fixture ─────────────────────────────────────


def test_p0a_registries_and_unit_with_the_user_token(user_ws: Socket, ha_user):
    cfg = ha_user.get("/api/config")
    unit = cfg.json().get("unit_system", {}).get("temperature") if cfg.status_code == 200 else None
    results: dict[str, Any] = {}
    for cmd in (
        "config/area_registry/list",
        "config/device_registry/list",
        "config/entity_registry/list_for_display",
    ):
        reply = user_ws.call({"type": cmd})
        results[cmd] = (
            {
                "allowed": True,
                "rows": len(
                    reply["result"]
                    if cmd != "config/entity_registry/list_for_display"
                    else reply["result"].get("entities", [])
                ),
            }
            if reply.get("success")
            else {"allowed": False, "error": (reply.get("error") or {}).get("code")}
        )
    _record(
        "P0.2 registries with the user token",
        frames=user_ws.frames,
        config_status=cfg.status_code,
        temperature_unit=unit,
        largest_message=user_ws.largest,
        **{k.split("/")[1]: v for k, v in results.items()},
    )
    assert user_ws.frames == ["auth_required", "auth_ok"]
    assert cfg.status_code == 200
    assert unit == "°C"


# ── Pass 0b: the component and the stand-in satellite ───────────────────────────


def test_p0_1_announce_with_the_user_token(ha_user, ha):
    before = int(ha.get(f"/api/states/{ANNOUNCEMENTS}").json()["state"])
    resp = ha_user.post(
        "/api/services/assist_satellite/announce",
        json={"entity_id": SATELLITE, "message": "hello from the test", "preannounce": True},
    )
    after = ha.get(f"/api/states/{ANNOUNCEMENTS}").json()
    _record(
        "P0.1 announce with the user token",
        status=resp.status_code,
        announcements=after["attributes"]["announcements"][-1:],
    )
    assert resp.status_code == 200, resp.text
    assert int(after["state"]) == before + 1
    assert after["attributes"]["announcements"][-1]["message"] == "hello from the test"


SENTENCES = (
    "turn on the kitchen light",
    "kitchen light off",
    "is the garage open",
    "what's for dinner",
    "open the garage",
)


def test_p0_4_which_sentences_reach_the_agent(owner_ws: Socket, pipeline_id: str, stub, ha):
    seen: dict[str, Any] = {}
    for text in SENTENCES:
        stub.post("/api/stub/reset")
        events = owner_ws.run_pipeline(pipeline_id, text)
        speech, local = _speech(events)
        reached = [r.get("text") for r in stub.get("/api/stub/requests").json()]
        seen[text] = {
            "speech": speech,
            "processed_locally": local,
            "reached_agent": text in reached,
        }
    state = ha.get("/api/states/light.kitchen").json()["state"]
    _record(
        "P0.4 pipeline routing (CONTROL flag: " + os.environ.get("P0_NOTE", "off") + ")",
        sentences=seen,
        kitchen_after=state,
    )
    assert seen["what's for dinner"]["reached_agent"] is True
    assert seen["what's for dinner"]["speech"] == "stub answer"


def test_p0_5_lumogis_down(owner_ws: Socket, pipeline_id: str, stub, ha):
    ha.post("/api/services/light/turn_on", json={"entity_id": "light.kitchen"})
    stub.post("/api/stub/down")
    local = owner_ws.run_pipeline(pipeline_id, "turn off the kitchen light")
    asked = owner_ws.run_pipeline(pipeline_id, "what's for dinner")
    state = ha.get("/api/states/light.kitchen").json()["state"]
    _record("P0.5 Lumogis down", local=_speech(local), asked=_speech(asked), kitchen_after=state)
    assert _speech(asked)[0] == FALLBACK


# ── The component's contract with Home Assistant and Core (H8–H12) ────────────────────────────

PAYLOAD_KEYS = {
    "v", "text", "conversation_id", "language", "device_id", "satellite_id", "area_id",
    "timeout_s", "speaker_claim",
}  # fmt: skip


def _reached(stub: httpx.Client) -> list[dict[str, Any]]:
    return stub.get("/api/stub/requests").json()


def test_h8_an_exact_command_is_answered_by_home_assistant_and_never_reaches_lumogis(
    owner_ws: Socket, pipeline_id: str, stub, ha
):
    ha.post("/api/services/light/turn_on", json={"entity_id": "light.kitchen"})
    events = owner_ws.run_pipeline(pipeline_id, "kitchen light off")
    assert ha.get("/api/states/light.kitchen").json()["state"] == "off"
    assert _speech(events)[1] is True  # processed locally
    assert _reached(stub) == []


def test_h9_an_unmatched_sentence_reaches_lumogis_with_only_the_contract_keys(
    owner_ws: Socket, pipeline_id: str, stub
):
    events = owner_ws.run_pipeline(pipeline_id, "what's for dinner")
    assert _speech(events)[0] == "stub answer"
    sent = _reached(stub)
    assert len(sent) == 1
    body = sent[0]
    assert set(body) <= PAYLOAD_KEYS
    assert {"v", "text", "conversation_id", "timeout_s", "language"} <= set(body)
    assert body["text"] == "what's for dinner" and body["v"] == 1
    assert None not in body.values()  # optional keys are left out, never sent as null
    assert "exposed_entities" not in body


def test_h10_with_lumogis_down_exact_commands_still_work_and_the_rest_gets_the_fixed_sentence(
    owner_ws: Socket, pipeline_id: str, stub, ha
):
    ha.post("/api/services/light/turn_on", json={"entity_id": "light.kitchen"})
    stub.post("/api/stub/down")
    started = time.monotonic()
    local = owner_ws.run_pipeline(pipeline_id, "turn off the kitchen light")
    asked = owner_ws.run_pipeline(pipeline_id, "what's for dinner")
    assert ha.get("/api/states/light.kitchen").json()["state"] == "off"
    assert _speech(local)[1] is True
    assert _speech(asked)[0] == FALLBACK
    assert time.monotonic() - started < 25


def test_h11_a_token_that_core_refuses_shows_invalid_auth_in_the_config_flow(ha):
    flow = ha.post("/api/config/config_entries/flow", json={"handler": "lumogis"}).json()
    done = ha.post(
        f"/api/config/config_entries/flow/{flow['flow_id']}",
        json={"url": STUB_URL, "token": "not-a-speaker-token"},
    ).json()
    assert done["type"] == "form" and done["errors"] == {"base": "invalid_auth"}
    ha.delete(f"/api/config/config_entries/flow/{flow['flow_id']}")


def test_h11b_reconfigure_keeps_the_entry_until_lumogis_accepts_the_new_token(
    owner_ws: Socket, pipeline_id: str, stub, ha
):
    listing = owner_ws.call({"type": "config_entries/get", "domain": "lumogis"})
    assert listing["success"], listing
    (entry,) = listing["result"]
    start = {"handler": "lumogis", "entry_id": entry["entry_id"]}

    def submit(token: str) -> dict[str, Any]:
        flow = ha.post("/api/config/config_entries/flow", json=start).json()
        assert flow["type"] == "form" and flow["step_id"] == "reconfigure", flow
        done = ha.post(
            f"/api/config/config_entries/flow/{flow['flow_id']}", json={"token": token}
        ).json()
        if done["type"] == "form":
            ha.delete(f"/api/config/config_entries/flow/{flow['flow_id']}")
        return done

    refused = submit("not-a-speaker-token")
    assert refused["type"] == "form" and refused["errors"] == {"base": "invalid_auth"}
    assert _speech(owner_ws.run_pipeline(pipeline_id, "what's for dinner"))[0] == "stub answer"

    new_bearer = "Bearer lspk_a_new_token"
    accepted = submit("lspk_a_new_token")  # the stub takes any lspk_ token
    assert accepted["type"] == "abort" and accepted["reason"] == "reconfigure_successful", accepted
    deadline = time.monotonic() + 20  # the update listener reloads the entry
    speech = sent = None
    while time.monotonic() < deadline and (speech, sent) != ("stub answer", new_bearer):
        speech = _speech(owner_ws.run_pipeline(pipeline_id, "what's for dinner"))[0]
        sent = stub.get("/api/stub/authorization").json()["authorization"]
        time.sleep(0.5)
    assert (speech, sent) == ("stub answer", new_bearer)


def test_h12_the_unexposed_garage_switch_is_not_operated_by_home_assistant_and_goes_to_lumogis(
    owner_ws: Socket, pipeline_id: str, stub, ha, clean_call_record
):
    """P0.4 recorded the branch: with the switch unexposed, HA does not match "open the garage";
    the sentence reaches the agent (Core's off-limits check is then the only guard)."""
    events = owner_ws.run_pipeline(pipeline_id, "open the garage")
    assert _speech(events)[1] is False
    assert ha.get("/api/states/switch.garage_door_opener").json()["state"] == "off"
    assert [r["text"] for r in _reached(stub)] == ["open the garage"]
    calls = ha.get("/api/states/sensor.lumogis_test_off_limits_calls").json()
    assert calls["state"] == "0"


# ── LUM-1120: the Repairs warning when Assist can say who is home ─────────────────────────────
#
# Every test below is named ``test_repairs_r…`` so ``-k repairs`` selects all of them.

ISSUE = "assist_reads_people"
VISITOR = "Test Visitor"
VISITOR_ID = "person.test_visitor"


def _lumogis_issues(ws: Socket) -> list[dict[str, Any]]:
    reply = ws.call({"type": "repairs/list_issues"})
    assert reply["success"], reply
    return [i for i in reply["result"]["issues"] if i["domain"] == "lumogis"]


def _wait_issues(ws: Socket, ready, timeout: float = 10) -> list[dict[str, Any]]:
    """Poll the Repairs list until ``ready(issues)``; the check is debounced by two seconds."""
    deadline = time.monotonic() + timeout
    issues = _lumogis_issues(ws)
    while not ready(issues) and time.monotonic() < deadline:
        time.sleep(0.5)
        issues = _lumogis_issues(ws)
    return issues


def _expose(ws: Socket, entity_id: str, should_expose: bool) -> None:
    reply = ws.call(
        {
            "type": "homeassistant/expose_entity",
            "assistants": ["conversation"],
            "entity_ids": [entity_id],
            "should_expose": should_expose,
        }
    )
    assert reply["success"], reply


def _exposed_to_conversation(ws: Socket, entity_id: str) -> bool:
    reply = ws.call({"type": "homeassistant/expose_entity/list"})
    assert reply["success"], reply
    return bool(reply["result"]["exposed_entities"].get(entity_id, {}).get("conversation", False))


@pytest.fixture
def visitor(owner_ws: Socket, ha) -> Iterator[str]:
    """A person of our own, so the test never touches the onboarding owner's."""
    created = owner_ws.call({"type": "person/create", "name": VISITOR})
    assert created["success"], created
    person_id = created["result"]["id"]
    deadline = time.monotonic() + 10
    while ha.get(f"/api/states/{VISITOR_ID}").status_code != 200 and time.monotonic() < deadline:
        time.sleep(0.3)
    try:
        yield VISITOR_ID
    finally:
        try:
            _expose(owner_ws, VISITOR_ID, False)
        finally:
            owner_ws.call({"type": "person/delete", "person_id": person_id})
        # The check is debounced: wait for it to see the clean house, so the next test starts clean.
        _wait_issues(owner_ws, lambda found: not found)


def test_repairs_r0_a_clean_fixture_has_no_lumogis_issue(owner_ws: Socket):
    # The fixture has no tracker and no motion sensor, and `person` is not exposed by default,
    # so the check raises nothing. It runs first of the Repairs tests.
    assert _lumogis_issues(owner_ws) == []


def test_repairs_r1_an_exposed_person_raises_one_fixable_repairs_issue(
    owner_ws: Socket, visitor: str
):
    _expose(owner_ws, visitor, True)
    issues = _wait_issues(owner_ws, lambda found: bool(found))
    _record("R1 issues", issues=[i["issue_id"] for i in issues])
    assert [i["issue_id"] for i in issues] == [ISSUE]
    assert issues[0]["is_fixable"] is True
    assert visitor in issues[0]["translation_placeholders"]["entities"]


def test_repairs_r1b_a_household_device_class_override_counts(owner_ws: Socket):
    eid = "binary_sensor.hall_sensor"
    try:
        shown = owner_ws.call({"type": "config/entity_registry/get", "entity_id": eid})
        assert shown["success"], shown  # the fixture's template sensor has a unique_id
        assert _lumogis_issues(owner_ws) == []  # a door sensor is not personal
        set_motion = owner_ws.call(
            {"type": "config/entity_registry/update", "entity_id": eid, "device_class": "motion"}
        )
        assert set_motion["success"], set_motion
        _expose(owner_ws, eid, True)
        issues = _wait_issues(owner_ws, lambda found: bool(found))
        assert [i["issue_id"] for i in issues] == [ISSUE]
        assert eid in issues[0]["translation_placeholders"]["entities"]

        back = owner_ws.call(
            {"type": "config/entity_registry/update", "entity_id": eid, "device_class": None}
        )
        assert back["success"], back
        assert _wait_issues(owner_ws, lambda found: not found) == []
    finally:
        owner_ws.call(
            {"type": "config/entity_registry/update", "entity_id": eid, "device_class": None}
        )
        _expose(owner_ws, eid, False)


def _fix_the_issue(ha: httpx.Client) -> dict[str, Any]:
    started = ha.post("/api/repairs/issues/fix", json={"handler": "lumogis", "issue_id": ISSUE})
    assert started.status_code == 200, started.text
    flow = started.json()
    assert flow["step_id"] == "confirm", flow
    done = ha.post(f"/api/repairs/issues/fix/{flow['flow_id']}", json={})
    assert done.status_code == 200, done.text
    return done.json()


def test_repairs_r2_the_fix_flow_unexposes_the_listed_entities_and_clears_the_issue(
    owner_ws: Socket, visitor: str, ha
):
    _expose(owner_ws, visitor, True)
    _wait_issues(owner_ws, lambda found: bool(found))
    assert _exposed_to_conversation(owner_ws, visitor) is True

    assert _fix_the_issue(ha)["type"] == "create_entry"

    assert _exposed_to_conversation(owner_ws, visitor) is False
    assert _wait_issues(owner_ws, lambda found: not found) == []


def test_repairs_r3_with_the_person_unexposed_who_is_home_reaches_lumogis(
    owner_ws: Socket, pipeline_id: str, stub, visitor: str, ha
):
    _expose(owner_ws, visitor, True)
    _wait_issues(owner_ws, lambda found: bool(found))
    # Exposed: Home Assistant may answer "who is home" itself. Its wording is not ours, so this
    # only records what happened; what the plan rests on is that the Repairs issue existed.
    exposed = owner_ws.run_pipeline(pipeline_id, "who is home")
    _record(
        "R3 person exposed",
        speech=_speech(exposed),
        reached_agent="who is home" in [r.get("text") for r in _reached(stub)],
    )

    stub.post("/api/stub/reset")
    assert _fix_the_issue(ha)["type"] == "create_entry"
    events = owner_ws.run_pipeline(pipeline_id, "who is home")
    _record("R3 person unexposed", speech=_speech(events))
    assert "who is home" in [r.get("text") for r in _reached(stub)]
