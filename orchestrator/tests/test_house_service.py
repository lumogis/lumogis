# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``read_timeline`` end to end over fake Home Assistant and Frigate transports."""

import json
import threading
from datetime import datetime
from datetime import timedelta
from datetime import timezone

import httpx
import pytest
import services.house as house
from services.house import connection
from services.house import service
from services.house.errors import HouseBusy
from services.house.errors import HouseReadError
from services.house.windows import BadWindow
from tests._house_fakes import event
from tests._house_fakes import iso

from tests import _house_fakes as fakes

NOW = datetime(2026, 12, 23, 3, 30, tzinfo=timezone.utc)  # 09:00 on the 23rd in Kolkata
NIGHT = datetime(2026, 12, 22, 20, 44, tzinfo=timezone.utc)  # 02:14 on the 23rd in Kolkata


def logbook_rows():
    return [
        {
            "when": iso(NIGHT - timedelta(hours=4)),
            "name": "Front door",
            "entity_id": "lock.front_door",
            "state": "unlocked",
        },
        {"when": iso(NIGHT), "name": "Porch", "entity_id": "light.porch", "state": "on"},
    ]


def out(result):
    return json.loads(house.render_timeline(result))


def test_overnight_reads_logbook_and_cameras_and_renders_lines(monkeypatch):
    ha = fakes.FakeHA(logbook=logbook_rows())
    fr = fakes.FakeFrigate(events=[event("front_door", "person", NIGHT, zones=["porch"])])
    fakes.connect(monkeypatch, ha=ha, frigate=fr)
    body = out(service.read_timeline("overnight", now=NOW))
    assert body["lines"] == [
        "22:14 Front door: unlocked",
        "02:14 Porch: turned on",
        "02:14 Front door camera: person (porch)",
    ]
    assert body["cameras"] == "connected" and body["time_zone"] == "Asia/Kolkata"
    assert all(r.method in ("GET", "POST") for r in ha.requests + fr.requests)


def test_without_frigate_cameras_not_connected(monkeypatch):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(logbook=logbook_rows()))
    assert out(service.read_timeline("overnight", now=NOW))["cameras"] == "not_connected"


def test_frigate_unreachable_keeps_ha_lines_and_says_so(monkeypatch):
    def down(req):
        raise httpx.ConnectError("no route to 10.0.0.6")

    fakes.connect(monkeypatch, ha=fakes.FakeHA(logbook=logbook_rows()), frigate=down)
    body = out(service.read_timeline("overnight", now=NOW))
    assert body["cameras"] == "unreachable" and "couldn't read the cameras" in body["note"]
    assert len(body["lines"]) == 2 and "10.0.0.6" not in json.dumps(body)


def test_full_page_triggers_person_read_and_keeps_oldest_person(monkeypatch):
    cars = [event("street", "car", NIGHT + timedelta(minutes=i)) for i in range(1, 201)]
    visitor = event("front_door", "person", NIGHT - timedelta(hours=3))  # older than the 200 newest
    fr = fakes.FakeFrigate(events=cars + [visitor])
    fakes.connect(monkeypatch, ha=fakes.FakeHA(), frigate=fr)
    body = out(service.read_timeline("overnight", now=NOW))
    assert any("Front door camera: person" in line for line in body["lines"])
    assert "at least 200 camera events" in body["note"]
    queries = [r.url.params for r in fr.requests if r.url.path == "/api/events"]
    assert len(queries) == 2 and queries[1]["labels"] == "person"


def test_fewer_than_200_events_no_second_read(monkeypatch):
    fr = fakes.FakeFrigate(events=[event("front_door", "person", NIGHT)])
    fakes.connect(monkeypatch, ha=fakes.FakeHA(), frigate=fr)
    service.read_timeline("overnight", now=NOW)
    assert len([r for r in fr.requests if r.url.path == "/api/events"]) == 1


def test_second_frigate_read_failure_keeps_first_page(monkeypatch):
    cars = [event("street", "car", NIGHT + timedelta(minutes=i)) for i in range(1, 201)]
    state = {"n": 0}
    base = fakes.FakeFrigate(events=cars)

    def flaky(req):
        if req.url.path == "/api/events":
            state["n"] += 1
            if state["n"] == 2:
                return httpx.Response(500)
        return base(req)

    fakes.connect(monkeypatch, ha=fakes.FakeHA(), frigate=flaky)
    body = out(service.read_timeline("overnight", now=NOW))
    assert body["cameras"] == "connected" and "oldest camera events" in body["note"]


def test_about_unmatched_returns_not_found_without_reads(monkeypatch):
    ha = fakes.FakeHA()
    fakes.connect(monkeypatch, ha=ha, frigate=fakes.FakeFrigate())
    body = out(service.read_timeline("overnight", "garden shed", now=NOW))
    assert body["not_found"] == ["garden shed"] and body["lines"] == []
    assert not [r for r in ha.requests if "logbook" in r.url.path or "history" in r.url.path]


def test_about_entity_only_skips_frigate_and_reads_history(monkeypatch):
    ha = fakes.FakeHA(logbook=logbook_rows())
    fr = fakes.FakeFrigate(cameras=["driveway"])
    fakes.connect(monkeypatch, ha=ha, frigate=fr)
    body = out(service.read_timeline("overnight", "front door", now=NOW))
    assert body["cameras"] == "not_asked"
    assert not [r for r in fr.requests if r.url.path == "/api/events"]
    logbook = next(r for r in ha.requests if "logbook" in r.url.path)
    assert logbook.url.params["entity"] == "lock.front_door"
    assert any("history/period" in r.url.path for r in ha.requests)


def test_about_label_reads_cameras_with_label_filter_and_unfiltered_logbook(monkeypatch):
    ha = fakes.FakeHA(logbook=logbook_rows())
    fr = fakes.FakeFrigate(
        events=[event("front_door", "person", NIGHT), event("front_door", "cat", NIGHT)]
    )
    fakes.connect(monkeypatch, ha=ha, frigate=fr)
    body = out(service.read_timeline("overnight", "person", now=NOW))
    assert [line for line in body["lines"] if "camera" in line] == [
        "02:14 Front door camera: person"
    ]
    assert "entity" not in next(r for r in ha.requests if "logbook" in r.url.path).url.params


def test_excluded_camera_in_about_is_unknown_and_never_read(monkeypatch):
    fr = fakes.FakeFrigate(
        cameras=["bedroom", "driveway"], events=[event("bedroom", "person", NIGHT)]
    )
    fakes.connect(monkeypatch, ha=fakes.FakeHA(), frigate=fr, excluded=["bedroom"])
    body = out(service.read_timeline("overnight", "bedroom", now=NOW))
    assert body["not_found"] == ["bedroom"]
    assert not [r for r in fr.requests if r.url.path == "/api/events"]
    full = out(service.read_timeline("overnight", now=NOW))
    assert not any("Bedroom" in line for line in full["lines"])


def test_logbook_row_linked_only_by_context_entity_id_dropped_when_camera_excluded(monkeypatch):
    rows = logbook_rows() + [
        {
            "when": iso(NIGHT),
            "name": "Porch light",
            "entity_id": "light.porch",
            "state": "on",
            "context_entity_id": "binary_sensor.driveway_person_occupancy",
        }
    ]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(logbook=rows), excluded=["driveway"])
    assert len(out(service.read_timeline("overnight", now=NOW))["lines"]) == 2


def test_frigate_off_says_off_and_makes_no_request(monkeypatch):
    from services import credential_tiers

    fakes.connect(monkeypatch, ha=fakes.FakeHA())
    monkeypatch.setattr(credential_tiers, "household_get_record", lambda c: object())
    assert out(service.read_timeline("overnight", now=NOW))["cameras"] == "off"


def test_every_logbook_row_is_told_or_counted(monkeypatch):
    rows = [{"when": iso(NIGHT), "name": f"Thing {i}", "message": "pinged"} for i in range(1200)]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(logbook=rows))
    body = out(service.read_timeline("overnight", now=NOW))
    assert body["left_out"] + len(body["lines"]) - 1 == 1200  # the last line is the footer


def test_history_empty_for_old_window_uses_logbook_only(monkeypatch):
    ha = fakes.FakeHA(logbook=logbook_rows(), history=[])
    fakes.connect(monkeypatch, ha=ha)
    assert len(out(service.read_timeline("overnight", "front door", now=NOW))["lines"]) >= 1


def test_a_failing_log_is_a_note_and_history_still_answers(monkeypatch):
    hist = [
        [
            {
                "entity_id": "lock.front_door",
                "state": "locked",
                "last_changed": iso(NIGHT - timedelta(hours=9)),
            },
            {"state": "unlocked", "last_changed": iso(NIGHT)},
        ]
    ]
    ha = fakes.FakeHA(history=hist, fail={"/api/logbook": 404})
    fakes.connect(monkeypatch, ha=ha)
    body = out(service.read_timeline("overnight", "front door", now=NOW))
    assert "log just now" in body["note"]
    assert body["lines"] == ["02:14 Front door: unlocked"]  # the entity's name, not its id


def test_bad_window_raises_before_any_request(monkeypatch):
    ha = fakes.FakeHA()
    fakes.connect(monkeypatch, ha=ha)
    with pytest.raises(BadWindow):
        service.read_timeline("next_week", now=NOW)
    assert not [r for r in ha.requests if "logbook" in r.url.path]


def test_ha_token_refused_raises_auth(monkeypatch):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(fail={"/api/logbook": 401}))
    with pytest.raises(HouseReadError) as exc:
        service.read_timeline("overnight", now=NOW)
    assert exc.value.code == "auth"


def test_second_concurrent_reads_get_house_busy(monkeypatch):
    gate = threading.Event()
    entered = threading.Semaphore(0)

    def slow(*a, **k):
        entered.release()
        gate.wait(5)
        return None

    monkeypatch.setattr(service, "read_timeline", slow)
    monkeypatch.setattr(house, "BUSY_WAIT_SEC", 0.2)
    threads = [threading.Thread(target=house.timeline) for _ in range(2)]
    for t in threads:
        t.start()
    entered.acquire(timeout=2)
    entered.acquire(timeout=2)
    with pytest.raises(HouseBusy):
        house.timeline()
    gate.set()
    for t in threads:
        t.join(2)
    assert house._slots.acquire(blocking=False)  # both slots came back
    house._slots.release()


def test_house_hosts_swallow_failures(monkeypatch):
    from services import credential_tiers

    monkeypatch.setattr(
        credential_tiers,
        "household_get_payload",
        lambda k: (_ for _ in ()).throw(RuntimeError("db")),
    )
    assert connection.house_hosts() == set()
