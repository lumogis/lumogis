# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1018 — an instruction changes the answer, end to end through Core (C11, C12).

The real app, the real auth, the real ``/api/v1/me/instructions`` route, the real
``/api/v1/chat/completions`` route and the real ``loop.ask``; only the model is fake. It
answers "One sentence." when its system text holds the member's instruction and three
sentences otherwise, so the answer differs only if Core put the text into the system
string for that member and for nobody else. (A Playwright version would have to stub the
chat endpoint, and the instructions are added by Core, not sent by the browser, so it
would only re-check its own stub.)
"""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient
from tests.test_two_user_isolation import _booted_client
from tests.test_two_user_isolation import _create_user
from tests.test_two_user_isolation import _IsolationStore
from tests.test_two_user_isolation import _login

import config
from services import auth_sessions as _asn

_INSTRUCTION = "Always answer in one sentence."
_MARKER = "MARKER-3e9a-private-note-about-me"


class _Store(_IsolationStore):
    """The isolation store plus the ``member_instructions`` statements."""

    def __init__(self):
        super().__init__()
        self.member_rows: dict[str, dict] = {}

    def execute(self, query, params=None):
        q = " ".join(query.split()).lower()
        if q.startswith("insert into member_instructions"):
            uid, about, style, enabled = params[:4]
            self.member_rows[uid] = {
                "about_you": about or "",
                "answer_style": style or "",
                "enabled": enabled is not False,
                "updated_at": None,
            }
            return
        super().execute(query, params)

    def fetch_one(self, query, params=None):
        q = " ".join(query.split()).lower()
        if "from member_instructions" in q:
            row = self.member_rows.get(params[0])
            return dict(row) if row else None
        return super().fetch_one(query, params)


class _StyleProvider:
    """Answers by what the system text says."""

    def __init__(self):
        self.systems: list[str] = []

    def chat(self, messages, tools=None, system=None, max_tokens=4096, **_kw):
        from models.llm import LLMResponse

        self.systems.append(system or "")
        text = "One sentence." if _INSTRUCTION in (system or "") else "First. Second. Third."
        return LLMResponse(text=text, stop_reason="stop")


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "member-instructions-access-secret")
    monkeypatch.setenv("LUMOGIS_JWT_REFRESH_SECRET", "member-instructions-refresh-secret")
    monkeypatch.setenv("ACCESS_TOKEN_TTL_SECONDS", "900")
    monkeypatch.setenv("REFRESH_TOKEN_TTL_SECONDS", "3600")
    monkeypatch.setenv("LUMOGIS_REFRESH_COOKIE_SECURE", "false")
    _asn.invalidate_instance_salt_cache_for_tests()
    store = _Store()
    config._instances["metadata_store"] = store
    provider = _StyleProvider()
    monkeypatch.setattr(config, "get_llm_provider", lambda *a, **kw: provider)
    monkeypatch.setattr(config, "is_model_enabled", lambda *a, **kw: True)
    monkeypatch.setattr(config, "get_model_config", lambda *a, **kw: {"tools": False})
    monkeypatch.setattr(config, "is_local_model", lambda *a, **kw: True)
    monkeypatch.setattr(config, "get_all_models_config", lambda: {"style-model": {}})
    yield store, provider
    config._instances.pop("metadata_store", None)
    _asn.invalidate_instance_salt_cache_for_tests()
    from routes.auth import _reset_rate_limit_for_tests

    _reset_rate_limit_for_tests()


def _chat(client: TestClient, token: str) -> str:
    r = client.post(
        "/api/v1/chat/completions",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "model": "style-model",
            "stream": False,
            "messages": [{"role": "user", "content": "Tell me about the weather."}],
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["message"]["content"]


def test_c11_instructions_change_the_answer(env):
    _create_user("alice@home.lan", "admin")
    _create_user("bob@home.lan", "user")
    with _booted_client() as client:
        alice = _login(client, "alice@home.lan")
        bob = _login(client, "bob@home.lan")
        before = _chat(client, alice)
        put = client.put(
            "/api/v1/me/instructions",
            headers={"Authorization": f"Bearer {alice}"},
            json={"about_you": "", "answer_style": _INSTRUCTION, "enabled": True},
        )
        assert put.status_code == 200 and put.json()["active"] is True
        assert _chat(client, alice) == "One sentence."
        assert _chat(client, bob) == "First. Second. Third."  # not Bob's instruction
        # Switch it off: Alice's text is kept but no longer used.
        off = client.put(
            "/api/v1/me/instructions",
            headers={"Authorization": f"Bearer {alice}"},
            json={"about_you": "", "answer_style": _INSTRUCTION, "enabled": False},
        )
        assert off.json()["answer_style"] == _INSTRUCTION
        after = _chat(client, alice)
    assert before == "First. Second. Third."
    assert after == "First. Second. Third."


def test_c12_chat_turn_never_logs_member_text(env, caplog):
    _store, provider = env
    _create_user("alice@home.lan", "admin")
    with _booted_client() as client:
        alice = _login(client, "alice@home.lan")
        client.put(
            "/api/v1/me/instructions",
            headers={"Authorization": f"Bearer {alice}"},
            json={"about_you": _MARKER, "answer_style": _INSTRUCTION, "enabled": True},
        )
        with caplog.at_level(logging.DEBUG):
            assert _chat(client, alice) == "One sentence."
    assert any(_MARKER in s for s in provider.systems), "the text must reach the model"
    assert _MARKER not in caplog.text
