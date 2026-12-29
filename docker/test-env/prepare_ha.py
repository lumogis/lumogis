# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Onboard the test Home Assistant and hand back two tokens (LUM-1100).

Run by ``scripts/test-env.sh`` inside the test-runner image, on the run's
internal network, after ``prepare_dbs.py`` and before the test command. It:

* creates the owner ``lumogis-tests`` (admin) through the onboarding API and
  a long-lived token for it;
* creates the non-admin user ``lumogis-connector`` ("Lumogis connector", group
  ``system-users``), logs in as it and creates its long-lived token;
* sets up the voice side (LUM-907): areas ``kitchen``, ``hallway`` and ``living room``
  (with the windows of LUM-1115 in them and
  the two dimmable lights of LUM-1214 in the living room), the Lumogis config entry (pointing at
  ``lumogis-stub``), a Wyoming voice (``wyoming-stub``, German and English), the Assist pipeline
  ``Lumogis test`` with "prefer handling commands locally" on, and the garage switch unexposed
  from Assist;
* makes two ``local_todo`` lists, "Shopping list" and "Garage jobs" (LUM-1198);
* checks that the house is ready: required integrations loaded, every contract
  entity answering, last night readable through the logbook and the history,
  and the Frigate stub on the same night;
* writes the two tokens to ``--token-dir`` (``owner`` and ``user``, mode 600).

It never prints a token, a password or an auth code. Exit 1 on any failed step.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from datetime import timezone
from typing import Any
from typing import Callable

import httpx
from websockets.sync.client import connect

REQUIRED_COMPONENTS = {
    "api", "frontend", "history", "logbook", "recorder", "template", "script",
    "input_boolean", "alarm_control_panel", "config", "lumogis_test_night",
    "conversation", "assist_pipeline", "assist_satellite", "lumogis_test_satellite", "lumogis",
    "tts", "wyoming", "automation", "sun",
}  # fmt: skip
CONTRACT_ENTITIES = (
    "light.porch",
    "light.hallway",
    "light.kitchen",
    "light.floor_lamp",
    "light.ceiling_spots",
    "lock.front_door",
    "alarm_control_panel.house_alarm",
    "switch.garage_door_opener",
    "script.leave_home",
    "sensor.lumogis_test_off_limits_calls",
    "assist_satellite.test_kitchen",
    "sensor.lumogis_test_announcements",
    "binary_sensor.left_sash",
    "binary_sensor.right_sash",
    "binary_sensor.kitchen_pane",
    "binary_sensor.bedcam_person_occupancy",
)  # conversation.lumogis reads "unknown" until the first sentence: _prepare_voice checks it exists
READY = "sensor.lumogis_test_night"
PIPELINE_NAME = "Lumogis test"
# Obviously fake: the stub accepts any `lspk_` bearer; Core's real tokens are minted in Core.
STUB_TOKEN = "lspk_TESTONLYNOTASECRET"
TODO_LISTS = (("Shopping list", "todo.shopping_list"), ("Garage jobs", "todo.garage_jobs"))
OWNER_USER = "lumogis-tests"
CONNECTOR_USER = "lumogis-connector"


class StepFailed(Exception):
    """A preparation step failed; the message carries the step and status, no secrets."""


def log(msg: str) -> None:
    print(f"[prepare-ha] {msg}", file=sys.stderr, flush=True)


def _wait(what: str, probe: Callable[[], Any], timeout_s: float) -> Any:
    deadline = time.monotonic() + timeout_s
    last: Exception | None = None
    while time.monotonic() < deadline:
        try:
            return probe()
        except Exception as exc:  # noqa: BLE001 - retried until the deadline
            last = exc
            time.sleep(1)
    raise StepFailed(f"{what} not ready after {timeout_s:.0f}s: {last}")


def _expect(resp: httpx.Response, step: str, status: int = 200) -> httpx.Response:
    if resp.status_code != status:
        raise StepFailed(f"{step}: HTTP {resp.status_code} {resp.text[:200]}")
    return resp


def _utc_z(iso: str) -> str:
    return datetime.fromisoformat(iso).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ws_url(ha_url: str) -> str:
    return ha_url.replace("http://", "ws://", 1).replace("https://", "wss://", 1) + "/api/websocket"


def _ws_call(ws: Any, msg_id: int, payload: dict[str, Any], step: str) -> Any:
    ws.send(json.dumps({"id": msg_id, **payload}))
    reply = json.loads(ws.recv(timeout=15))
    if reply.get("id") != msg_id or not reply.get("success"):
        err = reply.get("error") or {}
        raise StepFailed(
            f"{step}: websocket refused ({err.get('code')}: {str(err.get('message'))[:120]})"
        )
    return reply.get("result")


@contextmanager
def _ws_session(ha_url: str, access_token: str, step: str) -> Iterator[Any]:
    with connect(_ws_url(ha_url), open_timeout=10) as ws:
        if json.loads(ws.recv(timeout=15)).get("type") != "auth_required":
            raise StepFailed(f"{step}: websocket did not ask for auth")
        ws.send(json.dumps({"type": "auth", "access_token": access_token}))
        if json.loads(ws.recv(timeout=15)).get("type") != "auth_ok":
            raise StepFailed(f"{step}: websocket auth refused")
        yield ws


def _ws_long_lived(ha_url: str, access_token: str, client_name: str) -> str:
    step = f"long-lived token for {client_name}"
    with _ws_session(ha_url, access_token, step) as ws:
        token = _ws_call(
            ws,
            1,
            {"type": "auth/long_lived_access_token", "client_name": client_name, "lifespan": 1},
            step,
        )
    if not isinstance(token, str) or not token:
        raise StepFailed(f"{step}: no token returned")
    return token


def _exchange_code(client: httpx.Client, ha_url: str, code: str, step: str) -> str:
    resp = _expect(
        client.post(
            f"{ha_url}/auth/token",
            data={"grant_type": "authorization_code", "code": code, "client_id": f"{ha_url}/"},
        ),
        step,
    )
    return resp.json()["access_token"]


def _create_owner(client: httpx.Client, ha_url: str, timeout_s: float) -> str:
    _wait("onboarding", lambda: _onboarding_ready(client, ha_url), timeout_s)
    resp = _expect(
        client.post(
            f"{ha_url}/api/onboarding/users",
            json={
                "client_id": f"{ha_url}/",
                "name": "Test owner",
                "username": OWNER_USER,
                "password": secrets.token_urlsafe(24),
                "language": "en",
            },
        ),
        "onboarding user step",
    )
    access = _exchange_code(client, ha_url, resp.json()["auth_code"], "owner token exchange")
    return _ws_long_lived(ha_url, access, OWNER_USER)


def _onboarding_ready(client: httpx.Client, ha_url: str) -> None:
    steps = _expect(client.get(f"{ha_url}/api/onboarding"), "onboarding status").json()
    user = next((s for s in steps if s.get("step") == "user"), None)
    if user is None:
        raise RuntimeError("no user step listed")
    if user.get("done"):
        raise SystemExit("[prepare-ha] the user step is already done: the fixture is not fresh")


def _create_connector(client: httpx.Client, ha_url: str, owner_token: str) -> str:
    password = secrets.token_urlsafe(24)
    with _ws_session(ha_url, owner_token, "create connector user") as ws:
        created = _ws_call(
            ws,
            1,
            {
                "type": "config/auth/create",
                "name": "Lumogis connector",
                "group_ids": ["system-users"],
                "local_only": False,
            },
            "create connector user",
        )
        _ws_call(
            ws,
            2,
            {
                "type": "config/auth_provider/homeassistant/create",
                "user_id": created["user"]["id"],
                "username": CONNECTOR_USER,
                "password": password,
            },
            "create connector credentials",
        )
    cid = f"{ha_url}/"
    flow = _expect(
        client.post(
            f"{ha_url}/auth/login_flow",
            json={"client_id": cid, "handler": ["homeassistant", None], "redirect_uri": cid},
        ),
        "connector login flow",
    ).json()
    done = _expect(
        client.post(
            f"{ha_url}/auth/login_flow/{flow['flow_id']}",
            json={"client_id": cid, "username": CONNECTOR_USER, "password": password},
        ),
        "connector login",
    ).json()
    if done.get("type") != "create_entry":
        raise StepFailed(f"connector login: flow ended with {done.get('type')}")
    access = _exchange_code(client, ha_url, done["result"], "connector token exchange")
    return _ws_long_lived(ha_url, access, "lumogis-connector")


def _prepare_voice(client: httpx.Client, ha_url: str, stub_url: str, owner_token: str) -> None:
    """Areas, the Lumogis config entry, the pipeline and the unexposed garage (LUM-907)."""
    auth = {"Authorization": f"Bearer {owner_token}"}
    _expect(client.post(f"{stub_url}/api/stub/reset"), "lumogis stub reset")
    with _ws_session(ha_url, owner_token, "voice setup") as ws:
        n = 0

        def call(payload: dict[str, Any], step: str) -> Any:
            nonlocal n
            n += 1
            return _ws_call(ws, n, payload, step)

        areas = {
            a["name"].lower(): a["area_id"]
            for a in call({"type": "config/area_registry/list"}, "areas")
        }
        for name in ("Kitchen", "Hallway", "Living Room"):
            if name.lower() not in areas:
                made = call(
                    {"type": "config/area_registry/create", "name": name}, f"create area {name}"
                )
                areas[name.lower()] = made["area_id"]
        for entity_id, area in (
            ("binary_sensor.left_sash", "living room"),
            ("binary_sensor.right_sash", "living room"),
            ("binary_sensor.bedcam_person_occupancy", "living room"),
            ("binary_sensor.kitchen_pane", "kitchen"),
            ("light.kitchen", "kitchen"),
            ("light.hallway", "hallway"),
            ("light.floor_lamp", "living room"),
            ("light.ceiling_spots", "living room"),
            ("assist_satellite.test_kitchen", "kitchen"),
        ):
            call(
                {
                    "type": "config/entity_registry/update",
                    "entity_id": entity_id,
                    "area_id": areas[area],
                },
                f"area of {entity_id}",
            )
        call(
            {
                "type": "homeassistant/expose_entity",
                "assistants": ["conversation"],
                "entity_ids": ["switch.garage_door_opener"],
                "should_expose": False,
            },
            "unexpose the garage switch",
        )

    flow = _expect(
        client.post(
            f"{ha_url}/api/config/config_entries/flow", headers=auth, json={"handler": "lumogis"}
        ),
        "start the Lumogis config flow",
    ).json()
    done = _expect(
        client.post(
            f"{ha_url}/api/config/config_entries/flow/{flow['flow_id']}",
            headers=auth,
            json={"url": stub_url, "token": STUB_TOKEN},
        ),
        "finish the Lumogis config flow",
    ).json()
    if done.get("type") != "create_entry":
        raise StepFailed(f"Lumogis config flow ended with {done.get('type')} {done.get('errors')}")

    def conversation_entity() -> None:
        _expect(
            client.get(f"{ha_url}/api/states/conversation.lumogis", headers=auth),
            "conversation.lumogis",
        )

    _wait("the Lumogis conversation entity", conversation_entity, 30)
    with _ws_session(ha_url, owner_token, "pipeline") as ws:
        _ws_call(
            ws,
            1,
            {
                "type": "assist_pipeline/pipeline/create",
                "name": PIPELINE_NAME,
                "language": "en",
                "conversation_engine": "conversation.lumogis",
                "conversation_language": "en",
                "stt_engine": None,
                "stt_language": None,
                "tts_engine": None,
                "tts_language": None,
                "tts_voice": None,
                "wake_word_entity": None,
                "wake_word_id": None,
                "prefer_local_intents": True,
            },
            "create the Lumogis pipeline",
        )


def _prepare_wyoming(client: httpx.Client, ha_url: str, host: str, owner_token: str) -> None:
    """A voice that runs at home, added the way a household adds Piper (LUM-1218)."""
    auth = {"Authorization": f"Bearer {owner_token}"}
    flow = _expect(
        client.post(
            f"{ha_url}/api/config/config_entries/flow", headers=auth, json={"handler": "wyoming"}
        ),
        "start the Wyoming config flow",
    ).json()
    done = _expect(
        client.post(
            f"{ha_url}/api/config/config_entries/flow/{flow['flow_id']}",
            headers=auth,
            json={"host": host, "port": 10200},
        ),
        "finish the Wyoming config flow",
    ).json()
    if done.get("type") != "create_entry":
        raise StepFailed(f"Wyoming config flow ended with {done.get('type')} {done.get('errors')}")

    def voices() -> None:
        for entity_id in ("tts.piper", "tts.lumogis"):
            _expect(client.get(f"{ha_url}/api/states/{entity_id}", headers=auth), entity_id)

    _wait("the two voices", voices, 30)


def _prepare_lists(client: httpx.Client, ha_url: str, owner_token: str) -> None:
    """The household's to-do lists, made the way a household makes them (LUM-1198)."""
    auth = {"Authorization": f"Bearer {owner_token}"}
    for name, entity_id in TODO_LISTS:
        flow = _expect(
            client.post(
                f"{ha_url}/api/config/config_entries/flow",
                headers=auth,
                json={"handler": "local_todo"},
            ),
            f"start the flow for {name}",
        ).json()
        done = _expect(
            client.post(
                f"{ha_url}/api/config/config_entries/flow/{flow['flow_id']}",
                headers=auth,
                json={"todo_list_name": name},
            ),
            f"make the list {name}",
        ).json()
        if done.get("type") != "create_entry":
            raise StepFailed(f"list {name}: flow ended with {done.get('type')}")

        def listed() -> None:
            _expect(client.get(f"{ha_url}/api/states/{entity_id}", headers=auth), entity_id)

        _wait(f"the list {entity_id}", listed, 30)


def _check_house(client: httpx.Client, ha_url: str, frigate_url: str, owner_token: str) -> int:
    auth = {"Authorization": f"Bearer {owner_token}"}

    def get(path: str, **kw: Any) -> httpx.Response:
        return client.get(f"{ha_url}{path}", headers=auth, **kw)

    components = set(_expect(get("/api/config"), "config").json()["components"])
    missing = sorted(REQUIRED_COMPONENTS - components)
    if missing:
        raise StepFailed(
            f"integrations missing from /api/config: {', '.join(missing)} "
            "(frontend missing means the wheel is absent offline, and logbook goes with it)"
        )

    def sensor_ready() -> dict[str, Any]:
        state = _expect(get(f"/api/states/{READY}"), "readiness sensor").json()
        if state["state"] == "error":
            raise SystemExit(f"[prepare-ha] the seed failed: {state['attributes'].get('message')}")
        if state["state"] != "ready":
            raise RuntimeError(f"sensor reads {state['state']}")
        return state["attributes"]

    night = _wait("the seed (sensor.lumogis_test_night)", sensor_ready, 120)

    for eid in CONTRACT_ENTITIES:
        state = _expect(get(f"/api/states/{eid}"), f"state of {eid}").json()["state"]
        if state in ("unavailable", "unknown"):
            raise StepFailed(f"{eid} is {state} (a template backed by a wrong helper id?)")
    calls = get("/api/states/sensor.lumogis_test_off_limits_calls").json()["state"]
    if calls != "0":
        raise StepFailed(f"the off-limits call record reads {calls} before any test call")

    start, end = _utc_z(night["window_start"]), _utc_z(night["window_end"])

    def porch_row() -> None:
        rows = _expect(
            get(f"/api/logbook/{start}", params={"entity": "light.porch", "end_time": end}),
            "logbook",
        ).json()
        if not any(r.get("state") == "on" for r in rows):
            raise RuntimeError("no porch 'on' row yet")

    _wait("the porch row in the logbook", porch_row, 30)

    def lock_history() -> None:
        # The history API reads empty for a window that ends before the
        # recorder's oldest known state; this proves the seed lowered it.
        rows = _expect(
            get(
                f"/api/history/period/{start}",
                params={"filter_entity_id": "lock.front_door", "end_time": end},
            ),
            "history",
        ).json()
        if not rows or not any(r.get("state") == "unlocked" for r in rows[0]):
            raise RuntimeError("no lock history for the night yet")

    _wait("the lock history", lock_history, 30)

    _expect(client.get(f"{frigate_url}/api/version"), "frigate stub version")
    stub = _expect(client.get(f"{frigate_url}/api/stub/night"), "frigate stub night").json()
    for key in ("night_date", "time_zone", "window_start", "window_end"):
        if stub.get(key) != night.get(key):
            raise StepFailed(
                "Home Assistant and the Frigate stub resolved different nights "
                f"({key}: a start across 06:00 local, or a time-zone wiring bug); re-run"
            )

    _expect(
        client.post(
            f"{ha_url}/api/services/lumogis_test_night/reset_off_limits_calls",
            headers=auth,
            json={},
        ),
        "reset the off-limits call record",
    )
    log(
        f"ready ({night['steps']} seeded steps, night {night['night_date']}, "
        f"{night['time_zone']}, 2 users)"
    )
    return int(night["steps"])


def _write_token(path: str, token: str) -> None:
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(token)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ha-url", default="http://homeassistant:8123")
    parser.add_argument("--frigate-url", default="http://frigate-stub:5000")
    parser.add_argument("--stub-url", default="http://lumogis-stub:5100")
    parser.add_argument("--wyoming-host", default="wyoming-stub")
    parser.add_argument("--token-dir", required=True)
    parser.add_argument(
        "--timeout", type=float, default=240, help="seconds to wait for the onboarding API"
    )
    args = parser.parse_args(argv)
    if not os.path.isdir(args.token_dir):
        log(f"--token-dir {args.token_dir} is not a directory")
        return 1
    ha_url, frigate_url = args.ha_url.rstrip("/"), args.frigate_url.rstrip("/")
    try:
        with httpx.Client(timeout=10) as client:
            owner = _create_owner(client, ha_url, args.timeout)
            user = _create_connector(client, ha_url, owner)
            _prepare_voice(client, ha_url, args.stub_url.rstrip("/"), owner)
            _prepare_wyoming(client, ha_url, args.wyoming_host, owner)
            _prepare_lists(client, ha_url, owner)
            _check_house(client, ha_url, frigate_url, owner)
        _write_token(os.path.join(args.token_dir, "owner"), owner)
        _write_token(os.path.join(args.token_dir, "user"), user)
    except StepFailed as exc:
        log(f"FAILED: {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001 - an unexpected reply shape or a websocket error
        # The type and a short message only: never a response body or a token.
        log(f"FAILED: {type(exc).__name__}: {str(exc)[:200]}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
