# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/lists`` — status codes, sign-in, origin and limits (LUM-1198)."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient
from rate_limit import RequestRateLimiter
from routes.api_v1 import lists as route
from services.house import connection
from services.house import ha_write
from services.house import lists as house_lists
from services.house.errors import HouseBusy
from services.house.errors import HouseNotConnected
from tests.test_house_lists import CHORES
from tests.test_house_lists import JOBS
from tests.test_house_lists import SHOP
from tests.test_house_lists import admin_list  # noqa: F401 - fixture
from tests.test_house_lists import ha  # noqa: F401 - fixture
from tests.test_house_lists import posted
from tests.test_house_lists import row

ITEMS = f"/api/v1/lists/{SHOP}/items"


@pytest.fixture
def client(monkeypatch):
    import main

    monkeypatch.setattr(
        route, "_write_limiter", RequestRateLimiter(max_requests=60, window_seconds=60)
    )
    with TestClient(main.app) as c:
        yield c


def add(client, text="milk", url=ITEMS, **kw):
    return client.post(url, json={"text": text}, **kw)


def tick(client, uid="1", done=True, url=ITEMS, **kw):
    return client.patch(url, json={"uid": uid, "done": done}, **kw)


def code(response):
    return response.status_code, response.json()["detail"]["code"]


def test_get_gives_every_list_with_its_items(client, ha):  # noqa: F811
    body = client.get("/api/v1/lists").json()
    assert [lst["id"] for lst in body["lists"]] == [SHOP, CHORES, JOBS]
    shop = body["lists"][0]
    assert shop["name"] == "Shopping list" and shop["more"] == 0
    assert shop["can_add"] and shop["can_tick"] and shop["readable"]
    assert shop["items"][0] == {"uid": "1", "text": "bread", "done": False}
    assert shop["items"][-1] == {"uid": "2", "text": "butter", "done": True}


def test_only_the_shown_items_are_cut_ticked_ones_first(client, ha, monkeypatch):  # noqa: F811
    monkeypatch.setattr(house_lists, "MAX_ITEMS_SHOWN", 2)
    ha.items[SHOP] = [row("1", "a", done=True), row("2", "b"), row("3", "c")]
    shop = client.get("/api/v1/lists").json()["lists"][0]
    assert [i["text"] for i in shop["items"]] == ["b", "c"] and shop["more"] == 1
    # An item beyond the cut can still be unticked, and is still a duplicate when open.
    assert tick(client, "1", False).status_code == 200
    assert add(client, "c").json() == {"result": "already_there"}


def test_add_and_tick(client, ha):  # noqa: F811
    assert add(client).json() == {"result": "added"}
    assert add(client, "bread").json() == {"result": "already_there"}
    assert tick(client).json() == {"result": "ok"}
    assert posted(ha) == [("add_item", "milk"), ("update_item", "1")]


@pytest.mark.parametrize(
    "body", [{"text": ""}, {"text": "  "}, {"text": "x" * 201}, {"text": "a\u0000b"}, {}]
)
def test_bad_text_is_422_and_nothing_is_sent(client, ha, body):  # noqa: F811
    assert client.post(ITEMS, json=body).status_code == 422
    assert ha.posts == []


def test_bad_bodies_and_ids_are_422(client, ha):  # noqa: F811
    assert client.patch(ITEMS, json={"uid": "1", "done": "yes"}).status_code == 422
    assert add(client, url="/api/v1/lists/light.kitchen/items").status_code == 422
    assert ha.posts == []


def test_missing_and_read_only(client, ha):  # noqa: F811
    assert code(add(client, url="/api/v1/lists/todo.gone/items")) == (404, "list_not_found")
    assert code(tick(client, "77")) == (404, "item_not_found")
    ha.states[0]["attributes"]["supported_features"] = 0
    connection.clear_cache()
    assert code(add(client)) == (409, "list_read_only")
    assert code(tick(client)) == (409, "list_read_only")
    assert ha.posts == []


def test_a_list_that_cannot_be_read_is_503(client, ha):  # noqa: F811
    ha.refused = {SHOP}
    assert code(add(client)) == (503, "home_assistant_unreachable")


def test_home_assistant_off_is_409_and_unreachable_503(client, ha, monkeypatch):  # noqa: F811
    def off():
        raise HouseNotConnected("off")

    ha.auth_ok = False
    assert code(client.get("/api/v1/lists")) == (503, "home_assistant_unreachable")
    monkeypatch.setattr(connection, "load_home_assistant", off)
    for response in (client.get("/api/v1/lists"), add(client), tick(client)):
        assert code(response) == (409, "house_not_connected")


@pytest.mark.parametrize(
    "failure,expected",
    [
        (400, (409, "list_refused")),
        (401, (503, "home_assistant_unreachable")),
        (500, (504, "list_write_unknown")),
        (httpx.ReadTimeout("slow"), (504, "list_write_unknown")),
    ],
)
def test_a_failed_write(client, ha, failure, expected):  # noqa: F811
    def fail(body):
        if isinstance(failure, Exception):
            raise failure
        return failure

    ha.on_post = fail
    assert code(add(client)) == expected
    assert code(tick(client)) == expected


def test_a_busy_writer_is_503(client, ha, monkeypatch):  # noqa: F811
    def busy(*a, **kw):
        raise HouseBusy()

    monkeypatch.setattr(ha_write, "post_service", busy)
    assert code(add(client)) == (503, "house_busy")
    assert code(tick(client)) == (503, "house_busy")


def test_no_time_to_send_is_503(client, ha, monkeypatch):  # noqa: F811
    monkeypatch.setattr(house_lists, "WRITE_BUDGET_SEC", 0.5)
    assert code(add(client)) == (503, "house_busy")
    assert ha.posts == []


def test_a_member_has_sixty_writes_a_minute(client, ha, monkeypatch):  # noqa: F811
    monkeypatch.setattr(
        route, "_write_limiter", RequestRateLimiter(max_requests=1, window_seconds=60)
    )
    assert add(client).status_code == 200
    assert code(tick(client)) == (429, "rate_limited")
    assert client.get("/api/v1/lists").status_code == 200


# -- who may ask ----------------------------------------------------------------------------


def _calls(client, headers):
    return (
        client.get("/api/v1/lists", headers=headers),
        add(client, headers=headers),
        tick(client, headers=headers),
    )


@pytest.fixture
def signed_in(monkeypatch):
    from auth import mint_access_token

    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-lists-access-secret-0123456789abcdef")
    monkeypatch.delenv("LUMOGIS_PUBLIC_ORIGIN", raising=False)
    return mint_access_token


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer lspk_" + "a" * 45},
        {"Authorization": "Bearer lmcp_" + "a" * 45},
    ],
    ids=["signed out", "speaker token", "phone key"],
)
def test_no_member_session_is_401_on_all_three(signed_in, client, ha, headers):  # noqa: F811
    assert [r.status_code for r in _calls(client, headers)] == [401, 401, 401]
    assert ha.posts == []


def test_another_website_cannot_write(monkeypatch, ha):  # noqa: F811
    """A mini app: the real app answers 401 to a request with no Bearer before any route."""
    from auth import UserContext
    from authz import require_user
    from fastapi import FastAPI

    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.delenv("LUMOGIS_PUBLIC_ORIGIN", raising=False)
    monkeypatch.setattr(route, "get_user", lambda request: UserContext("kim", True, "user"))
    mini = FastAPI()
    mini.include_router(route.router)
    mini.dependency_overrides[require_user] = lambda: UserContext("kim", True, "user")
    c = TestClient(mini)
    foreign = {"Origin": "https://evil.example"}
    assert add(c, headers=foreign).status_code == 403
    assert tick(c, headers=foreign).status_code == 403
    assert ha.posts == []
    own = {"Origin": "http://testserver"}
    assert add(c, headers=own).status_code == 200
    assert tick(c, headers=own).status_code == 200
