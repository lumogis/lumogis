# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``POST /api/v1/house/speak`` through the real app (LUM-1218).

The token store and the speech engine are faked; the gate, the route, the body checks, the rate
limit and the speech service are real.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from datetime import timezone

import pytest
from fastapi.testclient import TestClient
from ports.text_to_speech import SpokenAudio
from ports.text_to_speech import TtsModelMissing
from ports.text_to_speech import TtsUnreachable
from routes.api_v1 import house_conversation as route
from services.speaker import tokens as speaker_tokens
from services.speaker.tokens import SpeakerToken

import config
from services import text_to_speech as tts_service

GOOD = "lspk_" + "a" * 45
TOKEN = SpeakerToken(
    "22222222-2222-2222-2222-222222222222", "Kitchen", datetime.now(timezone.utc), None
)
SPEAK = "/api/v1/house/speak"
SECRET_TEXT = "Anna's hospital letter arrived."


class Engine:
    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.ping_ok = True
        self.exc: Exception | None = None

    def ping(self) -> bool:
        return self.ping_ok

    def speak(self, text, *, user_id, audio_format="mp3"):
        self.calls.append((text, audio_format))
        if self.exc is not None:
            raise self.exc
        return SpokenAudio(b"RIFFsound", "audio/wav" if audio_format == "wav" else "audio/mpeg")


@pytest.fixture
def engine(monkeypatch):
    fake = Engine()
    monkeypatch.setenv("TTS_BACKEND", "fake_tts")
    monkeypatch.setitem(config._instances, "text_to_speech:fake_tts", fake)
    return fake


@pytest.fixture
def client(monkeypatch, engine):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-speaker-voice-secret-do-not-use")
    monkeypatch.setattr(
        speaker_tokens, "verify", lambda presented: TOKEN if presented == GOOD else None
    )
    route._speak_limiter._store.clear()
    import main

    return TestClient(main.app)


def _say(client, body=None, token=GOOD, **kw):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if body is None and "content" not in kw:
        body = {"text": "Hello there.", "language": "en"}
    if body is not None:
        kw["json"] = body
    return client.post(SPEAK, headers=headers, **kw)


def test_the_sound_comes_back_as_wav_and_is_not_to_be_stored(client, engine):
    r = _say(client)
    assert r.status_code == 200
    assert r.content == b"RIFFsound"
    assert r.headers["content-type"] == "audio/wav"
    assert r.headers["cache-control"] == "no-store"
    assert engine.calls == [("Hello there.", "wav")]


@pytest.mark.parametrize("token", [None, "lspk_nope", "lmcp_" + "a" * 45])
def test_no_or_bad_token_is_401(client, engine, token):
    r = _say(client, token=token)
    assert r.status_code == 401 and r.json() == {"error": "speaker_token_required"}
    assert engine.calls == []


def test_a_members_sign_in_is_401(client, engine):
    from auth import mint_access_token

    r = _say(client, token=mint_access_token("member-1", "user"))
    assert r.status_code == 401 and engine.calls == []


def test_the_handler_refuses_without_the_gate(engine):
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(route.router)
    assert TestClient(app).post(SPEAK, json={"text": "Hi."}).status_code == 401
    assert engine.calls == []


def test_the_speaker_token_opens_nothing_else_near_the_path(client):
    for method, path in (
        ("POST", "/api/v1/house/speak/"),
        ("POST", "/api/v1/voice/speak"),
        ("GET", "/api/v1/admin/house"),
    ):
        r = client.request(
            method, path, headers={"Authorization": f"Bearer {GOOD}"}, json={"text": "Hi."}
        )
        assert r.status_code in (401, 404, 405), (path, r.status_code)


def test_a_body_over_the_cap_is_413(client, engine):
    r = _say(client, content=b'{"text": "' + b"a" * route.MAX_BODY_BYTES + b'"}')
    assert r.status_code == 413 and r.json() == {"error": "too_large"}


def test_a_chunked_body_over_the_cap_is_413(client, engine):
    def parts():
        for _ in range(20):
            yield b"a" * 1024

    r = _say(client, content=parts())
    assert r.status_code == 413 and engine.calls == []


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b"[]",
        b"{}",
        b'{"text": ""}',
        b'{"text": "' + b"a" * 201 + b'"}',
        b'{"text": "Hi.", "language": "english please"}',
    ],
)
def test_a_bad_shape_is_422_invalid_request(client, engine, raw):
    r = _say(client, content=raw)
    assert r.status_code == 422 and r.json() == {"error": "invalid_request"}
    assert engine.calls == []


def test_unknown_keys_are_ignored(client, engine):
    assert _say(client, {"text": "Hi.", "speed": 2}).status_code == 200


def test_text_with_nothing_to_say_is_422(client, engine):
    r = _say(client, {"text": " \u0007 "})
    assert r.status_code == 422 and r.json() == {"error": "tts_text_empty"}


def test_text_over_the_voices_limit_is_422(client, engine, monkeypatch):
    monkeypatch.setattr(config, "get_tts_max_chars", lambda: 5)
    r = _say(client, {"text": "Hello there."})
    assert r.status_code == 422 and r.json() == {"error": "tts_text_too_long"}


@pytest.mark.parametrize("language", ["en", "en-GB", "EN_us", None])
def test_the_voices_language_passes(client, engine, language):
    body = {"text": "Hi."} if language is None else {"text": "Hi.", "language": language}
    assert _say(client, body).status_code == 200


@pytest.mark.parametrize("language", ["de", "de-AT", "de_DE"])
def test_a_language_the_voice_does_not_speak_is_422(client, engine, language):
    r = _say(client, {"text": "Hallo.", "language": language})
    assert r.status_code == 422 and r.json() == {"error": "voice_language"}
    assert engine.calls == []


def test_a_voice_whose_name_says_no_language_takes_any(client, engine, monkeypatch):
    monkeypatch.setenv("TTS_VOICE", "my-own-voice")
    assert _say(client, {"text": "Hallo.", "language": "de"}).status_code == 200


@pytest.mark.parametrize(
    ("voice", "language"),
    [("af_heart", "en"), ("bm_george", "en"), ("ef_dora", "es"), ("jf_alpha", "ja")],
)
def test_voice_language_is_the_first_letter(monkeypatch, voice, language):
    monkeypatch.setenv("TTS_VOICE", voice)
    assert tts_service.voice_language() == language


def test_over_120_a_minute_is_429(client, engine):
    codes = {_say(client).status_code for _ in range(120)}
    assert codes == {200}
    r = _say(client)
    assert r.status_code == 429 and r.json() == {"error": "rate_limited"}


def test_speech_off_is_503(client, engine, monkeypatch):
    monkeypatch.setenv("TTS_BACKEND", "none")
    r = _say(client)
    assert r.status_code == 503 and r.json() == {"error": "tts_disabled"}


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (TtsUnreachable("down"), "tts_unreachable"),
        (TtsModelMissing("none"), "tts_model_missing"),
        (ValueError("boom"), "tts_processing_error"),
    ],
)
def test_an_engine_failure_is_503(client, engine, monkeypatch, exc, code):
    from services import stt_model_readiness

    monkeypatch.setattr(stt_model_readiness.TTS, "note_model_missing", lambda: None)
    engine.exc = exc
    r = _say(client)
    assert r.status_code == 503 and r.json() == {"error": code}


def test_an_engine_that_does_not_answer_the_ping_is_503(client, engine):
    engine.ping_ok = False
    r = _say(client)
    assert r.status_code == 503 and r.json() == {"error": "tts_unreachable"}


def test_a_token_store_error_is_503(client, monkeypatch):
    def down(_presented):
        raise speaker_tokens.SpeakerTokenStoreError

    monkeypatch.setattr(speaker_tokens, "verify", down)
    r = _say(client)
    assert r.status_code == 503 and r.json() == {"error": "unavailable"}


def test_a_speaker_waits_only_shortly_for_the_voice(client, engine, monkeypatch):
    assert route._SPEAK_WAIT_SEC == 6.0
    monkeypatch.setattr(route, "_SPEAK_WAIT_SEC", 0.2)
    held, release = threading.Event(), threading.Event()

    def hold():
        with tts_service._tts_gate:
            held.set()
            release.wait(10)

    t = threading.Thread(target=hold)
    t.start()
    held.wait(2)
    started = time.monotonic()
    try:
        r = _say(client)
    finally:
        release.set()
        t.join()
    assert r.status_code == 503 and r.json() == {"error": "tts_busy"}
    assert time.monotonic() - started < 3  # not TTS_TIMEOUT_SEC (30 s)


def test_no_log_holds_the_text(client, engine, caplog):
    caplog.set_level(logging.DEBUG)
    assert _say(client, {"text": SECRET_TEXT, "language": "en"}).status_code == 200
    engine.exc = ValueError(f"echo: {SECRET_TEXT}")
    assert _say(client, {"text": SECRET_TEXT}).status_code == 503
    assert _say(client, {"text": SECRET_TEXT, "language": "de"}).status_code == 422
    assert "hospital" not in caplog.text
