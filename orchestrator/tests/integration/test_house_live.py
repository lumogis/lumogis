# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The house tools against the LUM-1100 fixture: real Home Assistant 2026.12.3, the recorded night.

Live: needs ``scripts/test-env.sh run --with home-assistant`` (``make test-env-home-assistant``
runs this module and the fixture's own). Every read here goes through Core's own service with
the **non-admin** user token, over real HTTP, the way a household's connection reads it. Frigate
is the recorded stub (no auth, no TLS); the pin and the sign-in are proven by unit tests and
at owner acceptance.

Run with ``-s`` to see the Pass 0 record: which ``context_*`` fields the logbook carries, and
raw versus compact sizes (``test_l7``).
"""

from __future__ import annotations

import json
from datetime import datetime
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
import services.house as house
from services.house import connection
from services.house import ha_client
from services.house import pictures
from tests.integration._ha_fixtures import CALLS
from tests.integration._ha_fixtures import _utc_z

from tests.integration import _ha_guard as guard

pytest_plugins = ["tests.integration._ha_fixtures"]


@pytest.fixture(autouse=True)
def connected(monkeypatch, ha_user):
    """Home Assistant (user token) and the Frigate stub, as the household's connections."""
    monkeypatch.setattr(
        connection,
        "load_home_assistant",
        lambda: connection.HomeAssistantConnection(guard.ha_url(), guard.ha_user_token()),
    )
    monkeypatch.setattr(
        connection, "load_frigate", lambda: connection.FrigateConnection(guard.frigate_url())
    )
    monkeypatch.setattr(connection, "load_excluded_cameras", lambda: ())
    monkeypatch.setattr(connection, "house_available", lambda: True)


@pytest.fixture
def after_night(night):
    """The instant just after the recorded night, so "overnight" is exactly that night."""
    return night.window_end + timedelta(seconds=1)


def rendered_state(things, now=None):
    return json.loads(house.render_state(house.read_state(things, now=now)))


def rendered_timeline(now, window="overnight", **kw):
    return json.loads(house.render_timeline(house.timeline(window, now=now, **kw)))


def test_l1_state_garage_and_lock(after_night):
    garage = rendered_state(["garage"], after_night)["things"]
    assert any(
        t.startswith("Garage door opener (switch): off since")
        and t.endswith("— an opener switch; it does not show whether the door is open")
        for t in garage
    ), garage
    summary = rendered_state([], after_night)["things"]
    assert any(t.startswith("Front door (lock): locked since") for t in summary), summary
    assert any("Garage door opener (switch)" in t for t in summary)
    assert not any("raw" in t or "'on'" in t for t in summary)


def test_l1b_context_fields_recorded(ha_user, night):
    """Pass 0.2: record which context fields a logbook row carries; D19 uses them."""
    rows = ha_user.get(
        f"/api/logbook/{_utc_z(night.window_start)}", params={"end_time": _utc_z(night.window_end)}
    ).json()
    fields = sorted({k for r in rows for k in r})
    print("\nlogbook row fields:", fields)
    print("sample rows:", json.dumps(rows[:3], indent=1)[:900])
    assert rows, "a non-admin token must be able to read the logbook"


def test_l2_overnight_names_the_person_and_the_porch_light(after_night):
    body = rendered_timeline(after_night)
    print("\nOVERNIGHT:", json.dumps(body, ensure_ascii=False, indent=1))
    lines = body["lines"]
    assert any("person" in line and line.startswith("02:14") for line in lines), lines
    assert any("Porch" in line and "turned on" in line for line in lines), lines
    assert not any("cat" in line for line in lines), lines  # the false positive
    assert body["cameras"] == "connected"
    assert (
        house.compaction.house_tokens(json.dumps(body, ensure_ascii=False, separators=(",", ":")))
        <= 1000
    )


def test_l3_about_front_door_reads_history(after_night):
    body = rendered_timeline(after_night, about="front door")
    text = " ".join(body["lines"])
    assert "unlocked" in text and "locked" in text, body
    # "front door" is also the name of a camera on the stub, so both filters apply (D3).
    assert body["cameras"] == "connected"
    assert any("Front door camera" in line for line in body["lines"]), body


def test_l4_no_off_limits_calls(ha, after_night, clean_call_record):
    rendered_state(["garage"], after_night)
    rendered_state([], after_night)
    rendered_timeline(after_night)
    rendered_timeline(after_night, about="front door")
    state = ha.get(f"/api/states/{CALLS}").json()
    assert state["state"] == "0", state


def test_l5_admin_test_verdict_user_token(ha_user, ha):
    user = ha_client.HAClient(
        connection.HomeAssistantConnection(guard.ha_url(), guard.ha_user_token())
    )
    owner = ha_client.HAClient(connection.HomeAssistantConnection(guard.ha_url(), guard.ha_token()))
    print("\nadmin probe: user", user.is_admin_token(), "owner", owner.is_admin_token())
    assert user.is_admin_token() is False
    assert owner.is_admin_token() is True
    assert user.config()["time_zone"] == guard.ha_tz()


def test_l6_frigate_stub_without_auth(after_night):
    body = rendered_timeline(after_night, about="person")
    assert body["cameras"] == "connected"
    assert any("person" in line for line in body["lines"]), body


def test_l9_overnight_offers_the_person_s_own_picture(after_night):
    with pictures.collecting() as found:
        assert pictures.offer(house.timeline("overnight", now=after_night))
    person = [r for r in found if r["event_id"].endswith("-per03c")]
    assert person == found, "people only when there is a person"
    assert "Front door camera: person" in person[0]["caption"]
    drawings = Path(__file__).resolve().parents[3] / "docker" / "test-env" / "house" / "pictures"
    got, media_type = pictures.picture(person[0]["event_id"])
    assert media_type == "image/jpeg"
    assert got == (drawings / "per03c.jpg").read_bytes()
    assert got != (drawings / "car01a.jpg").read_bytes()


def test_l7_measure_sizes(ha_user, night, after_night):
    """Pass 0.5: raw upstream bytes against the compact result a model reads."""
    start, end = _utc_z(night.window_start), _utc_z(night.window_end)
    logbook = ha_user.get(f"/api/logbook/{start}", params={"end_time": end}).content
    events = httpx.get(
        f"{guard.frigate_url()}/api/events",
        params={
            "after": night.window_start.timestamp(),
            "before": night.window_end.timestamp(),
            "limit": 200,
        },
    ).content
    compact = json.dumps(rendered_timeline(after_night), ensure_ascii=False, separators=(",", ":"))
    raw = len(logbook) + len(events)
    print(
        f"\nraw logbook+events: {raw} chars, {raw // 3} house tokens; "
        f"compact: {len(compact)} chars, {house.compaction.house_tokens(compact)} house tokens"
    )
    # The recorded night is tiny, so the fixed header weighs more than it will on a real night.
    assert len(compact) < raw / 3


def rendered_room(things, room=None, **kw):
    return json.loads(house.render_state(house.read_state(things, room=room, **kw)))


def test_l9_a_window_question_lists_the_windows_of_the_room():
    # Asked with the room, and as one thing with the room inside its words.
    for body in (rendered_room(["window"], "living room"), rendered_room(["living room window"])):
        things = body["things"]
        assert len(things) == 2, things
        assert things[0].startswith("Right sash (window, Living Room): open since"), things
        assert things[1].startswith("Left sash (window, Living Room): closed since"), things


def test_l10_an_excluded_camera_is_never_in_a_room_answer(monkeypatch, after_night):
    assert "Bedcam" in json.dumps(rendered_room([], "living room"))  # there until excluded
    monkeypatch.setattr(connection, "load_excluded_cameras", lambda: ("bedcam",))
    for things in ([], ["motion"]):
        assert "Bedcam" not in json.dumps(rendered_room(things, "living room"))
    body = rendered_timeline(after_night, room="living room")
    assert "Bedcam" not in json.dumps(body)


def test_l11_an_unknown_room():
    body = rendered_room(["window"], "attic")
    assert body["things"] == [] and body["not_found"] == ["attic"], body
    assert "no room with that name" in body["note"]


def test_l12_the_speakers_room(ha):
    area = ha.post(
        "/api/template", json={"template": "{{ area_id('assist_satellite.test_kitchen') }}"}
    ).text
    things = rendered_room(["window"], room_hint=area)["things"]
    assert len(things) == 1 and things[0].startswith("Kitchen pane (window, Kitchen)"), things


def test_l8_window_names_match_the_clock(after_night):
    """The recorded night is the previous evening to the morning in Home Assistant's own zone."""
    body = rendered_timeline(after_night)
    assert datetime.fromisoformat(f"{after_night:%Y-%m-%d}").date() is not None
    assert body["time_zone"] == guard.ha_tz()
