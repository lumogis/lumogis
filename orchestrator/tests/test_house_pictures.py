# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Camera pictures in chat: which events are offered, and what a later read of one may give."""

import base64
import json
import re
import threading
import time
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from zoneinfo import ZoneInfo

import httpx
import loop as loop_mod
import permissions
import pytest
from models.api_v1 import StepPicture
from models.llm import LLMResponse
from models.llm import LLMToolCall
from services.conversations import _clean_display
from services.conversations import _parse_steps
from services.house import compaction
from services.house import connection
from services.house import pictures
from services.house.errors import HouseNotConnected
from services.house.errors import HouseReadError
from services.house.frigate_client import FrigateClient
from services.house.windows import Window
from services.routing import ToolRouteGuard
from services.speaker import SURFACE
from services.tool_result_scanner import REDACTION_PLACEHOLDER
from services.turn_taint import TurnProvenance

import config
from services import tools as tools_mod
from tests import _house_fakes as fakes

NOW = datetime(2026, 12, 23, 3, 30, tzinfo=timezone.utc)
WINDOW = Window(NOW - timedelta(hours=12), NOW, "last night", "UTC")
EID = "1766455200.000000-per03c"


def item(n, rank=0, source="camera", frigate_id=None, text=None):
    return compaction.TimelineItem(
        NOW - timedelta(hours=12) + timedelta(minutes=n),
        source,
        f"k{n}",
        text or f"line {n}",
        rank,
        frigate_id=frigate_id or (f"id{n}" if source == "camera" else None),
    )


def refs(*items, **kw):
    result = compaction.compact(list(items), window=WINDOW, cameras="connected", **kw)
    return pictures.references(result)


def ids(found):
    return [r["event_id"] for r in found]


# --- which events ----------------------------------------------------------------------------


def test_a_reference_is_the_event_the_line_the_model_read_and_what_orders_it():
    assert refs(item(1, text="02:14 Front door camera: person (porch)")) == [
        {
            "event_id": "id1",
            "caption": "02:14 Front door camera: person (porch)",
            "person": True,
            "at": datetime(2026, 12, 22, 15, 31, tzinfo=timezone.utc).timestamp(),
        }
    ]


def test_a_reference_says_when_it_is_not_a_person_and_at_ignores_the_house_time_zone():
    car = item(1, rank=1)
    car.at_local = car.at_local.astimezone(timezone(timedelta(hours=10)))
    [ref] = refs(car)
    assert ref["person"] is False
    assert ref["at"] == datetime(2026, 12, 22, 15, 31, tzinfo=timezone.utc).timestamp()


def test_people_only_when_there_is_a_person():
    assert ids(refs(item(1, rank=1), item(2, rank=0), item(3, rank=1))) == ["id2"]


def test_other_detections_when_there_is_no_person():
    assert ids(refs(item(1, rank=1), item(2, rank=1), item(3, rank=2, source="logbook"))) == [
        "id1",
        "id2",
    ]


def test_the_four_newest_shown_oldest_first():
    assert ids(refs(*[item(n) for n in (6, 1, 5, 2, 4, 3)])) == ["id3", "id4", "id5", "id6"]


def test_newest_is_by_instant_in_the_hour_that_comes_twice():
    """Summer time ends: 02:10 the second time round is later than 02:50 the first."""
    berlin = ZoneInfo("Europe/Berlin")
    found = [item(n) for n in range(1, 6)]
    for it, minute in zip(found, (20, 30, 40, 50)):
        it.at_local = datetime(2026, 10, 25, 2, minute, tzinfo=berlin)
    found[4].at_local = datetime(2026, 10, 25, 2, 10, fold=1, tzinfo=berlin)
    assert ids(refs(*found)) == ["id2", "id3", "id4", "id5"]


def test_a_camera_line_the_cap_dropped_gives_no_reference():
    items = [item(n, rank=1, text=f"line {n} " + "x" * 100) for n in range(1, 9)]
    result = compaction.compact(items, window=WINDOW, cameras="connected", cap_tokens=200)
    kept = {i.frigate_id for i in result.items}
    assert 0 < len(kept) < 4
    assert set(ids(pictures.references(result))) == kept


BAD_IDS = ["../config", "a/b", "a%2fb", "", ".hidden", "a b", "x" * 65, "abc\n"]


@pytest.mark.parametrize("bad", BAD_IDS)
def test_an_odd_id_is_not_offered_and_never_reaches_frigate(monkeypatch, bad):
    result = compaction.compact([item(1, frigate_id="ok")], window=WINDOW, cameras="connected")
    result.items[0].frigate_id = bad
    assert pictures.references(result) == []
    fake = fakes.FakeFrigate()
    fakes.connect(monkeypatch, frigate=fake)
    for read in (pictures.picture, pictures.link):
        with pytest.raises(pictures.PictureGone):
            read(bad)
    assert fake.requests == []


def test_a_burst_s_reference_fits_the_saved_step():
    """The longest line there is: both days, a burst's span and a camera name past the limit."""
    window = Window(NOW - timedelta(hours=48), NOW, "the last two days", "UTC")
    events = [
        fakes.event("c" * 200, "person", NOW - timedelta(minutes=30 - n), id=f"burst{n}")
        for n in range(3)
    ]
    items = compaction.build_items(logbook=[], history=[], events=events, index={}, window=window)
    [ref] = pictures.references(compaction.compact(items, window=window, cameras="connected"))
    assert re.match(r"\w{3} \d\d:\d\d–\w{3} \d\d:\d\d C", ref["caption"])
    assert ref["caption"].endswith("…")
    StepPicture(**ref)  # refuses a caption the saved step cannot hold


def test_references_survive_the_saved_step_round_trip():
    found = refs(*[item(n, text="y" * 180) for n in range(1, 7)])
    step = {"kind": "tool", "label": "Read what happened at home", "pictures": found}
    old = {"kind": "tool", "label": "Looked at the house"}
    _, saved = _clean_display(None, [step, old])
    assert [set(r) for r in json.loads(saved)[0]["pictures"]] == [
        {"event_id", "caption", "person", "at"}
    ] * 4
    back = _parse_steps(saved)
    assert [p.model_dump() for p in back[0].pictures] == found
    assert back[1].pictures is None


# --- the hand-over beside the tool's result ----------------------------------------------------


def _result(*items):
    return compaction.compact(list(items), window=WINDOW, cameras="connected")


def test_offer_fills_only_the_list_of_the_call_in_progress():
    assert pictures.offer(_result(item(1))) is False
    with pictures.collecting() as first:
        assert pictures.offer(_result(item(1))) is True
    with pictures.collecting() as second:
        assert pictures.offer(_result(item(2, source="logbook"))) is False
    assert ids(first) == ["id1"] and second == []
    assert pictures.offer(_result(item(1))) is False


def test_the_list_is_reset_when_the_tool_raises():
    with pytest.raises(RuntimeError):
        with pictures.collecting():
            raise RuntimeError("tool")
    assert pictures.offer(_result(item(1))) is False


def test_offer_never_raises():
    with pictures.collecting() as box:
        assert pictures.offer(None) is False
    assert box == []


@pytest.mark.parametrize(
    "tool_result",
    [
        json.dumps({"withheld": "kept on this computer"}),
        "[content removed: it looked like instructions]",
        json.dumps({"error": "house_read_failed"}),
        json.dumps(["lines"]),
        "",
    ],
)
def test_a_result_the_model_did_not_get_gives_no_references(tool_result):
    assert pictures.accepted([{"event_id": "a", "caption": "c"}], tool_result) == []


DEEPLY_NESTED = "[" * 200_000


@pytest.mark.parametrize("tool_result", [DEEPLY_NESTED, None, {"lines": []}])
def test_a_result_that_cannot_be_parsed_gives_no_references(tool_result):
    assert pictures.accepted([{"event_id": "a", "caption": "c"}], tool_result) == []


def test_with_no_references_the_result_is_never_parsed(monkeypatch):
    monkeypatch.setattr(pictures.json, "loads", lambda *a, **kw: pytest.fail("parsed"))
    assert pictures.accepted([], DEEPLY_NESTED) == []


def test_a_result_with_lines_keeps_at_most_four():
    box = [{"event_id": str(n), "caption": "c"} for n in range(6)]
    assert pictures.accepted(box, json.dumps({"lines": []})) == box[:4]


# --- reading one event later ----------------------------------------------------------------


def house(monkeypatch, cam="front_door", excluded=(), base_url=None, **extra):
    ev = fakes.event(cam, "person", NOW, **extra)
    ev["id"] = EID
    fake = fakes.FakeFrigate(events=[ev])
    fakes.connect(monkeypatch, frigate=fake, excluded=excluded)
    if base_url:
        monkeypatch.setattr(
            connection, "load_frigate", lambda: connection.FrigateConnection(base_url)
        )
    return fake


def images_asked(fake):
    return [p for p in fake.paths() if p.endswith(".jpg")]


def test_picture_gives_the_snapshot(monkeypatch):
    house(monkeypatch)
    assert pictures.picture(EID) == (fakes.JPEG + f"snapshot-{EID}".encode(), "image/jpeg")


def test_picture_gives_a_webp_thumbnail_when_there_is_no_snapshot(monkeypatch):
    fake = house(monkeypatch, has_snapshot=False)
    fake.thumbnails[EID] = fakes.WEBP
    assert pictures.picture(EID) == (fakes.WEBP, "image/webp")


@pytest.mark.parametrize("read", [pictures.picture, pictures.link])
def test_an_excluded_camera_gives_neither_picture_nor_link(monkeypatch, read):
    fake = house(monkeypatch, cam="bedroom", excluded=("Bedroom",))
    with pytest.raises(pictures.PictureGone):
        read(EID)
    assert images_asked(fake) == []


@pytest.mark.parametrize("camera", [None, 7])
def test_an_event_without_a_camera_name_is_gone(monkeypatch, camera):
    fake = house(monkeypatch, cam=camera)
    with pytest.raises(pictures.PictureGone):
        pictures.picture(EID)
    assert images_asked(fake) == []


@pytest.mark.parametrize("read", [pictures.picture, pictures.link])
def test_what_is_off_or_unreadable_gives_nothing(monkeypatch, read):
    fake = house(monkeypatch)
    monkeypatch.setattr(connection, "house_available", lambda: False)
    with pytest.raises(HouseNotConnected):
        read(EID)
    monkeypatch.setattr(connection, "house_available", lambda: True)
    monkeypatch.setattr(connection, "load_frigate", lambda: None)
    with pytest.raises(HouseNotConnected):
        read(EID)

    def unreadable():
        raise HouseReadError("credential_unavailable")

    monkeypatch.setattr(connection, "load_excluded_cameras", unreadable)
    with pytest.raises(HouseReadError):
        read(EID)
    assert fake.requests == []


@pytest.mark.parametrize(
    "base",
    [
        "https://10.0.0.6:8971",
        "https://frigate.lan/cameras",
        "https://[fd12:3456::10]:8971",
        "http://192.168.1.4:5000",
    ],
)
def test_the_link_opens_the_event_in_frigate(monkeypatch, base):
    fake = house(monkeypatch, base_url=base)

    def under_a_path(req):
        return fake(httpx.Request(req.method, str(req.url).replace("/cameras/api/", "/api/")))

    monkeypatch.setattr(FrigateClient, "default_transport", httpx.MockTransport(under_a_path))
    assert pictures.link(EID) == f"{base}/explore?event_id={EID}"


@pytest.mark.parametrize(
    "base",
    [
        "http://frigate:5000",
        "http://localhost:5000",
        "http://LOCALHOST.:5000",
        "http://127.0.0.1:5000",
        "http://[::1]:5000",
        "http://[::ffff:127.0.0.1]:5000",
        "http://host.docker.internal:5000",
    ],
)
def test_no_link_to_an_address_only_the_server_can_open(monkeypatch, base):
    house(monkeypatch, base_url=base)
    assert pictures.link(EID) is None


@pytest.mark.parametrize("read", [pictures.picture, pictures.link])
def test_an_event_frigate_no_longer_has_is_gone(monkeypatch, read):
    fakes.connect(monkeypatch, frigate=fakes.FakeFrigate())
    with pytest.raises(pictures.PictureGone):
        read(EID)


def test_an_event_without_either_image_is_gone(monkeypatch):
    fake = house(monkeypatch, has_snapshot=False)

    def no_images(req):
        if req.url.path.endswith(".jpg"):
            return fakes.FakeFrigate()(req)  # Frigate's own 404
        return fake(req)

    fakes.connect(monkeypatch, frigate=no_images)
    with pytest.raises(pictures.PictureGone):
        pictures.picture(EID)


@pytest.mark.parametrize(
    "body",
    [b"<html>sign in</html>", b"\x89PNG\r\n", b"GIF89a", b"RIFF\x00\x00\x00\x00WAVE", b""],
)
def test_only_a_jpeg_or_webp_is_passed_on(monkeypatch, body):
    fake = house(monkeypatch)
    fake.snapshots[EID] = body
    with pytest.raises(HouseReadError) as exc:
        pictures.picture(EID)
    assert exc.value.code == "bad_response"


def test_four_pictures_at_once_sign_in_once(monkeypatch):
    """Frigate limits sign-ins: a second one answers 429, which would block the house for all."""
    fake = house(monkeypatch)
    logins = []

    def one_sign_in_only(req):
        if req.url.path == "/api/login":
            logins.append(1)
            if len(logins) > 1:
                return httpx.Response(429)
            time.sleep(0.3)  # long enough for the other three to want a token too
        return fake(req)

    fakes.connect(monkeypatch, frigate=one_sign_in_only)
    conn = connection.FrigateConnection(fakes.FR_URL, "lumogis", "pw")
    monkeypatch.setattr(connection, "load_frigate", lambda: conn)
    start = threading.Barrier(4, timeout=10)
    got = []

    def read():
        start.wait()
        try:
            got.append(pictures.picture(EID)[1])
        except HouseReadError as exc:
            got.append(exc.code)

    threads = [threading.Thread(target=read) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert got == ["image/jpeg"] * 4
    assert len(logins) == 1


# --- a whole turn through the loop ------------------------------------------------------------

TIMELINE = LLMToolCall(id="t1", name="house_timeline", arguments={})


def call(i, name="house_timeline", **args):
    return LLMToolCall(id=f"t{i}", name=name, arguments=args)


class Provider:
    """One round of tool calls, then an answer; keeps every request as it was sent."""

    def __init__(self, calls):
        self.calls, self.requests = calls, []

    def chat(self, messages, tools=None, system=None, max_tokens=4096):
        self.requests.append({"messages": [dict(m) for m in messages], "tools": tools})
        if len(self.requests) == 1:
            return LLMResponse(text="", tool_calls=self.calls, stop_reason="tool_calls")
        return LLMResponse(text="Someone came to the door.", stop_reason="stop")

    def results(self):
        return [m["content"] for m in self.requests[1]["messages"] if m["role"] == "tool"]


@pytest.fixture
def chat(monkeypatch):
    """Lumogis Web's loop with a fake model, over the fake house."""
    import services.privacy_mode as privacy_mode

    monkeypatch.setattr(config, "get_tool_chain_cap", lambda: 10)
    monkeypatch.setattr(privacy_mode, "resolve_model_for_request", lambda m, u: (m, None))
    monkeypatch.setattr(permissions, "log_action", lambda *a, **kw: None)
    monkeypatch.setattr(permissions, "get_connector_mode", lambda **kw: "DO")

    def run(*calls, events=None, excluded=(), states=None, **kw):
        recent = datetime.now(timezone.utc) - timedelta(hours=1)
        if events is None:
            events = [
                fakes.event("front_door", "person", recent, zones=["porch"], id=EID),
                fakes.event("driveway", "car", recent - timedelta(minutes=30), id="car01a"),
            ]
        frigate = fakes.FakeFrigate(events=events)
        ha = fakes.FakeHA(tz="UTC", states=states)
        fakes.connect(monkeypatch, ha=ha, frigate=frigate, excluded=excluded)
        provider = Provider(list(calls) or [TIMELINE])
        monkeypatch.setattr(config, "get_llm_provider", lambda model, user_id=None: provider)
        steps = []
        loop_mod.ask(
            "who came to the door?",
            user_id="u1",
            provenance=TurnProvenance(member_texts=["who came to the door?"]),
            on_step=steps.append,
            **kw,
        )
        return type("Turn", (), {"steps": steps, "provider": provider, "frigate": frigate})

    return run


def test_the_step_of_a_timeline_names_the_person_at_the_door(chat):
    turn = chat()
    [step] = turn.steps
    assert [p["event_id"] for p in step["pictures"]] == [EID]
    assert step["pictures"][0]["caption"].endswith("Front door camera: person (porch)")
    assert set(step["pictures"][0]) == {"event_id", "caption", "person", "at"}
    assert step["pictures"][0]["person"] is True
    [front_door, _car] = turn.frigate.events
    assert step["pictures"][0]["at"] == pytest.approx(front_door["start_time"])


def test_other_tools_steps_have_no_pictures(chat):
    turn = chat(call(1, "house_state", things=["front door"]))
    assert turn.steps[0]["ran"] and "pictures" not in turn.steps[0]


def test_each_call_of_a_round_has_its_own_references(chat):
    turn = chat(call(1, about="person"), call(2, about="car"))
    assert [[p["event_id"] for p in s["pictures"]] for s in turn.steps] == [[EID], ["car01a"]]


def test_a_withheld_result_gives_the_step_no_pictures(chat):
    turn = chat(route_guard=ToolRouteGuard(withhold=True))
    assert "withheld" in turn.provider.results()[0]
    assert "pictures" not in turn.steps[0] and "picture" not in turn.provider.results()[0]


def test_a_result_the_injection_guard_blanked_gives_the_step_no_pictures(chat, monkeypatch):
    monkeypatch.setattr(tools_mod, "guard_tool_result", lambda raw, **kw: REDACTION_PLACEHOLDER)
    turn = chat()
    assert turn.provider.results() == [REDACTION_PLACEHOLDER]
    assert "pictures" not in turn.steps[0]


def test_another_surface_gets_neither_references_nor_the_note(chat):
    turn = chat(surface=SURFACE, tool_names=frozenset({"house_timeline"}))
    assert "person" in turn.provider.results()[0]
    assert "pictures" not in turn.steps[0]
    assert "picture" not in turn.provider.results()[0]


def test_a_speaker_gets_neither_references_nor_the_note(chat, monkeypatch):
    monkeypatch.setattr(tools_mod, "is_speaker", lambda user_id: True)
    import services.house.service as service

    monkeypatch.setattr(service, "member_first_names", lambda: frozenset())
    monkeypatch.setattr(tools_mod, "_speaker_note_read", lambda personal: None)
    with pictures.collecting() as box:
        out = tools_mod.run_tool("house_timeline", {}, user_id="ha-speakers", surface=SURFACE)
    assert box == [] and "picture" not in out


def test_the_tool_s_definition_promises_no_picture():
    [spec] = [s for s in tools_mod.TOOL_SPECS if s.name == "house_timeline"]
    assert "picture" not in json.dumps(spec.definition).lower()


def test_the_model_is_told_about_the_pictures_only_when_there_are_some(chat):
    note = "Lumogis Web shows the camera picture, or a link to it, under this answer"
    assert note in json.loads(chat().provider.results()[0])["note"]
    assert note not in chat(events=[]).provider.results()[0]


def test_the_note_keeps_a_full_result_near_the_cap(chat):
    recent = datetime.now(timezone.utc) - timedelta(hours=20)
    events = [
        fakes.event(f"camera_number_{n}", "person", recent + timedelta(minutes=n))
        for n in range(90)
    ]
    result = chat(events=events).provider.results()[0]
    assert json.loads(result)["left_out"] > 0 and "Lumogis Web" in result
    assert compaction.house_tokens(result) <= 1050


def test_asking_about_the_front_door_still_shows_who_was_there(chat):
    states = [fakes.state("lock.front_door", "locked", "Front door")]
    turn = chat(call(1, about="front door"), states=states)
    assert [p["event_id"] for p in turn.steps[0]["pictures"]] == [EID]


# --- the privacy proofs ---------------------------------------------------------------------


def test_an_online_model_the_member_picked_gets_text_only(chat):
    turn = chat(model="claude", route_guard=ToolRouteGuard(withhold=False))
    assert turn.steps[0]["pictures"]  # the page shows a link from these
    sent = json.dumps(turn.provider.requests, default=str)
    assert "person" in sent
    picture_b64 = base64.b64encode(fakes.JPEG + f"snapshot-{EID}".encode()).decode()
    for never in (EID, "car01a", "snapshot", "thumbnail", '"image', picture_b64[:16]):
        assert never not in sent, never
    assert [p for p in turn.frigate.paths() if p.endswith(".jpg")] == []


def test_an_excluded_camera_gives_no_reference_picture_or_link(chat):
    turn = chat(excluded=("front_door",))
    assert [p["event_id"] for p in turn.steps[0]["pictures"]] == ["car01a"]
    for read in (pictures.picture, pictures.link):
        with pytest.raises(pictures.PictureGone):
            read(EID)
    assert [p for p in turn.frigate.paths() if p.endswith(".jpg")] == []
