# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Shared lists through Home Assistant (LUM-1198): the check, the reads and the writes.

The fakes answer as Home Assistant 2026.12.3 does: states from ``GET /api/states``, items from
``todo/item/list`` over a real WebSocket (a refused command is ``success: false``, a refused
sign-in ``auth_invalid``), and ``todo.add_item`` / ``todo.update_item`` as plain service calls.
"""

from __future__ import annotations

import json
import logging
import threading
import time

import httpx
import pytest
from services.house import connection
from services.house import ha_write
from services.house import lists
from services.house import off_limits
from services.house.connection import HomeAssistantConnection
from services.house.errors import HouseBusy
from services.house.errors import HouseReadError
from services.house.ha_write import HAWriter
from services.house.off_limits import CallSpec
from services.house.off_limits import CheckedCall
from services.house.off_limits import Refusal
from tests._house_fakes import state
from websockets.sync.server import serve

from services import house
from tests import _house_fakes as fakes

SHOP = "todo.shopping_list"
JOBS = "todo.garage_jobs"
CHORES = "todo.chores"


def row(uid, summary, done=False):
    return {"uid": uid, "summary": summary, "status": "completed" if done else "needs_action"}


class FakeLists(fakes.FakeHA):
    """A Home Assistant with to-do lists: REST for states and writes, a WebSocket for items."""

    def __init__(self):
        super().__init__(
            states=[
                state(SHOP, "2", "Shopping list", supported_features=15),
                state(JOBS, "1", "Garage jobs", supported_features=15),
                state(CHORES, "0", "Chores", supported_features=15),
                state("light.kitchen", "on", "Kitchen"),
            ]
        )
        self.items = {
            SHOP: [row("1", "bread"), row("2", "butter", done=True), row("3", "jam")],
            JOBS: [row("9", "sweep")],
            CHORES: [],
        }
        self.refused: set[str] = set()
        self.auth_ok = True
        self.connections = 0
        self.asked: list[str] = []
        self.delay = 0.0
        #: called with the service body before a POST is applied; may raise or give a status
        self.on_post = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.startswith("/api/services/todo/"):
            self.requests.append(request)
            body = json.loads(request.content)
            status = self.on_post(body) if self.on_post else None
            if status is not None:
                return httpx.Response(status, text="")
            self.calls.append(("todo", request.url.path.rsplit("/", 1)[1], body))
            (entity_id,) = body["entity_id"]
            if request.url.path.endswith("add_item"):
                new = row(str(100 + len(self.calls)), body["item"])
                self.items[entity_id].append(new)
            else:
                for item in self.items[entity_id]:
                    if item["uid"] == body["item"]:
                        item["status"] = body["status"]
            return httpx.Response(200, json=[])
        return super().__call__(request)

    def socket(self, ws):
        self.connections += 1
        ws.send(json.dumps({"type": "auth_required", "ha_version": "2026.12.3"}))
        auth = json.loads(ws.recv())
        if not self.auth_ok or auth.get("access_token") != fakes.TOKEN:
            ws.send(json.dumps({"type": "auth_invalid", "message": "Invalid password"}))
            return
        ws.send(json.dumps({"type": "auth_ok"}))
        for raw in ws:
            msg = json.loads(raw)
            assert msg["type"] == "todo/item/list"
            entity_id = msg["entity_id"]
            self.asked.append(entity_id)
            time.sleep(self.delay)
            reply = {"id": msg["id"], "type": "result", "success": entity_id not in self.refused}
            if reply["success"]:
                # An unavailable entity has no items to give, and says so with an empty list.
                gone = any(
                    s["entity_id"] == entity_id and s["state"] == "unavailable" for s in self.states
                )
                reply["result"] = {"items": [] if gone else self.items[entity_id]}
            else:
                reply["error"] = {"code": "not_found", "message": "Entity not found"}
            ws.send(json.dumps(reply))


@pytest.fixture
def admin_list(monkeypatch):
    ids: set[str] = set()
    monkeypatch.setattr(ha_write, "admin_off_limits_ids", lambda: frozenset(ids))
    return ids


@pytest.fixture
def ha(monkeypatch, admin_list):
    fake = FakeLists()
    fakes.connect(monkeypatch, ha=fake)
    server = serve(fake.socket, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.socket.getsockname()[1]}"
    monkeypatch.setattr(
        connection, "load_home_assistant", lambda: HomeAssistantConnection(url, fakes.TOKEN)
    )
    monkeypatch.setattr(HAWriter, "default_transport", httpx.MockTransport(fake))
    connection.clear_cache()
    yield fake
    server.shutdown()
    connection.clear_cache()


def posted(ha):
    return [(service, body.get("item")) for _domain, service, body in ha.calls]


# -- the check ------------------------------------------------------------------------------

KNOWN = frozenset((SHOP, JOBS))


def call(service="add_item", ids=(SHOP,), data=None, domain="todo"):
    return CallSpec(domain, service, tuple(ids), {"item": "milk"} if data is None else data)


@pytest.mark.parametrize(
    "good",
    [
        call(),
        call("update_item", data={"item": "1", "status": "completed"}),
        call("update_item", data={"item": "1", "status": "needs_action"}),
        call(ids=(JOBS,)),  # "Garage jobs" is only a list: the device word rules do not apply
    ],
)
def test_check_list_call_accepts(good):
    checked = off_limits.check_list_call(good, KNOWN, frozenset())
    assert isinstance(checked, CheckedCall)
    assert checked.spec == good


@pytest.mark.parametrize(
    "bad",
    [
        call(domain="light", ids=("light.kitchen",)),
        call("remove_item"),
        call(ids=(SHOP, JOBS)),
        call(ids=()),
        call(ids=("todo.not_there",)),
        call(ids=("light.kitchen",)),
        call(data={"item": "milk", "due_date": "2026-12-25"}),
        call(data={"item": "milk", "entity_id": "lock.front_door"}),
        call(data={}),
        call(data={"item": 5}),
        call(data={"item": ""}),
        call(data={"item": "x" * 256}),
        call(data={"item": "a\nb"}),
        call("update_item", data={"item": "1", "status": "cancelled"}),
        call("update_item", data={"item": "1"}),
    ],
)
def test_check_list_call_refuses(bad):
    known = KNOWN | {"light.kitchen"}
    assert isinstance(off_limits.check_list_call(bad, known, frozenset()), Refusal)


def test_check_list_call_refuses_a_list_the_admin_put_off_limits():
    refusal = off_limits.check_list_call(call(), KNOWN, frozenset((SHOP,)))
    assert refusal == Refusal("off_limits", SHOP)


def test_the_device_check_still_refuses_todo():
    """ADR 374: no device path reaches a list."""
    facts = {SHOP: off_limits.EntityFacts(SHOP, "todo", "Shopping list")}
    assert off_limits.check(call(), facts) == Refusal("service_not_allowed")
    assert "todo" not in off_limits.ALLOWED


# -- reading --------------------------------------------------------------------------------


def test_one_socket_reads_every_list_shopping_first_and_ticked_last(ha):
    got = lists.read_lists()
    assert [lst.name for lst in got] == ["Shopping list", "Chores", "Garage jobs"]
    assert ha.connections == 1 and len(ha.asked) == 3
    assert [(i.text, i.done) for i in got[0].items] == [
        ("bread", False),
        ("jam", False),
        ("butter", True),
    ]
    assert all(lst.can_add and lst.can_tick and lst.readable for lst in got)


def test_a_refused_list_is_unreadable_and_the_others_stay(ha):
    ha.refused = {JOBS}
    got = {lst.entity_id: lst for lst in lists.read_lists()}
    assert not got[JOBS].readable and got[JOBS].items == ()
    assert got[SHOP].readable and got[SHOP].items


def test_a_refused_sign_in_is_an_error_not_empty_lists(ha):
    ha.auth_ok = False
    with pytest.raises(HouseReadError) as err:
        lists.read_lists()
    assert err.value.code == "unreachable"


def test_a_socket_that_is_not_there_is_an_error(ha, monkeypatch):
    monkeypatch.setattr(
        connection,
        "load_home_assistant",
        lambda: HomeAssistantConnection("http://127.0.0.1:1", fakes.TOKEN),
    )
    with pytest.raises(HouseReadError):
        lists.read_lists()


def test_features_state_and_the_admin_list_decide_what_may_change(ha, admin_list):
    ha.states[0]["attributes"]["supported_features"] = 1  # add, no tick
    ha.states[1]["state"] = "unavailable"
    admin_list.add(CHORES)
    got = {lst.entity_id: lst for lst in lists.read_lists()}
    assert (got[SHOP].can_add, got[SHOP].can_tick) == (True, False)
    assert (got[JOBS].can_add, got[JOBS].can_tick) == (False, False)
    assert (got[CHORES].can_add, got[CHORES].can_tick) == (False, False)
    assert not got[JOBS].readable and got[JOBS].items == ()
    assert got[SHOP].readable and got[CHORES].readable  # off limits can still be read


def test_an_unavailable_list_is_not_written_and_not_called_empty(ha):
    ha.states[0]["state"] = "unavailable"
    with pytest.raises(HouseReadError):
        lists.add_items(SHOP, ["milk"])
    assert ha.posts == []


def test_an_unreadable_admin_list_fails_closed(ha, monkeypatch):
    def down():
        raise HouseReadError("settings_unavailable")

    monkeypatch.setattr(ha_write, "admin_off_limits_ids", down)
    with pytest.raises(HouseReadError):
        lists.read_lists()
    assert ha.posts == []


def test_two_pollers_share_one_read_and_a_write_or_the_clearer_forgets_it(ha):
    ha.delay = 0.1
    threads = [threading.Thread(target=lists.read_lists) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert ha.connections == 1
    lists.read_lists()
    assert ha.connections == 1
    lists.add_items(SHOP, ["milk"])  # its own fresh read
    assert ha.connections == 2
    assert "milk" in [i.text for i in lists.read_lists()[0].items]
    assert ha.connections == 3
    connection.clear_cache()
    lists.read_lists()
    assert ha.connections == 4


def test_a_read_that_began_before_a_write_is_not_kept(ha):
    ha.delay = 0.3
    slow = threading.Thread(target=lists.read_lists)
    slow.start()
    time.sleep(0.15)
    connection.clear_cache()  # what a write does
    slow.join()
    lists.read_lists()
    assert ha.connections == 2


def test_a_failed_read_is_remembered_for_the_pollers(ha):
    ha.auth_ok = False
    for _ in range(3):
        with pytest.raises(HouseReadError):
            lists.read_lists()
    assert ha.connections == 1


def test_a_poller_gives_up_when_another_read_hangs(ha, monkeypatch):
    monkeypatch.setattr(lists, "LOCK_WAIT_SEC", 0.05)
    ha.delay = 0.4
    slow = threading.Thread(target=lists.read_lists)
    slow.start()
    time.sleep(0.1)
    with pytest.raises(HouseBusy):
        lists.read_lists()
    slow.join()


# -- names ----------------------------------------------------------------------------------


def _lst(entity_id, name):
    return lists.HouseList(entity_id, name, True, True, True, ())


@pytest.mark.parametrize(
    "asked,names,found",
    [
        ("shopping", ["Shopping list", "Chores"], ["Shopping list"]),
        ("Einkaufs", ["Shopping list", "Chores"], ["Shopping list"]),
        ("grocery", ["Einkaufszettel"], ["Einkaufszettel"]),
        ("garage jobs", ["Garage Jobs", "Chores"], ["Garage Jobs"]),
        ("to-do", ["Aufgaben", "Shopping list"], ["Aufgaben"]),
        ("shopping", ["Groceries", "Einkaufsliste"], ["Groceries", "Einkaufsliste"]),
        ("Einkaufsliste", ["Einkaufsliste", "Groceries"], ["Einkaufsliste"]),
        ("guest", ["Shopping list"], []),
        ("liste", ["Shopping list"], []),
        ("shopping", ["Shopping", "Shopping list"], ["Shopping list"]),
        ("Shopping list", ["Shopping", "Shopping list"], ["Shopping list"]),
        ("garage jobs", ["Garage jobs list", "Garage jobs-Liste"], ["Garage jobs list"]),
    ],
)
def test_resolve(asked, names, found):
    all_lists = [_lst(f"todo.l{n}", name) for n, name in enumerate(names)]
    got = lists.resolve(asked, all_lists)
    got = [] if got is None else [got] if isinstance(got, lists.HouseList) else list(got)
    assert [lst.name for lst in got] == found


def test_einkaufsliste_finds_the_built_in_shopping_list():
    builtin = _lst(SHOP, "Home")
    assert lists.resolve("Einkaufsliste", [builtin, _lst("todo.x", "Chores")]) is builtin


@pytest.mark.parametrize(
    "raw,clean",
    [
        ("  oat \t\n milk ", "oat milk"),
        ("Ka\u0308se", "K\u00e4se"),
        ("\U0001f468\u200d\U0001f373 flour", "\U0001f468\u200d\U0001f373 flour"),
        ("a\x00b", None),
        ("a\u202eb", None),
        ("   ", None),
        ("x" * 200, "x" * 200),
        ("x" * 201, None),
    ],
)
def test_clean_text(raw, clean):
    assert lists.clean_text(raw) == clean


# -- writing --------------------------------------------------------------------------------


def test_add_posts_each_new_item_once_through_the_one_writer(ha):
    result = lists.add_items(SHOP, ["milk", "BREAD", "butter", "Milk"])
    assert result == lists.AddResult(("milk", "butter"), ("BREAD", "Milk"), "Shopping list")
    assert posted(ha) == [("add_item", "milk"), ("add_item", "butter")]
    assert ha.calls[0][2] == {"entity_id": [SHOP], "item": "milk"}


@pytest.mark.parametrize(
    "failure,unclear,not_sent,code",
    [
        (httpx.ReadTimeout("slow"), "eggs", ("jam2",), "timeout"),
        (httpx.ReadError("reset after sending"), "eggs", ("jam2",), "unreachable"),
        (500, "eggs", ("jam2",), "unreachable"),
        (401, None, ("eggs", "jam2"), "auth"),
        (400, None, ("eggs", "jam2"), "rejected"),
    ],
)
def test_a_failure_on_the_second_item_stops_the_run_without_a_retry(
    ha, failure, unclear, not_sent, code
):
    tried: list[str] = []

    def second_fails(body):
        tried.append(body["item"])
        if body["item"] != "eggs":
            return None
        if isinstance(failure, Exception):
            raise failure
        return failure

    ha.on_post = second_fails
    with pytest.raises(lists.ListWriteStopped) as err:
        lists.add_items(SHOP, ["milk", "eggs", "jam2"])
    stop = err.value
    assert (stop.added, stop.unclear, stop.not_sent, stop.code) == (
        ("milk",),
        unclear,
        not_sent,
        code,
    )
    assert tried == ["milk", "eggs"]  # eggs once, the third never


def test_a_busy_writer_sends_nothing_more(ha, monkeypatch):
    seen: list[str] = []
    real = ha_write.post_service

    def busy_on_second(checked, **kw):
        seen.append(checked.data["item"])
        if len(seen) == 2:
            raise HouseBusy()
        return real(checked, **kw)

    monkeypatch.setattr(ha_write, "post_service", busy_on_second)
    with pytest.raises(lists.ListWriteStopped) as err:
        lists.add_items(SHOP, ["milk", "eggs", "rice"])
    assert (err.value.added, err.value.unclear, err.value.not_sent) == (
        ("milk",),
        None,
        ("eggs", "rice"),
    )
    assert err.value.code == "busy" and posted(ha) == [("add_item", "milk")]


def test_no_time_left_sends_nothing(ha, monkeypatch):
    monkeypatch.setattr(lists, "WRITE_BUDGET_SEC", 0.5)
    with pytest.raises(lists.ListWriteStopped) as err:
        lists.add_items(SHOP, ["milk"])
    assert (err.value.not_sent, err.value.code) == (("milk",), "deadline")
    assert ha.posts == []


def test_a_post_that_could_not_be_sent_in_time_is_not_called_unclear(ha, monkeypatch):
    """Another write holds the slot: nothing leaves, so nothing "may be on the list"."""
    monkeypatch.setattr(lists, "WRITE_BUDGET_SEC", 2.5)
    assert house._write_slot.acquire(blocking=False)
    free = threading.Timer(1.8, house._write_slot.release)
    free.start()
    try:
        with pytest.raises(lists.ListWriteStopped) as err:
            lists.add_items(SHOP, ["milk"])
    finally:
        free.join()
    assert (err.value.unclear, err.value.not_sent, err.value.code) == (None, ("milk",), "deadline")
    assert ha.posts == []


def test_a_later_item_needs_room_for_the_slot_and_the_post(ha, monkeypatch):
    monkeypatch.setattr(lists, "WRITE_BUDGET_SEC", lists.POST_ROOM_SEC + 0.3)
    ha.on_post = lambda body: time.sleep(0.5)
    with pytest.raises(lists.ListWriteStopped) as err:
        lists.add_items(SHOP, ["milk", "eggs"])
    assert (err.value.added, err.value.not_sent, err.value.code) == (
        ("milk",),
        ("eggs",),
        "deadline",
    )


def test_each_post_takes_the_write_slot_on_its_own(ha):
    free_between: list[bool] = []

    def look(body):
        free_between.append(house._write_slot.acquire(blocking=False))

    ha.on_post = look
    lists.add_items(SHOP, ["milk", "eggs"])
    assert free_between == [False, False]  # held during a post
    assert house._write_slot.acquire(blocking=False)  # and free afterwards
    house._write_slot.release()


def test_the_admin_list_blocks_a_write(ha, admin_list):
    admin_list.add(SHOP)
    with pytest.raises(lists.ListReadOnly):
        lists.add_items(SHOP, ["milk"])
    with pytest.raises(lists.ListReadOnly):
        lists.set_done(SHOP, "1", True)
    assert ha.posts == []


def test_a_list_put_off_limits_after_the_read_is_still_refused_at_the_post(ha, monkeypatch):
    answers = [frozenset(), frozenset((SHOP,))]  # the read, then the check before the post
    monkeypatch.setattr(ha_write, "admin_off_limits_ids", lambda: answers.pop(0))
    with pytest.raises(lists.ListReadOnly):
        lists.add_items(SHOP, ["milk"])
    assert ha.posts == []


@pytest.mark.parametrize(
    "entity_id,expected", [("todo.gone", lists.ListNotFound), (SHOP, lists.ListReadOnly)]
)
def test_add_to_a_missing_or_read_only_list(ha, entity_id, expected):
    ha.states[0]["attributes"]["supported_features"] = 4
    with pytest.raises(expected):
        lists.add_items(entity_id, ["milk"])
    assert ha.posts == []


def test_add_to_an_unreadable_list_is_an_error(ha):
    ha.refused = {SHOP}
    with pytest.raises(HouseReadError):
        lists.add_items(SHOP, ["milk"])
    assert ha.posts == []


def test_tick_and_untick_send_an_explicit_status(ha):
    lists.set_done(SHOP, "1", True)
    lists.set_done(SHOP, "2", False)
    assert [body for _d, _s, body in ha.calls] == [
        {"entity_id": [SHOP], "item": "1", "status": "completed"},
        {"entity_id": [SHOP], "item": "2", "status": "needs_action"},
    ]


def test_an_item_that_is_gone_is_not_posted(ha):
    with pytest.raises(lists.ItemGone):
        lists.set_done(SHOP, "77", True)
    assert ha.posts == []


def test_item_text_and_list_names_are_not_logged(ha, caplog):
    caplog.set_level(logging.DEBUG)
    # websockets logs the start and end of a frame only: the item sits at the very end of one.
    ha.items[CHORES] = [{"uid": "7", "status": "needs_action", "summary": "secretjam"}]
    ha.on_post = lambda body: 500
    with pytest.raises(lists.ListWriteStopped):
        lists.add_items(SHOP, ["secretmilk"])
    assert "secretmilk" not in caplog.text and "Shopping list" not in caplog.text
    assert "secretjam" not in caplog.text and fakes.TOKEN[:8] not in caplog.text
