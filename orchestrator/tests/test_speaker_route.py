# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The speaker credential gate and ``/api/v1/house/*`` through the real app (LUM-907, A1–A9, R1–R9).

The token store and the turn are faked; the middleware, the routes, the body checks and the rate
limit are real. ``AUTH_ENABLED=true`` throughout: with sign-in off the feature is off.
"""

from __future__ import annotations

import json
from datetime import datetime
from datetime import timezone

import pytest
from fastapi.testclient import TestClient
from models.speaker import SpeakerTurnOut
from routes.api_v1 import house_conversation as route
from services.speaker import tokens as speaker_tokens
from services.speaker.tokens import SpeakerToken

GOOD = "lspk_" + "a" * 45
TOKEN = SpeakerToken(
    "11111111-1111-1111-1111-111111111111", "Kitchen", datetime.now(timezone.utc), None
)
BODY = {"v": 1, "text": "what's for dinner", "conversation_id": "conv-1"}
CHECK = "/api/v1/house/speaker/check"
TURN = "/api/v1/house/conversation"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-speaker-route-secret-do-not-use")
    monkeypatch.setattr(
        speaker_tokens, "verify", lambda presented: TOKEN if presented == GOOD else None
    )
    route._limiter._store.clear()
    import main

    return TestClient(main.app)


@pytest.fixture
def turns(monkeypatch):
    seen = []

    def fake(req, token):
        seen.append((req, token))
        return SpeakerTurnOut(
            speech="Pasta?", continue_conversation=True, conversation_id=req.conversation_id
        )

    monkeypatch.setattr(route.turn, "run_turn", fake)
    return seen


def _h(token=GOOD):
    return {"Authorization": f"Bearer {token}"}


def _member_jwt(monkeypatch):
    from auth import mint_access_token

    return mint_access_token("member-1", "user")


def test_a1_check_with_a_valid_token(client, monkeypatch):
    monkeypatch.setattr(route, "house_available", lambda: True)
    r = client.get(CHECK, headers=_h())
    assert r.status_code == 200 and r.json() == {"ok": True, "house": True, "contract": 1}


@pytest.mark.parametrize("path", [CHECK, TURN])
@pytest.mark.parametrize("auth", [None, "Bearer", "Bearer lspk_nope", "Bearer lmcp_" + "a" * 45])
def test_a2_no_or_bad_token_is_401_on_both_paths(client, path, auth):
    headers = {"Authorization": auth} if auth else {}
    r = client.request("GET" if path == CHECK else "POST", path, headers=headers, json=BODY)
    assert r.status_code == 401 and r.json() == {"error": "speaker_token_required"}


@pytest.mark.parametrize("path", [CHECK, TURN])
def test_a3_a_member_jwt_is_refused_on_the_speaker_paths(client, monkeypatch, path):
    r = client.request(
        "GET" if path == CHECK else "POST", path, headers=_h(_member_jwt(monkeypatch)), json=BODY
    )
    assert r.status_code == 401


def test_a4_a_speaker_token_is_refused_everywhere_else(client):
    for method, path in (
        ("GET", "/api/v1/me/mcp-tokens"),
        ("GET", "/api/v1/admin/house"),
        ("POST", "/api/v1/chat/completions"),
        ("GET", "/api/v1/house/speaker/check/"),  # not the exact path
        ("GET", "/api/v1/house/conversation"),
    ):
        r = client.request(method, path, headers=_h(), json={})
        assert r.status_code in (401, 404, 405), (path, r.status_code)
        assert r.status_code != 200


def test_a5_with_sign_in_off_the_speaker_paths_answer_sign_in_required(client, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    for method, path in (("GET", CHECK), ("POST", TURN)):
        r = client.request(method, path, headers=_h(), json=BODY)
        assert r.status_code == 401 and r.json() == {"error": "sign_in_required"}


def test_a6_a_token_store_error_is_503_not_401(client, monkeypatch):
    def down(_presented):
        raise speaker_tokens.SpeakerTokenStoreError

    monkeypatch.setattr(speaker_tokens, "verify", down)
    r = client.get(CHECK, headers=_h())
    assert r.status_code == 503 and r.json() == {"error": "unavailable"}


def test_a7_a_handler_reached_without_the_gate_refuses(monkeypatch, turns):
    """Defence in depth: the handler checks the surface the gate sets."""
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(route.router)
    r = TestClient(app).post(TURN, json=BODY)
    assert r.status_code == 401 and turns == []


def test_r1_a_turn_answers_200_with_the_contract_shape(client, turns):
    r = client.post(TURN, headers=_h(), json={**BODY, "area_id": "kitchen", "extra": "ignored"})
    assert r.status_code == 200
    assert r.json() == {
        "speech": "Pasta?",
        "continue_conversation": True,
        "conversation_id": "conv-1",
    }
    req, token = turns[0]
    assert req.area_id == "kitchen" and token.id == TOKEN.id


@pytest.mark.parametrize(
    "bad",
    [
        {**BODY, "text": ""},
        {**BODY, "text": "x" * 1001},
        {**BODY, "conversation_id": "has space"},
        {**BODY, "conversation_id": "x" * 65},
        {**BODY, "v": 2},
        {**BODY, "satellite_id": "NotAnEntity"},
        {**BODY, "timeout_s": 4},
        {"text": "no conversation id"},
    ],
)
def test_r2_an_invalid_body_is_422_and_runs_no_turn(client, turns, bad):
    r = client.post(TURN, headers=_h(), json=bad)
    assert r.status_code == 422 and turns == []


def test_r3_a_body_that_is_not_json_is_422(client, turns):
    r = client.post(TURN, headers={**_h(), "Content-Type": "application/json"}, content=b"{nope")
    assert r.status_code == 422 and turns == []


def test_r4_a_body_over_16_kb_is_413(client, turns):
    big = {**BODY, "speaker_claim": {"x": "y" * 20000}}
    r = client.post(TURN, headers=_h(), content=json.dumps(big))
    assert r.status_code == 413 and turns == []


def test_r4b_a_chunked_body_over_16_kb_is_413_without_a_length_header(client, turns):
    # VERIFY-PLAN: added — the cap must hold when no Content-Length is sent.
    def chunks():
        for _ in range(40):
            yield b"x" * 1024

    r = client.post(TURN, headers=_h(), content=chunks())
    assert r.status_code == 413 and turns == []


def test_r5_the_thirty_first_turn_in_a_minute_is_429(client, turns):
    codes = [client.post(TURN, headers=_h(), json=BODY).status_code for _ in range(31)]
    assert codes[:30] == [200] * 30 and codes[30] == 429
    assert len(turns) == 30


def test_r6_the_rate_limit_is_per_token(client, turns, monkeypatch):
    other = SpeakerToken(
        "22222222-2222-2222-2222-222222222222", "Hall", datetime.now(timezone.utc), None
    )
    other_plain = "lspk_" + "b" * 45
    monkeypatch.setattr(
        speaker_tokens,
        "verify",
        lambda p: TOKEN if p == GOOD else other if p == other_plain else None,
    )
    for _ in range(30):
        client.post(TURN, headers=_h(), json=BODY)
    assert client.post(TURN, headers=_h(), json=BODY).status_code == 429
    assert client.post(TURN, headers=_h(other_plain), json=BODY).status_code == 200


def test_r7_the_check_reads_house_availability_without_failing_on_an_error(client, monkeypatch):
    def boom():
        raise RuntimeError("settings unreadable")

    monkeypatch.setattr(route, "house_available", boom)
    r = client.get(CHECK, headers=_h())
    assert r.status_code == 200 and r.json()["house"] is False


def test_a7b_a_token_without_the_speaker_surface_is_refused_too(monkeypatch, turns):
    """The handler checks the surface as well as the token: a member's context never passes."""
    from auth import UserContext
    from fastapi import FastAPI

    app = FastAPI()

    @app.middleware("http")
    async def _wrongly_wired(request, call_next):
        request.state.speaker_token = TOKEN
        request.state.user = UserContext(user_id="member-1", is_authenticated=True, role="user")
        return await call_next(request)

    app.include_router(route.router)
    r = TestClient(app).post(TURN, json=BODY)
    assert r.status_code == 401 and turns == []
