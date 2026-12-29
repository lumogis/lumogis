# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A search's states, and the four routes of the browser (LUM-1211). Real SQL:
``test_market_searches_live.py``."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pathlib import Path

import pytest
from models.browser import SearchResultRequest
from tests.market_memory_store import MarketMemoryStore
from tests.test_browser_keys import _browser_key
from tests.test_capture_tokens import _bearer
from tests.test_capture_tokens import _phone_key
from tests.test_capture_tokens import auth_on  # noqa: F401 -- fixture
from tests.test_capture_tokens import client  # noqa: F401 -- fixture
from tests.test_capture_tokens import store  # noqa: F401 -- fixture
from tests.test_mcp_tokens_routes import _mint_jwt
from tests.test_mcp_tokens_routes import _seed

import config
from services import market_chat
from services import market_searches as m

_FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "clients/lumogis-web/tests/fixtures/browser-search-result.json"
)
T0 = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
TAKE = "/api/v1/browser/searches/take"
RESULT = {"ending": "done", "offers": [], "left_out": {}}


@pytest.fixture
def searches(store, monkeypatch):  # noqa: F811
    """The search table in front of the token and user store."""
    import auth

    fake = MarketMemoryStore(store)
    monkeypatch.setitem(config._instances, "metadata_store", fake)
    monkeypatch.setattr(m, "_asked", {})
    monkeypatch.setattr(m, "_offered", {})
    auth._browser_token_limiter.clear()
    return fake


def _clock(monkeypatch, at):
    monkeypatch.setattr(m, "_now", lambda: at)


def _search(searches, user_id, site="ebay") -> tuple[str, str]:
    answer_id = searches.add_answer(user_id)
    assert m.create(user_id, answer_id, site, "drone", None)
    return next(i for i, r in searches.rows.items() if r["message_id"] == answer_id), answer_id


def test_one_unfinished_search_for_each_member(searches):
    _search(searches, "ann")
    assert not m.create("ann", searches.add_answer("ann"), "ebay", "kayak", None)
    _search(searches, "bo")


def test_another_members_answer_takes_no_search(searches):
    assert not m.create("bo", searches.add_answer("ann"), "ebay", "drone", None)
    assert searches.rows == {}


def test_a_waiting_search_ends_after_ten_minutes(searches, monkeypatch):
    _clock(monkeypatch, T0)
    search_id, answer_id = _search(searches, "ann", "facebook")
    m.settle("ann", T0 + timedelta(minutes=10, seconds=-1))
    assert searches.rows[search_id]["state"] == "waiting"
    m.settle("ann", T0 + timedelta(minutes=10))
    assert searches.rows[search_id]["state"] == "finished"
    assert searches.answers[answer_id]["content"] == market_chat.never_started("facebook")


def test_a_silent_search_ends_after_three_minutes(searches, monkeypatch):
    _clock(monkeypatch, T0)
    search_id, answer_id = _search(searches, "ann")
    assert m.take("ann", ["ebay"])["id"] == search_id
    m.settle("ann", T0 + timedelta(minutes=3, seconds=-1))
    assert searches.rows[search_id]["state"] == "running"
    m.settle("ann", T0 + timedelta(minutes=3))
    assert searches.answers[answer_id]["content"] == market_chat.SILENT
    assert m.heartbeat("ann", search_id, 1, 12) is False
    assert m.finish("ann", search_id, "late", home_model=True) is False
    assert searches.answers[answer_id]["content"] == market_chat.SILENT


def test_a_finished_row_goes_after_a_day(searches, monkeypatch):
    _clock(monkeypatch, T0)
    search_id, _ = _search(searches, "ann")
    m.take("ann", ["ebay"])
    assert m.finish("ann", search_id, "prices", home_model=True)
    m.settle("ann", T0 + timedelta(days=1, seconds=-1))
    assert search_id in searches.rows
    m.settle("ann", T0 + timedelta(days=1))
    assert searches.rows == {}


def test_a_search_waits_while_its_answer_is_still_being_written(searches, monkeypatch):
    _clock(monkeypatch, T0)
    search_id, answer_id = _search(searches, "ann")
    searches.answers[answer_id]["status"] = "streaming"
    m.settle("ann", T0 + timedelta(minutes=10))
    assert searches.rows[search_id]["state"] == "waiting"
    m.take("ann", ["ebay"])
    m.settle("ann", T0 + timedelta(minutes=3))
    with pytest.raises(m.AnswerStillBeingWritten):
        m.finish("ann", search_id, "prices", home_model=True)
    assert searches.rows[search_id]["state"] == "running"
    searches.answers[answer_id]["status"] = "complete"
    assert m.finish("ann", search_id, "prices", home_model=True) is True
    assert searches.answers[answer_id]["content"] == "prices"


def test_stop_while_the_answer_is_streaming_keeps_the_browser_away(searches, monkeypatch):
    _clock(monkeypatch, T0)
    search_id, answer_id = _search(searches, "ann")
    searches.answers[answer_id]["status"] = "streaming"
    assert m.stop("ann", search_id) is True
    assert m.take("ann", ["ebay"]) is None
    m.settle("ann", T0)
    assert searches.rows[search_id]["state"] == "waiting"
    searches.answers[answer_id]["status"] = "complete"
    m.settle("ann", T0)
    assert searches.rows[search_id]["state"] == "finished"
    assert searches.answers[answer_id]["content"] == market_chat.STOPPED_BEFORE


def test_stop_still_lands_when_the_browser_takes_the_search_just_then(searches, monkeypatch):
    search_id, answer_id = _search(searches, "ann")
    searches.answers[answer_id]["status"] = "streaming"
    end = m._end

    def taken_meanwhile(*args):
        try:
            return end(*args)
        except m.AnswerStillBeingWritten:
            assert m.take("ann", ["ebay"])
            raise

    monkeypatch.setattr(m, "_end", taken_meanwhile)
    assert m.stop("ann", search_id) is True
    assert m.heartbeat("ann", search_id, 0, 0) is False


@pytest.mark.parametrize("status", ["gone", "error"])
def test_an_answer_that_cannot_be_written_does_not_keep_the_search_open(searches, status):
    search_id, answer_id = _search(searches, "ann")
    m.take("ann", ["ebay"])
    if status == "gone":
        del searches.answers[answer_id]
    else:
        searches.answers[answer_id]["status"] = status
    assert m.finish("ann", search_id, "prices", home_model=True) is True
    assert searches.rows[search_id]["state"] == "finished"


def test_the_result_is_503_while_the_answer_is_still_being_written(
    auth_on,  # noqa: F811
    store,  # noqa: F811
    client,  # noqa: F811
    searches,
):
    alice, session = _member(store)
    search_id, answer_id = _search(searches, alice)
    searches.answers[answer_id]["status"] = "streaming"
    m.take(alice, ["ebay"])
    early = client.post(_url(search_id, "result"), json=RESULT, headers=session)
    assert early.status_code == 503, early.text
    searches.answers[answer_id]["status"] = "complete"
    again = client.post(_url(search_id, "result"), json=RESULT, headers=session)
    assert again.status_code == 204, again.text


def test_take_gives_only_a_site_the_browser_named(searches):
    _search(searches, "ann", "gumtree")
    assert m.take("ann", []) is None
    assert m.take("ann", ["ebay", "facebook"]) is None
    assert m.take("ann", ["gumtree"])["site"] == "gumtree"
    assert m.take("ann", ["gumtree"]) is None


# -- the routes ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "level,restriction", [("local_only", "inherit"), ("allow_cloud", "local_only")]
)
def test_a_level_that_keeps_lookups_home_hands_out_nothing(
    auth_on,  # noqa: F811
    store,  # noqa: F811
    client,  # noqa: F811
    searches,
    level,
    restriction,
):
    alice, session = _member(store)
    search_id, _ = _search(searches, alice)
    searches.level, searches.restriction = level, restriction
    taken = client.post(TAKE, json={"sites": ["ebay"]}, headers=session)
    assert taken.json() == {"search": None}
    assert searches.rows[search_id]["state"] == "waiting"
    assert m.presence(alice) == (True, frozenset({"ebay"}))


def _member(store, email="alice@home.lan"):  # noqa: F811
    user_id = _seed(store, email=email, role="user")
    return user_id, _bearer(_mint_jwt(user_id, "user"))


def _url(search_id, what):
    return f"/api/v1/browser/searches/{search_id}/{what}"


def test_a_browser_key_takes_signs_life_and_sends_the_result(auth_on, store, client, searches):  # noqa: F811
    alice, _ = _member(store)
    key = _bearer(_browser_key(client, alice)[0])
    search_id, answer_id = _search(searches, alice)

    busy = client.post(TAKE, json={"sites": ["ebay"], "busy": True}, headers=key)
    assert busy.json() == {"search": None}
    assert m.presence(alice) == (True, frozenset({"ebay"}))

    taken = client.post(TAKE, json={"sites": ["ebay"]}, headers=key)
    assert taken.status_code == 200, taken.text
    assert taken.json() == {
        "search": {"id": search_id, "site": "ebay", "words": "drone", "max_price": None}
    }
    alive = client.post(_url(search_id, "alive"), json={"done": 3, "total": 12}, headers=key)
    assert alive.json() == {"go_on": True}
    sent = client.post(_url(search_id, "result"), json=RESULT, headers=key)
    assert sent.status_code == 204, sent.text
    text = searches.answers[answer_id]["content"]
    assert "drone on eBay" in text and "No offer fits." in text

    again = client.post(
        _url(search_id, "result"), json={**RESULT, "ending": "blocked"}, headers=key
    )
    assert again.status_code == 404
    assert searches.answers[answer_id]["content"] == text


@pytest.mark.parametrize("read", [True, False])
def test_only_a_result_with_offers_holds_the_home_models_words(
    auth_on,  # noqa: F811
    store,  # noqa: F811
    client,  # noqa: F811
    searches,
    read,
):
    alice, _ = _member(store)
    key = _bearer(_browser_key(client, alice)[0])
    search_id, answer_id = _search(searches, alice)
    client.post(TAKE, json={"sites": ["ebay"]}, headers=key)
    offer = {"title": "Drone", "price_text": "$5", "price": 5, "links": [], "warnings": []}
    result = {**RESULT, "offers": [offer] if read else []}
    assert client.post(_url(search_id, "result"), json=result, headers=key).status_code == 204
    assert searches.answers[answer_id]["home_model"] is read


def test_another_member_gets_nothing(auth_on, store, client, searches):  # noqa: F811
    alice, _ = _member(store)
    bo, bo_session = _member(store, "bo@home.lan")
    key = _bearer(_browser_key(client, bo)[0])
    search_id, answer_id = _search(searches, alice)

    assert client.post(TAKE, json={"sites": ["ebay"]}, headers=key).json() == {"search": None}
    assert m.take(alice, ["ebay"])
    alive = client.post(_url(search_id, "alive"), json={"done": 0, "total": 0}, headers=key)
    assert alive.json() == {"go_on": False}
    assert client.post(_url(search_id, "result"), json=RESULT, headers=key).status_code == 404
    assert client.post(_url(search_id, "stop"), headers=bo_session).status_code == 404
    assert m.active_in_chat(bo, searches.answers[answer_id]["conversation_id"]) == {}
    row = searches.rows[search_id]
    assert (row["state"], row["stop_wanted"]) == ("running", False)
    assert searches.answers[answer_id]["content"] == ""


def test_stop_needs_the_members_own_session(auth_on, store, client, searches):  # noqa: F811
    alice, session = _member(store)
    key = _bearer(_browser_key(client, alice)[0])
    search_id, answer_id = _search(searches, alice)

    assert client.post(_url(search_id, "stop"), headers=key).status_code == 401
    assert searches.rows[search_id]["state"] == "waiting"
    assert client.post(_url(search_id, "stop"), headers=session).status_code == 204
    assert searches.answers[answer_id]["content"] == market_chat.STOPPED_BEFORE
    assert client.post(_url(search_id, "stop"), headers=session).status_code == 404


def test_stop_during_a_run_tells_the_browser(auth_on, store, client, searches):  # noqa: F811
    alice, session = _member(store)
    search_id, _ = _search(searches, alice)
    m.take(alice, ["ebay"])
    assert client.post(_url(search_id, "stop"), headers=session).status_code == 204
    alive = client.post(_url(search_id, "alive"), json={"done": 1, "total": 2}, headers=session)
    assert alive.json() == {"go_on": False}
    assert searches.rows[search_id]["state"] == "running"  # until its result comes


def test_other_keys_do_not_take(auth_on, store, client, searches, monkeypatch):  # noqa: F811
    monkeypatch.setattr("config.is_mcp_enabled", lambda: True)
    alice, _ = _member(store)
    phone = _bearer(_phone_key(client, alice)[0])
    assert client.post(TAKE, json={"sites": []}, headers=phone).status_code == 401
    mcp = client.post(
        "/api/v1/me/mcp-tokens",
        json={"label": "app", "scopes": ["mcp:read"]},
        headers=_bearer(_mint_jwt(alice, "user")),
    )
    assert mcp.status_code == 201, mcp.text
    refused = client.post(TAKE, json={"sites": []}, headers=_bearer(mcp.json()["plaintext"]))
    assert refused.status_code == 403
    assert refused.json() == {"error": "token cannot search"}
    assert m.presence(alice) is None


@pytest.mark.parametrize(
    "path,body",
    [
        (TAKE, {"sites": ["amazon"]}),
        (TAKE, {"sites": ["ebay"] * 4}),
        (TAKE, {"sites": [], "address": "https://x"}),
        (_url(uuid.UUID(int=1), "alive"), {"done": 13, "total": 12}),
        (_url("nonsense", "alive"), {"done": 0, "total": 0}),
        (_url(uuid.UUID(int=1), "result"), {**RESULT, "ending": "Done!"}),
        (_url(uuid.UUID(int=1), "result"), {**RESULT, "left_out": {"sold": 0}}),
        (_url(uuid.UUID(int=1), "result"), {**RESULT, "left_out": {"<b>": 1}}),
    ],
)
def test_a_bad_request_is_422(auth_on, store, client, searches, path, body):  # noqa: F811
    _, session = _member(store)
    assert client.post(path, json=body, headers=session).status_code == 422


def test_what_the_extension_really_sends_is_accepted():
    """The extension's test writes the file from a real run (long lines, double offers)."""
    body = SearchResultRequest.model_validate(json.loads(_FIXTURE.read_text(encoding="utf-8")))
    assert body.offers and body.left_out
