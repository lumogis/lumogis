# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``research`` on ``POST /api/v1/chat/completions`` and the Stop route (LUM-48)."""

from __future__ import annotations

import uuid

import pytest
from services.conversations import TurnIds
from tests.test_browser_keys import _browser_key
from tests.test_capture_tokens import _bearer
from tests.test_capture_tokens import auth_on  # noqa: F401 -- fixture
from tests.test_capture_tokens import store  # noqa: F401 -- fixture
from tests.test_chat_voice_flag import captured  # noqa: F401 -- fixture
from tests.test_chat_voice_flag import client  # noqa: F401 -- fixture
from tests.test_mcp_tokens_routes import _mint_jwt
from tests.test_mcp_tokens_routes import _seed

from services import research_runs as runs

SAID = "Which heat pump suits our house?"


@pytest.fixture
def ready(monkeypatch):
    """Web search on, a tested model, and runs that are recorded instead of started."""
    state = {"level": "on", "model": True, "started": [], "saved": [], "replaced": []}
    monkeypatch.setattr(runs, "_runs", {})
    monkeypatch.setattr(runs.web_search, "availability", lambda _: state["level"])
    monkeypatch.setattr(runs, "model_ready", lambda _: state["model"])

    def start(user_id, question, answer_id):
        state["started"].append((user_id, question, answer_id))
        return not state.get("busy")

    monkeypatch.setattr(runs, "_start", start)
    monkeypatch.setattr(
        runs, "stop_replaced", lambda user, answer: state["replaced"].append(answer)
    )

    import routes.api_v1.chat as v1_chat

    monkeypatch.setattr(
        v1_chat, "begin_turn", lambda **kw: TurnIds(kw["user_message_id"], str(uuid.uuid4()))
    )
    monkeypatch.setattr(v1_chat, "finish_turn", lambda **kw: state["saved"].append(kw))
    monkeypatch.setattr(v1_chat.market_searches, "stop_replaced", lambda *_: None)
    return state


def _post(client, expect=200, *, saved=True, **extra):  # noqa: F811
    body = {
        "model": "m",
        "stream": False,
        "messages": [{"role": "user", "content": SAID}],
        "research": True,
    }
    if saved:
        body |= {"conversation_id": str(uuid.uuid4()), "user_message_id": str(uuid.uuid4())}
    r = client.post("/api/v1/chat/completions", json={**body, **extra})
    assert r.status_code == expect, r.text
    return r


def _answer(client, **extra):  # noqa: F811
    return _post(client, **extra).json()["message"]["content"]


def test_a_run_is_started_and_the_step_saved(client, captured, ready):  # noqa: F811
    assert _answer(client) == runs.STARTED
    ((user, question, answer_id),) = ready["started"]
    assert (user, question) == ("default", SAID)
    (saved,) = ready["saved"]
    assert saved["assistant_message_id"] == answer_id
    assert saved["steps"] == [{"kind": "web", "label": "Deep research", "ran": True}]
    assert saved["content"] == runs.STARTED
    assert captured == []  # no model wrote anything


def test_a_stream_carries_the_step_and_the_answer(client, captured, ready):  # noqa: F811
    body = _post(client, stream=True).text
    assert '"label": "Deep research"' in body or '"label":"Deep research"' in body
    assert "researching this on the web" in body
    assert captured == []


@pytest.mark.parametrize(
    ("change", "text"),
    [
        ({"level": "off"}, runs.SEARCH_OFF),
        ({"level": "privacy_level"}, runs.LOCAL_ONLY),
        ({"model": False}, runs.NO_MODEL),
        ({"busy": True}, runs.STILL_RESEARCHING),
    ],
)
def test_a_refusal_is_saved_with_the_step_too(client, captured, ready, change, text):  # noqa: F811
    ready.update(change)
    assert _answer(client) == text
    assert ready["saved"][0]["steps"] == [{"kind": "web", "label": "Deep research", "ran": False}]
    assert captured == []


def test_a_temporary_chat_is_refused(client, captured, ready):  # noqa: F811
    assert _answer(client, saved=False) == runs.NEEDS_SAVED_CHAT
    assert ready["started"] == []


def test_a_message_with_a_file_is_refused(client, captured, ready, monkeypatch):  # noqa: F811
    import routes.api_v1.chat as v1_chat

    monkeypatch.setattr(v1_chat, "_validate_attachment_ids", lambda *_: [str(uuid.uuid4())])
    assert _answer(client) == runs.NO_FILES
    assert ready["started"] == []


def test_a_question_too_long_is_refused(client, captured, ready):  # noqa: F811
    messages = [{"role": "user", "content": "why " * 600}]
    assert _answer(client, messages=messages) == runs.TOO_LONG


@pytest.mark.parametrize(
    "said",
    [
        "remind me tomorrow at 9 to call the plumber",
        "add milk to the shopping list",
        "check prices for TVs on eBay",
    ],
)
def test_research_comes_before_the_readings_of_the_message(client, captured, ready, said):  # noqa: F811
    # A stream, as the web app asks: reminders are read only then.
    _post(client, messages=[{"role": "user", "content": said}], stream=True)
    assert [turn["content"] for turn in ready["saved"]] == [runs.STARTED]


@pytest.mark.parametrize("bad", ["yes", 1, "true", None])
def test_research_is_a_strict_bool(client, captured, ready, bad):  # noqa: F811
    _post(client, expect=422, research=bad)


def test_answer_at_home_never_starts_it(client, captured, ready):  # noqa: F811
    assert _answer(client, stay_home=True) == "answer"
    assert ready["started"] == [] and len(captured) == 1


def test_every_replaced_question_stops_an_old_run(client, captured, ready):  # noqa: F811
    ids = {"after_message_id": str(uuid.uuid4()), "replaces_message_id": str(uuid.uuid4())}
    _post(client, stream=True, **ids)
    _post(client, stream=True, research=False, **ids)
    assert len(ready["replaced"]) == 2


def test_the_shell_offers_it_only_with_web_search_and_a_tested_model(monkeypatch):
    from routes.api_v1 import me_shell

    for web, model, offered in [(True, True, True), (False, True, False), (True, False, False)]:
        monkeypatch.setattr(me_shell, "_web_search_available", lambda _, web=web: web)
        monkeypatch.setattr(runs, "model_ready", lambda _, model=model: model)
        assert me_shell._research_available("anna") is offered


def test_stop_is_for_the_members_own_session(auth_on, store, client, monkeypatch):  # noqa: F811
    alice = _seed(store, email="alice@home.lan", role="user")
    bo = _seed(store, email="bo@home.lan", role="user")
    run = runs.Run(str(uuid.uuid4()), alice, str(uuid.uuid4()))
    monkeypatch.setattr(runs, "_runs", {alice: run})
    ended = []
    monkeypatch.setattr(runs, "end", lambda run, text: ended.append(text))
    url = f"/api/v1/research/{run.id}/stop"
    key = _bearer(_browser_key(client, alice)[0])
    assert client.post(url, headers=key).status_code == 401
    other = client.post(url, headers=_bearer(_mint_jwt(bo, "user")))
    assert other.status_code == 404
    assert other.json()["detail"] == {"error": "research_not_found"}
    assert client.post(url, headers=_bearer(_mint_jwt(alice, "user"))).status_code == 204
    assert ended == [runs.STOPPED] and run.stop.is_set()
