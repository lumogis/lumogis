# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``POST /api/v1/voice/speak`` (LUM-1042)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from ports.text_to_speech import SpokenAudio

import config
from services import text_to_speech as svc


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch):
    import main
    from routes.api_v1 import voice

    voice._speak_limiter.clear()
    for key in list(config._instances):
        if str(key).startswith("text_to_speech"):
            config._instances.pop(key, None)
    with TestClient(main.app) as c:
        yield c
    voice._speak_limiter.clear()


def _auth(monkeypatch: pytest.MonkeyPatch, user: str = "u-speak") -> dict[str, str]:
    monkeypatch.setenv("AUTH_SECRET", "test-voice-speak-secret-do-not-use-0123456789")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    from auth import mint_access_token

    return {"Authorization": f"Bearer {mint_access_token(user, 'user')}"}


URL = "/api/v1/voice/speak"


def test_speak_200_fake(client, monkeypatch) -> None:
    monkeypatch.setenv("TTS_BACKEND", "fake_tts")
    r = client.post(URL, json={"text": "Hello there."}, headers=_auth(monkeypatch))
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/wav"
    assert r.content[:4] == b"RIFF"
    assert r.headers["cache-control"] == "no-store"


def test_speak_401_without_auth(client, monkeypatch) -> None:
    monkeypatch.setenv("TTS_BACKEND", "fake_tts")
    _auth(monkeypatch)
    assert client.post(URL, json={"text": "hi"}).status_code == 401


def test_speak_422_extra_field(client, monkeypatch) -> None:
    monkeypatch.setenv("TTS_BACKEND", "fake_tts")
    r = client.post(URL, json={"text": "x", "voice": "y"}, headers=_auth(monkeypatch))
    assert r.status_code == 422


def test_speak_422_empty(client, monkeypatch) -> None:
    monkeypatch.setenv("TTS_BACKEND", "fake_tts")
    assert client.post(URL, json={"text": ""}, headers=_auth(monkeypatch)).status_code == 422


def test_speak_422_too_long_code(client, monkeypatch) -> None:
    monkeypatch.setenv("TTS_BACKEND", "fake_tts")
    r = client.post(URL, json={"text": "a" * 700}, headers=_auth(monkeypatch))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "tts_text_too_long"


def test_speak_503_disabled(client, monkeypatch) -> None:
    r = client.post(URL, json={"text": "hi there"}, headers=_auth(monkeypatch))
    assert r.status_code == 503 and r.json()["detail"]["code"] == "tts_disabled"


@pytest.mark.parametrize(
    "code", ["tts_unreachable", "tts_model_missing", "tts_busy", "tts_processing_error"]
)
def test_speak_503_codes(client, monkeypatch, code: str) -> None:
    def _boom(text, *, user_id):
        raise svc.TtsProcessingError("nope", code)

    monkeypatch.setattr("routes.api_v1.voice.speak_text", _boom)
    r = client.post(URL, json={"text": "hi there"}, headers=_auth(monkeypatch))
    assert r.status_code == 503 and r.json()["detail"]["code"] == code


def test_speak_429_per_member(client, monkeypatch) -> None:
    monkeypatch.setenv("TTS_BACKEND", "fake_tts")
    a = _auth(monkeypatch, "member-a")
    b = _auth(monkeypatch, "member-b")
    for _ in range(60):
        assert client.post(URL, json={"text": "hi there"}, headers=a).status_code == 200
    r = client.post(URL, json={"text": "hi there"}, headers=a)
    assert r.status_code == 429 and r.json()["detail"]["code"] == "tts_rate_limited"
    assert client.post(URL, json={"text": "hi there"}, headers=b).status_code == 200


def test_speak_openapi_is_audio(client) -> None:
    from main import app

    content = app.openapi()["paths"]["/api/v1/voice/speak"]["post"]["responses"]["200"]["content"]
    assert set(content) == {"audio/mpeg", "audio/wav"}


def test_speak_skips_gate_when_disconnected(client, monkeypatch) -> None:
    from routes.api_v1 import voice

    monkeypatch.setenv("TTS_BACKEND", "fake_tts")
    calls: list[str] = []
    monkeypatch.setattr(voice, "speak_text", lambda *a, **k: calls.append("spoke"))

    async def _gone(self) -> bool:
        return True

    monkeypatch.setattr("starlette.requests.Request.is_disconnected", _gone)
    r = client.post(URL, json={"text": "hi there"}, headers=_auth(monkeypatch))
    assert r.status_code == 499 and calls == []
    # the gate was never taken
    assert svc._tts_gate.acquire(blocking=False)
    svc._tts_gate.release()


def test_speak_audio_body_passes_through(client, monkeypatch) -> None:
    monkeypatch.setattr(
        "routes.api_v1.voice.speak_text",
        lambda text, *, user_id: SpokenAudio(b"ID3abc", "audio/mpeg"),
    )
    r = client.post(URL, json={"text": "hi there"}, headers=_auth(monkeypatch))
    assert r.status_code == 200 and r.content == b"ID3abc"
    assert r.headers["content-type"] == "audio/mpeg"


def test_transcribe_skips_when_disconnected(client, monkeypatch) -> None:
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    spied: list[int] = []
    monkeypatch.setattr("routes.api_v1.voice.transcribe_blob", lambda *a, **k: spied.append(1))

    async def _gone(self) -> bool:
        return True

    monkeypatch.setattr("starlette.requests.Request.is_disconnected", _gone)
    r = client.post(
        "/api/v1/voice/transcribe",
        files={"file": ("x.webm", b"abc", "audio/webm")},
        headers=_auth(monkeypatch),
    )
    assert r.status_code == 499 and spied == []
