# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The test house's night, its Frigate stub and its configuration (LUM-1100).

Pure unit tests for ``docker/test-env/house/house_night.py`` and
``frigate_stub.py`` (imported by path, because they ship outside the Python
package tree) and for the *text* of ``docker/test-env/ha/`` and
``compose.ha.yml``. The configuration checks only read files: they pass on a
config Home Assistant would reject, and ``make test-env-home-assistant`` is the
proof that the config works.
"""

from __future__ import annotations

import copy
import json
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from datetime import UTC
from datetime import date
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml

from tests.integration import _ha_guard

ROOT = Path(__file__).resolve().parents[2]
TEST_ENV = ROOT / "docker" / "test-env"
HOUSE = TEST_ENV / "house"
KOLKATA = ZoneInfo("Asia/Kolkata")


@pytest.fixture(scope="module")
def hn() -> Iterator[object]:
    """house_night, imported by path with its directory on sys.path for the module."""
    sys.path.insert(0, str(HOUSE))
    try:
        import house_night

        yield house_night
    finally:
        sys.path.remove(str(HOUSE))
        sys.modules.pop("house_night", None)


@pytest.fixture(scope="module")
def stub(hn) -> Iterator[object]:
    sys.path.insert(0, str(HOUSE))
    try:
        import frigate_stub

        yield frigate_stub
    finally:
        sys.path.remove(str(HOUSE))
        sys.modules.pop("frigate_stub", None)


@pytest.fixture
def night_json(hn) -> dict:
    return hn.load(str(HOUSE / "house-night.json"))


def _kolkata(y, m, d, hh=0, mm=0, ss=0) -> datetime:
    return datetime(y, m, d, hh, mm, ss, tzinfo=KOLKATA)


def _local(ts: float, tz: ZoneInfo = KOLKATA) -> datetime:
    return datetime.fromtimestamp(ts, tz)


# ── house_night ──────────────────────────────────────────────────────────────


def test_u1_the_night_resolves_against_the_run_date(hn, night_json):
    now = _kolkata(2026, 12, 21, 10)
    assert hn.night_date(now, KOLKATA, 6) == date(2026, 12, 21)
    night = hn.resolve(night_json, "Asia/Kolkata", now)
    porch_on = next(
        i
        for i in night.items
        if i.kind == "state" and i.data == {"entity_id": "light.porch", "state": "on"}
    )
    assert _local(porch_on.ts) == _kolkata(2026, 12, 21, 2, 14, 5)
    assert night.window_start == _kolkata(2026, 12, 20, 18)
    assert night.window_end == _kolkata(2026, 12, 21, 6)


def test_u2_the_night_rolls_over_at_the_switch_hour(hn):
    assert hn.night_date(_kolkata(2026, 12, 21, 5, 59, 59), KOLKATA, 6) == date(2026, 12, 20)
    assert hn.night_date(_kolkata(2026, 12, 21, 6, 0, 0), KOLKATA, 6) == date(2026, 12, 21)
    assert hn.night_date(_kolkata(2026, 12, 21, 2, 30), KOLKATA, 6) == date(2026, 12, 20)


@pytest.mark.parametrize(
    "when",
    [(6, 0, 0), (6, 0, 1), (12, 0, 0), (23, 59, 59), (2, 59, 59), (5, 59, 59)],
)
def test_u3_the_whole_night_is_in_the_past_at_every_run_time(hn, night_json, when):
    now = _kolkata(2026, 12, 21, *when)
    night = hn.resolve(night_json, "Asia/Kolkata", now)
    assert night.window_end.timestamp() <= now.timestamp()
    for item in night.items:
        assert night.window_start.timestamp() <= item.ts <= night.window_end.timestamp()
        assert item.ts <= now.timestamp()


def test_u3_a_step_outside_the_window_or_a_late_switch_hour_is_refused(hn, night_json):
    now = _kolkata(2026, 12, 21, 12)
    late = copy.deepcopy(night_json)
    late["entities"]["light.porch"]["steps"][1][0] = "0 06:30:00"
    with pytest.raises(ValueError, match="light.porch"):
        hn.resolve(late, "Asia/Kolkata", now)
    early_switch = copy.deepcopy(night_json)
    early_switch["night_switch_hour"] = 3
    with pytest.raises(ValueError, match="window.end"):
        hn.resolve(early_switch, "Asia/Kolkata", now)


def test_u4_a_local_time_that_does_not_exist_exactly_once_is_refused(hn, night_json):
    spring_forward = datetime(2027, 3, 28, 10, tzinfo=ZoneInfo("Europe/Berlin"))
    with pytest.raises(ValueError) as refused:
        hn.resolve(night_json, "Europe/Berlin", spring_forward)
    assert "Europe/Berlin" in str(refused.value)
    assert "Asia/Kolkata" in str(refused.value)
    ordinary = datetime(2026, 12, 21, 10, tzinfo=ZoneInfo("Europe/Berlin"))
    assert hn.resolve(night_json, "Europe/Berlin", ordinary).date == date(2026, 12, 21)


def test_u5_the_default_zone_is_one_value_in_the_shell(hn):
    assert hn.DEFAULT_TZ == "Asia/Kolkata"
    assert "LUMOGIS_TEST_HA_TZ:-Asia/Kolkata" in (ROOT / "scripts" / "test-env.sh").read_text()
    assert not hasattr(_ha_guard, "DEFAULT_HA_TZ")


def test_u5_the_porch_step_is_the_previous_utc_date(hn, night_json):
    night = hn.resolve(night_json, "Asia/Kolkata", _kolkata(2026, 12, 21, 10))
    porch_on = next(i for i in night.items if i.data.get("entity_id") == "light.porch")
    utc = datetime.fromtimestamp(porch_on.ts, UTC)
    assert (utc.date(), utc.hour, utc.minute, utc.second) == (date(2026, 12, 20), 20, 44, 5)
    other_zone = hn.resolve(
        night_json, "Europe/Berlin", datetime(2026, 12, 21, 10, tzinfo=ZoneInfo("Europe/Berlin"))
    )
    assert other_zone.date == date(2026, 12, 21)


def test_u13_a_utc_aware_now_gives_the_local_answer(hn, night_json):
    assert hn.night_date(datetime(2026, 12, 21, 1, 0, tzinfo=UTC), KOLKATA, 6) == date(2026, 12, 21)
    assert hn.night_date(datetime(2026, 12, 20, 23, 0, tzinfo=UTC), KOLKATA, 6) == date(
        2026, 12, 20
    )
    with pytest.raises(ValueError, match="aware"):
        hn.night_date(datetime(2026, 12, 21, 10), KOLKATA, 6)
    instant = datetime(2026, 12, 21, 4, 30, tzinfo=UTC)
    assert hn.resolve(night_json, "Asia/Kolkata", instant) == hn.resolve(
        night_json, "Asia/Kolkata", instant.astimezone(KOLKATA)
    )


def _edit(path, value):
    def apply(doc):
        node = doc
        for key in path[:-1]:
            node = node[key]
        if value is _DELETE:
            del node[path[-1]]
        else:
            node[path[-1]] = value

    return apply


_DELETE = object()
_BAD_EDITS = [
    ("$.extra", _edit(["extra"], 1)),
    ("$.window", _edit(["window"], _DELETE)),
    ("light.porch.steps[0]", _edit(["entities", "light.porch", "steps", 0, 0], "-2 22:00:00")),
    ("light.porch.steps[0]", _edit(["entities", "light.porch", "steps", 0, 0], "0 25:00:00")),
    ("$.window", _edit(["window", "start"], "0 07:00:00")),
    (
        "$.entities.light.office",
        lambda d: d["entities"].update({"light.office": d["entities"]["light.porch"]}),
    ),
    ("light.porch.steps[1]", _edit(["entities", "light.porch", "steps", 1, 0], "0 02:00:00")),
    ("light.porch.steps[1]", _edit(["entities", "light.porch", "steps", 1, 1], "on")),
    ("light.porch.steps[1]", _edit(["entities", "light.porch", "live"], "on")),
    ("$.logbook[0].message", _edit(["logbook", 0, "message"], _DELETE)),
    ("$.frigate_events[0].end", _edit(["frigate_events", 0, "end"], "-1 22:37:00")),
    ("$.frigate_events[0].score", _edit(["frigate_events", 0, "score"], 1.2)),
    ("$.frigate_events[1].id_suffix", _edit(["frigate_events", 1, "id_suffix"], "car01a")),
]


@pytest.mark.parametrize(
    ("path", "edit"), _BAD_EDITS, ids=[f"{i}-{p}" for i, (p, _) in enumerate(_BAD_EDITS)]
)
def test_u14_validate_names_the_path_of_a_bad_edit(hn, night_json, path, edit):
    hn.validate(night_json)
    broken = copy.deepcopy(night_json)
    edit(broken)
    with pytest.raises(ValueError) as refused:
        hn.validate(broken)
    assert path.removeprefix("$.") in str(refused.value)


def test_u6_every_entity_ends_on_its_live_state_and_records_each_step(hn, night_json):
    for eid, ent in night_json["entities"].items():
        states = [state for _, state in ent["steps"]]
        assert states[-1] == ent["live"], eid
        assert states[0] != ent["live"], eid
        assert all(a != b for a, b in zip(states, states[1:], strict=False)), eid


# ── Frigate stub ─────────────────────────────────────────────────────────────


@pytest.fixture
def events(hn, stub, night_json):
    night = hn.resolve(night_json, "Asia/Kolkata", _kolkata(2026, 12, 21, 10))
    return night, stub.build_events(night)


def test_u7_events_have_frigates_shape_and_agree_with_the_porch_light(hn, stub, night_json, events):
    night, evs = events
    keys = {
        "id", "label", "sub_label", "camera", "start_time", "end_time", "false_positive",
        "zones", "thumbnail", "has_clip", "has_snapshot", "retain_indefinitely", "plus_id",
        "model_hash", "detector_type", "model_type", "data",
    }  # fmt: skip
    suffixes = {e["id_suffix"] for e in night_json["frigate_events"]}
    assert len(evs) == 3
    for ev in evs:
        assert set(ev) == keys
        assert ev["has_clip"] is False
        assert ev["thumbnail"] is None
        assert ev["id"].rsplit("-", 1)[1] in suffixes
    person = next(e for e in evs if e["label"] == "person")
    assert _local(person["start_time"]) == _kolkata(2026, 12, 21, 2, 14, 0)
    porch_on = next(i for i in night.items if i.data.get("entity_id") == "light.porch")
    assert 0 <= porch_on.ts - person["start_time"] <= 60


def test_u8_filters_follow_frigates_semantics(stub, events):
    _, evs = events
    person = next(e for e in evs if e["label"] == "person")
    lo, hi = person["start_time"] - 15 * 60, person["start_time"] + 15 * 60

    def run(**params):
        return stub.filter_events(evs, {k: [str(v)] for k, v in params.items()})

    assert [e["label"] for e in run(after=lo, before=hi)] == ["person"]
    assert len(run(labels="person")) == 1
    assert len(run(cameras="front_door")) == 2
    assert len(run(zones="porch")) == 1
    assert [e["label"] for e in run(min_score=0.6)] == ["person", "car"]
    assert [e["label"] for e in run(limit=1)] == ["person"]
    assert [e["label"] for e in run()] == ["person", "cat", "car"]
    assert run(has_snapshot=0) == []
    assert len(run(cameras="all")) == 3
    assert len(run(limit=-1)) == 3
    with pytest.raises(stub.BadParameter):
        run(limit="inf")


def test_u9_u10_the_stub_answers_over_http_and_refuses_what_frigate_refuses(hn, stub, night_json):
    night = hn.resolve(night_json, "Asia/Kolkata", datetime.now(KOLKATA))
    evs = stub.build_events(night)
    server = ThreadingHTTPServer(("127.0.0.1", 0), stub.make_handler(night, evs))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def get(path):
        try:
            with urllib.request.urlopen(base + path, timeout=5) as resp:
                return resp.status, resp.headers.get_content_type(), resp.read()
        except urllib.error.HTTPError as err:
            return err.code, err.headers.get_content_type(), err.read()

    try:
        assert get("/api/version")[0] == 200
        status, _, body = get("/api/events?labels=person")
        events = json.loads(body)
        assert status == 200
        assert len(events) == 1
        assert get(f"/api/events/{events[0]['id']}")[0] == 200
        status, ctype, body = get("/api/events/nope")
        assert (status, ctype) == (404, "application/json")
        assert json.loads(body) == {"success": False, "message": "Event not found"}
        status, ctype, body = get(f"/api/events/{events[0]['id']}/snapshot.jpg")
        assert (status, ctype) == (200, "image/jpeg")
        assert body[:2] == b"\xff\xd8"
        assert body[-2:] == b"\xff\xd9"
        assert get("/api/events/nope/snapshot.jpg")[0] == 404
        assert get("/api/events?after=abc")[0] == 400
        assert get("/nope")[0] == 404
        info = json.loads(get("/api/stub/night")[2])
        assert info["night_date"] == night.date.isoformat()
        assert info["time_zone"] == "Asia/Kolkata"
        assert info["window_end"] == night.window_end.isoformat()
    finally:
        server.shutdown()
        server.server_close()


def test_the_stub_serves_each_event_its_own_drawn_picture(stub, events):
    night, evs = events
    server = ThreadingHTTPServer(("127.0.0.1", 0), stub.make_handler(night, evs))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}/api/events"
    try:
        for ev in evs:
            suffix = ev["id"].rsplit("-", 1)[1]
            drawn = HOUSE / "pictures" / f"{suffix}.jpg"
            expected = drawn.read_bytes() if drawn.exists() else stub._PLACEHOLDER_JPEG
            with urllib.request.urlopen(f"{base}/{ev['id']}/snapshot.jpg", timeout=5) as resp:
                assert resp.read() == expected, suffix
    finally:
        server.shutdown()
        server.server_close()
    drawn = sorted(p.name for p in (HOUSE / "pictures").iterdir())
    assert drawn == ["car01a.jpg", "per03c.jpg"]
    assert all((HOUSE / "pictures" / name).stat().st_size < 40_000 for name in drawn)


def test_u10_the_stub_refuses_to_start_without_a_known_zone(stub, monkeypatch):
    monkeypatch.delenv("LUMOGIS_TEST_HA_TZ", raising=False)
    assert stub.main(["--night", str(HOUSE / "house-night.json"), "--port", "0"]) == 2
    monkeypatch.setenv("LUMOGIS_TEST_HA_TZ", "Not/AZone")
    assert stub.main(["--night", str(HOUSE / "house-night.json"), "--port", "0"]) == 2
    monkeypatch.setenv("LUMOGIS_TEST_HA_TZ", "Asia/Kolkata")
    assert stub.main(["--night", str(HOUSE / "missing.json"), "--port", "0"]) == 2


# ── configuration text ───────────────────────────────────────────────────────


class _TagLoader(yaml.SafeLoader):
    """Home Assistant's `!include` / `!env_var` read as their scalar."""


_TagLoader.add_multi_constructor("!", lambda loader, _suffix, node: loader.construct_scalar(node))


def _load_yaml(path: Path) -> dict:
    return yaml.load(path.read_text(), Loader=_TagLoader)  # noqa: S506 - a SafeLoader subclass


def test_u11_the_configuration_declares_the_contract(hn, night_json):
    config = _load_yaml(TEST_ENV / "ha" / "configuration.yaml")
    scripts = _load_yaml(TEST_ENV / "ha" / "scripts.yaml")
    assert "default_config" not in config
    declared = {
        entry["default_entity_id"]
        for block in config["template"]
        for entries in block.values()
        for entry in entries
    }
    assert declared == {
        "binary_sensor.hall_sensor",  # LUM-1120: a door sensor the Repairs tests re-class
        "light.porch",
        "light.hallway",
        "light.kitchen",
        "light.floor_lamp",  # LUM-1214: two dimmable lights in one room
        "light.ceiling_spots",
        "lock.front_door",
        "switch.garage_door_opener",
        # LUM-1115: the windows and the occupancy sensor for the questions by room
        "binary_sensor.left_sash",
        "binary_sensor.right_sash",
        "binary_sensor.kitchen_pane",
        "binary_sensor.bedcam_person_occupancy",
    }
    assert set(night_json["entities"]) <= declared
    alarm = config["alarm_control_panel"][0]
    assert (alarm["platform"], alarm["code"]) == ("manual", "0000")
    targets = {step["target"]["entity_id"] for step in scripts["leave_home"]["sequence"]}
    assert targets == {"lock.front_door", "alarm_control_panel.house_alarm"}
    seed = config["lumogis_test_night"]
    assert seed["night_file"] == "/house/house-night.json"
    assert set(seed["off_limits_entities"]) == {
        "lock.front_door",
        "alarm_control_panel.house_alarm",
        "switch.garage_door_opener",
        "script.leave_home",
        "input_boolean.front_door_locked",
        "input_boolean.garage_door_opener",
    }
    assert targets <= set(seed["off_limits_entities"])
    assert {"lock", "alarm_control_panel", "script"} <= set(seed["off_limits_domains"])


def test_u12_the_compose_file_publishes_nothing_and_stays_offline():
    compose = _load_yaml(TEST_ENV / "compose.ha.yml")
    services = compose["services"]
    assert set(services) == {"homeassistant", "frigate-stub", "lumogis-stub", "wyoming-stub"}
    for name, svc in services.items():
        assert "ports" not in svc, name
        assert svc["networks"] == ["testnet"], name
        assert svc["labels"] == {"org.lumogis.test-env": "fixture"}, name
    ha = services["homeassistant"]
    assert "@sha256:" in ha["image"]
    assert "/config" in ha["tmpfs"]
    assert "--skip-pip" in " ".join(ha["entrypoint"])
    assert {"./ha:/fixture:ro", "./house:/house:ro"} <= set(ha["volumes"])
    # LUM-907: Lumogis's own component is mounted read-only, and the Core stand-in is offline too
    assert any(v.endswith("/lumogis-component:ro") for v in ha["volumes"])
    for stub in ("frigate-stub", "lumogis-stub", "wyoming-stub"):
        assert services[stub]["init"] is True
        assert services[stub]["volumes"] == ["./house:/house:ro"]
        assert services[stub]["read_only"] is True
