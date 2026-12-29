# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Text-to-speech: config, port, adapter, service, diagnostics, boot (LUM-1042)."""

from __future__ import annotations

import logging
import threading
import time
from unittest.mock import MagicMock

import adapters.speaches_models as speaches_models
import httpx
import pytest
from adapters import speaches_tts
from adapters.fake_tts import FakeTextToSpeechAdapter
from adapters.speaches_tts import SpeachesTextToSpeechAdapter
from adapters.whisper_sidecar_stt import WhisperSidecarSpeechToTextAdapter
from ports.speech_to_text import SpeechModelInstaller
from ports.speech_to_text import SttUnreachable
from ports.text_to_speech import SpokenAudio
from ports.text_to_speech import TtsModelMissing
from ports.text_to_speech import TtsUnreachable

import config
from services import stt_model_readiness as rd
from services import text_to_speech as svc

_TTS_ENV = (
    "TTS_BACKEND",
    "TTS_SIDECAR_URL",
    "TTS_MODEL",
    "TTS_VOICE",
    "TTS_MAX_CHARS",
    "TTS_TIMEOUT_SEC",
    "STT_SIDECAR_URL",
    "STT_SIDECAR_ALLOW_REMOTE",
    "STT_SIDECAR_API_KEY",
    "STT_BACKEND",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch):
    for var in _TTS_ENV:
        monkeypatch.delenv(var, raising=False)
    for key in list(config._instances):
        if str(key).startswith("text_to_speech"):
            config._instances.pop(key, None)
    speaches_tts._rejected_logged.clear()
    config._reset_for_tests()
    rd._reset_for_tests()
    yield
    for key in list(config._instances):
        if str(key).startswith("text_to_speech"):
            config._instances.pop(key, None)
    rd._reset_for_tests()


class _ListHandler(logging.Handler):
    """Collects records straight from a logger (the app's start-up replaces root handlers)."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture
def app_logs():
    handler = _ListHandler()
    names = ("config", "services.stt_model_readiness", "services.text_to_speech", "main")
    loggers = [logging.getLogger(n) for n in names]
    for lg in loggers:
        lg.addHandler(handler)
        lg.setLevel(logging.DEBUG)
    yield handler
    for lg in loggers:
        lg.removeHandler(handler)


# ── config ────────────────────────────────────────────────────────────────


def test_tts_backend_default_is_none() -> None:
    assert config.get_tts_backend() == "none"
    assert config.get_text_to_speech() is None


def test_tts_backend_exact_case(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TTS_BACKEND", "Speaches")
    with pytest.raises(RuntimeError):
        config.get_tts_backend()
    monkeypatch.setenv("TTS_BACKEND", "fake_tts")
    assert config.get_tts_backend() == "fake_tts"
    monkeypatch.setenv("TTS_BACKEND", "speaches")
    assert config.get_tts_backend() == "speaches"


def test_tts_url_defaults_to_stt_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STT_SIDECAR_URL", "http://lumogis-stt:8000")
    assert config.get_tts_sidecar_base_url() == "http://lumogis-stt:8000"


def test_tts_url_rejects_public_host_even_with_stt_allow_remote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TTS_BACKEND", "speaches")
    monkeypatch.setenv("TTS_SIDECAR_URL", "https://api.openai.com")
    monkeypatch.setenv("STT_SIDECAR_ALLOW_REMOTE", "true")
    with pytest.raises(RuntimeError):
        config.get_text_to_speech()
    assert "text_to_speech:speaches" not in config._instances


@pytest.mark.parametrize(
    "bad",
    [
        "http://user:pw@lumogis-stt:8000",
        "http://lumogis-stt:8000/v1",
        "http://lumogis-stt:8000?x=1",
        "ftp://lumogis-stt",
        "http://lumogis-stt:8000#frag",
    ],
)
def test_tts_url_rejects_credentials_path_query(monkeypatch: pytest.MonkeyPatch, bad: str) -> None:
    monkeypatch.setenv("TTS_SIDECAR_URL", bad)
    with pytest.raises(RuntimeError) as ei:
        config.get_tts_sidecar_base_url()
    assert config.tts_config_error_env(ei.value) == "TTS_SIDECAR_URL"
    assert "pw" not in str(ei.value)


def test_error_env_skips_a_leading_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STT_SIDECAR_HEALTH_PATH", "nope")
    with pytest.raises(RuntimeError) as ei:
        config.get_stt_sidecar_health_path()
    assert config.tts_config_error_env(ei.value) == "STT_SIDECAR_HEALTH_PATH"
    assert config.tts_config_error_env(RuntimeError("TTS_VOICE: invalid")) == "TTS_VOICE"


def test_tts_voice_rejects_bad_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TTS_VOICE", "a b")
    with pytest.raises(RuntimeError):
        config.get_tts_voice()
    monkeypatch.setenv("TTS_VOICE", "af_heart")
    assert config.get_tts_voice() == "af_heart"


def test_tts_max_chars_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TTS_MAX_CHARS", "99999")
    assert config.get_tts_max_chars() == 4000
    monkeypatch.setenv("TTS_MAX_CHARS", "0")
    with pytest.raises(RuntimeError):
        config.get_tts_max_chars()


def test_tts_url_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TTS_BACKEND", "speaches")
    with pytest.raises(RuntimeError) as ei:
        config.get_text_to_speech()
    assert "TTS_SIDECAR_URL" in str(ei.value)


def test_tts_url_refuses_remote_stt_fallback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("STT_SIDECAR_URL", "https://stt.example.com")
    monkeypatch.setenv("STT_SIDECAR_ALLOW_REMOTE", "true")
    assert config.normalize_stt_sidecar_base_url("https://stt.example.com")
    with pytest.raises(RuntimeError) as ei:
        config.get_tts_sidecar_base_url()
    assert "TTS_SIDECAR_URL" in str(ei.value)
    assert "remote hosts are not allowed" in str(ei.value)


def test_stt_url_error_log_redacts(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    for bad in ("http://user:s3cret@lumogis-stt:8000", "http://lumogis-stt:8000?x=1"):
        with pytest.raises(RuntimeError):
            config.normalize_stt_sidecar_base_url(bad)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "STT_SIDECAR_URL" in text
    assert "s3cret" not in text and "user" not in text and "x=1" not in text


# ── adapter ───────────────────────────────────────────────────────────────


class _FakeResponse:
    def __init__(self, status: int = 200, body: bytes = b"ID3audio", chunk: int = 64 * 1024):
        self.status_code = status
        self._body = body
        self._chunk = chunk
        self.pulled = 0

    def iter_bytes(self):
        for i in range(0, len(self._body), self._chunk):
            part = self._body[i : i + self._chunk]
            self.pulled += len(part)
            yield part


def _client(monkeypatch: pytest.MonkeyPatch, resp=None, *, stream_exc=None, get_resp=None):
    inst = MagicMock()
    stream_ctx = MagicMock()
    if stream_exc is not None:
        inst.stream.side_effect = stream_exc
    else:
        stream_ctx.__enter__.return_value = resp
        stream_ctx.__exit__.return_value = None
        inst.stream.return_value = stream_ctx
    if get_resp is not None:
        inst.get.return_value = get_resp
    ctx = MagicMock()
    ctx.__enter__.return_value = inst
    ctx.__exit__.return_value = None
    ctor = MagicMock(return_value=ctx)
    monkeypatch.setattr(httpx, "Client", ctor)
    return ctor, inst


def _adapter(api_key: str | None = None) -> SpeachesTextToSpeechAdapter:
    return SpeachesTextToSpeechAdapter(
        base_url="http://127.0.0.1:7",
        health_path="/health",
        model="speaches-ai/Kokoro-82M-v1.0-ONNX",
        voice="af_heart",
        timeout_sec=30,
        ping_timeout_sec=2,
        api_key=api_key,
    )


def test_speak_posts_openai_body(monkeypatch: pytest.MonkeyPatch) -> None:
    ctor, inst = _client(monkeypatch, _FakeResponse())
    out = _adapter().speak("Hi.", user_id="u")
    assert out == SpokenAudio(b"ID3audio", speaches_tts._MEDIA_TYPES[speaches_tts._RESPONSE_FORMAT])
    assert ctor.call_args.kwargs == {"follow_redirects": False}
    args, kwargs = inst.stream.call_args
    assert args == ("POST", "http://127.0.0.1:7/v1/audio/speech")
    assert kwargs["json"] == {
        "model": "speaches-ai/Kokoro-82M-v1.0-ONNX",
        "input": "Hi.",
        "voice": "af_heart",
        "response_format": speaches_tts._RESPONSE_FORMAT,
        "speed": 1.0,
    }


def test_speak_asks_the_engine_for_wav(monkeypatch: pytest.MonkeyPatch) -> None:
    _, inst = _client(monkeypatch, _FakeResponse(200, b"RIFFaudio"))
    out = _adapter().speak("Hi.", user_id="u", audio_format="wav")
    assert out == SpokenAudio(b"RIFFaudio", "audio/wav")
    asked = inst.stream.call_args.kwargs["json"]
    assert (asked["response_format"], asked["sample_rate"]) == ("wav", 24000)


def test_speak_bearer_when_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _, inst = _client(monkeypatch, _FakeResponse())
    _adapter("k").speak("Hi.", user_id="u")
    assert inst.stream.call_args.kwargs["headers"] == {"Authorization": "Bearer k"}


def test_speak_404_marker_is_model_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    body = b'{"detail":"Model \'x\' is not installed locally. You can download it"}'
    _client(monkeypatch, _FakeResponse(404, body))
    with pytest.raises(TtsModelMissing):
        _adapter().speak("Hi.", user_id="u")


def test_speak_404_other_is_value_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _client(monkeypatch, _FakeResponse(404, b'{"detail":"Not Found"}'))
    with pytest.raises(ValueError):
        _adapter().speak("Hi.", user_id="u")


def test_speak_connect_error_is_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    _client(monkeypatch, stream_exc=httpx.ConnectError("refused"))
    with pytest.raises(TtsUnreachable) as ei:
        _adapter().speak("Hi.", user_id="u")
    assert isinstance(ei.value, SttUnreachable)


def test_speak_oversize_body_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _client(monkeypatch, _FakeResponse(200, b"a" * (6 * 1024 * 1024)))
    with pytest.raises(ValueError):
        _adapter().speak("Hi.", user_id="u")


def test_speak_stream_cap_stops_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    resp = _FakeResponse(200, b"a" * (6 * 1024 * 1024), chunk=64 * 1024)
    _client(monkeypatch, resp)
    with pytest.raises(ValueError):
        _adapter().speak("Hi.", user_id="u")
    assert resp.pulled < 6 * 1024 * 1024


def test_speak_no_text_or_key_in_logs(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    secret_text = "my private freezer sentence"
    for status, body in (
        (200, b"audio"),
        (500, secret_text.encode()),
        (404, f"nothing about {secret_text}".encode()),
        (400, f"bad input {secret_text}".encode()),
    ):
        _client(monkeypatch, _FakeResponse(status, body))
        try:
            _adapter("topsecretkey").speak(secret_text, user_id="u")
        except ValueError:
            pass
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert secret_text not in text and "topsecretkey" not in text


def test_speak_rejected_logs_ids_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    for _ in range(2):
        _client(monkeypatch, _FakeResponse(422, b"Voice 'x' is not supported"))
        with pytest.raises(ValueError):
            _adapter().speak("Hi.", user_id="u")
    lines = [r.getMessage() for r in caplog.records if "tts_speak_rejected" in r.getMessage()]
    assert len(lines) == 1
    assert "model=speaches-ai/Kokoro-82M-v1.0-ONNX" in lines[0] and "voice=af_heart" in lines[0]
    assert "not supported" not in lines[0]


def test_speak_does_not_follow_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    ctor, inst = _client(monkeypatch, _FakeResponse(302, b""))
    with pytest.raises(ValueError):
        _adapter().speak("Hi.", user_id="u")
    assert ctor.call_args.kwargs["follow_redirects"] is False
    assert inst.stream.call_count == 1


def test_tts_adapter_is_model_installer() -> None:
    assert isinstance(_adapter(), SpeechModelInstaller)
    assert not isinstance(FakeTextToSpeechAdapter(), SpeechModelInstaller)


def test_speaches_models_shared(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def _fake(self, model: str) -> bool:
        calls.append(type(self).__name__)
        return True

    monkeypatch.setattr(speaches_models.SpeachesModelClient, "model_installed", _fake)
    stt = WhisperSidecarSpeechToTextAdapter(
        base_url="http://127.0.0.1:7",
        health_path="/health",
        transcribe_path="/v1/audio/transcriptions",
        http_timeout_sec=30,
        ping_timeout_sec=2,
        api_key=None,
    )
    assert stt.model_installed("m") and _adapter().model_installed("m")
    assert calls == ["SpeachesModelClient", "SpeachesModelClient"]


# ── service ───────────────────────────────────────────────────────────────


class _Recorder:
    def __init__(self, *, ping: bool = True, exc: Exception | None = None) -> None:
        self.texts: list[str] = []
        self.formats: list[str] = []
        self._ping = ping
        self._exc = exc
        self.speak_calls = 0

    def ping(self) -> bool:
        return self._ping

    def speak(self, text: str, *, user_id: str, audio_format: str = "mp3") -> SpokenAudio:
        self.speak_calls += 1
        self.formats.append(audio_format)
        if self._exc is not None:
            raise self._exc
        self.texts.append(text)
        return SpokenAudio(b"RIFFxx", "audio/wav")


def _wire(monkeypatch: pytest.MonkeyPatch, adapter: _Recorder) -> _Recorder:
    monkeypatch.setenv("TTS_BACKEND", "fake_tts")
    monkeypatch.setitem(config._instances, "text_to_speech:fake_tts", adapter)
    return adapter


def test_service_disabled() -> None:
    with pytest.raises(svc.TtsDisabled) as ei:
        svc.speak_text("Hello", user_id="u")
    assert ei.value.code == "tts_disabled"


def test_service_cleans_control_chars(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = _wire(monkeypatch, _Recorder())
    svc.speak_text("Hi\x00\x1b there", user_id="u")
    assert rec.texts == ["Hi there"]


def test_service_asks_mp3_for_members_and_passes_another_format_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = _wire(monkeypatch, _Recorder())
    svc.speak_text("Hello", user_id="u")
    svc.speak_text("Hello", user_id="u", audio_format="wav")
    assert rec.formats == ["mp3", "wav"]


def test_service_empty_after_clean(monkeypatch: pytest.MonkeyPatch) -> None:
    _wire(monkeypatch, _Recorder())
    with pytest.raises(svc.TtsValidationError) as ei:
        svc.speak_text("\x00 \n", user_id="u")
    assert ei.value.code == "tts_text_empty"


def test_service_too_long(monkeypatch: pytest.MonkeyPatch) -> None:
    _wire(monkeypatch, _Recorder())
    with pytest.raises(svc.TtsValidationError) as ei:
        svc.speak_text("a" * 601, user_id="u")
    assert ei.value.code == "tts_text_too_long"


def test_service_model_missing_notes_readiness(monkeypatch: pytest.MonkeyPatch) -> None:
    _wire(monkeypatch, _Recorder(exc=TtsModelMissing("x")))
    noted: list[int] = []
    monkeypatch.setattr(rd.TTS, "note_model_missing", lambda: noted.append(1))
    with pytest.raises(svc.TtsProcessingError) as ei:
        svc.speak_text("Hello", user_id="u")
    assert ei.value.code == "tts_model_missing" and noted == [1]


def test_service_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    _wire(monkeypatch, _Recorder())
    monkeypatch.setenv("TTS_TIMEOUT_SEC", "1")
    held = threading.Event()
    release = threading.Event()

    def _hold() -> None:
        svc._tts_gate.acquire()
        held.set()
        release.wait(5)
        svc._tts_gate.release()

    t = threading.Thread(target=_hold)
    t.start()
    held.wait(2)
    started = time.monotonic()
    try:
        with pytest.raises(svc.TtsProcessingError) as ei:
            svc.speak_text("Hello", user_id="u")
    finally:
        release.set()
        t.join()
    assert ei.value.code == "tts_busy" and time.monotonic() - started < 3


def test_service_ping_false_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = _wire(monkeypatch, _Recorder(ping=False))
    with pytest.raises(svc.TtsProcessingError) as ei:
        svc.speak_text("Hello", user_id="u")
    assert ei.value.code == "tts_unreachable" and rec.speak_calls == 0


def test_service_other_error_is_processing_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    _wire(monkeypatch, _Recorder(exc=ValueError("echo: secret words")))
    with pytest.raises(svc.TtsProcessingError) as ei:
        svc.speak_text("secret words", user_id="u")
    assert ei.value.code == "tts_processing_error"
    assert "secret words" not in "\n".join(r.getMessage() for r in caplog.records)


# ── diagnostics + boot ────────────────────────────────────────────────────


def test_diagnostics_tts_block_none() -> None:
    from services.admin_diagnostics import _text_to_speech_block

    blk = _text_to_speech_block()
    assert blk.backend == "none" and blk.speak_available is False and blk.model_state is None


def test_diagnostics_tts_block_fake(monkeypatch: pytest.MonkeyPatch) -> None:
    from services.admin_diagnostics import _text_to_speech_block

    monkeypatch.setenv("TTS_BACKEND", "fake_tts")
    blk = _text_to_speech_block()
    assert blk.backend == "fake_tts" and blk.speak_available is True
    assert blk.model == config.TTS_DEFAULT_MODEL and blk.voice == "af_heart"
    boom = MagicMock()
    boom.ping.side_effect = RuntimeError("down")
    monkeypatch.setitem(config._instances, "text_to_speech:fake_tts", boom)
    assert _text_to_speech_block().speak_available is False


def test_diagnostics_tts_model_state_is_readiness_literal() -> None:
    from typing import get_args

    from models.api_v1 import AdminDiagnosticsTextToSpeech

    ann = AdminDiagnosticsTextToSpeech.model_fields["model_state"].annotation
    inner = [a for a in get_args(ann) if a is not type(None)][0]
    assert set(get_args(inner)) == set(get_args(rd.ModelState))


@pytest.mark.parametrize(
    ("env", "var", "leak"),
    [
        ({"TTS_BACKEND": "Speaches"}, "TTS_BACKEND", "Speaches"),
        ({"TTS_BACKEND": "speaches", "TTS_VOICE": "a b"}, "TTS_VOICE", "a b"),
    ],
)
def test_bad_tts_env_does_not_stop_boot(
    monkeypatch: pytest.MonkeyPatch,
    app_logs: _ListHandler,
    env: dict[str, str],
    var: str,
    leak: str,
) -> None:
    from fastapi.testclient import TestClient

    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("TTS_SIDECAR_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("AUTH_SECRET", "test-tts-boot-secret-do-not-use-0123456789")
    import main
    from auth import mint_access_token
    from services.admin_diagnostics import _text_to_speech_block

    with TestClient(main.app) as c:
        monkeypatch.setenv("AUTH_ENABLED", "true")
        hdr = {"Authorization": f"Bearer {mint_access_token('u-tts', 'user')}"}
        for _ in range(3):
            r = c.post("/api/v1/voice/speak", json={"text": "hello there"}, headers=hdr)
            assert r.status_code == 503 and r.json()["detail"]["code"] == "tts_disabled"
            assert c.get("/api/v1/me/shell", headers=hdr).json()["home_voice_available"] is False
            rd._retry_tick()
            assert _text_to_speech_block().speak_available is False
        assert _text_to_speech_block().model_state == "failed"
    errors = [r for r in app_logs.records if "tts_config_invalid" in r.getMessage()]
    assert [r.getMessage() for r in errors] == [f"event=tts_config_invalid env={var}"]
    assert errors[0].levelno == logging.ERROR
    assert leak not in "\n".join(r.getMessage() for r in app_logs.records)


def test_bad_tts_url_logs_name_only(
    monkeypatch: pytest.MonkeyPatch, app_logs: _ListHandler
) -> None:
    from fastapi.testclient import TestClient

    monkeypatch.setenv("TTS_BACKEND", "speaches")
    monkeypatch.setenv("TTS_SIDECAR_URL", "http://user:s3cret@lumogis-stt:8000")
    import main

    with TestClient(main.app):
        for _ in range(5):
            rd._retry_tick()
            assert rd.TTS.state() == "failed"
    text = "\n".join(r.getMessage() for r in app_logs.records)
    assert "s3cret" not in text
    lines = [r.getMessage() for r in app_logs.records if "tts_config_invalid" in r.getMessage()]
    assert lines == ["event=tts_config_invalid env=TTS_SIDECAR_URL"]


def test_stt_bad_backend_still_stops_boot(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    monkeypatch.setenv("STT_BACKEND", "Whisper")
    import main

    with pytest.raises(RuntimeError):
        with TestClient(main.app):
            pass
