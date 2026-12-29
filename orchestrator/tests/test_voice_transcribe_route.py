# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd

from __future__ import annotations

import concurrent.futures
import logging

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def orch_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """App with sane STT numeric defaults for route tests."""

    monkeypatch.setenv("STT_MAX_AUDIO_BYTES", "26214400")
    monkeypatch.setenv("STT_MAX_DURATION_SEC", "600")

    import main

    with TestClient(main.app) as c:
        yield c


def _pop_stt_adapter() -> None:
    import config as cfg

    for key in list(cfg._instances):
        if str(key).startswith("speech_to_text"):
            cfg._instances.pop(key, None)


def _auth(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    monkeypatch.setenv("AUTH_SECRET", "test-voice-route-secret-do-not-use")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    from auth import mint_access_token

    return {"Authorization": f"Bearer {mint_access_token('u-voice', 'user')}"}


def test_stt_disabled_503(orch_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "none")
    hdr = _auth(monkeypatch)
    r = orch_client.post(
        "/api/v1/voice/transcribe",
        files={"file": ("x.webm", b"abc", "audio/webm")},
        headers=hdr,
    )
    assert r.status_code == 503
    assert r.json()["detail"]["code"] == "stt_disabled"


def test_auth_401(orch_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-voice-401-xx")
    r = orch_client.post(
        "/api/v1/voice/transcribe",
        files={"file": ("x.webm", b"abc", "audio/webm")},
    )
    assert r.status_code == 401


def test_fake_stt_200(orch_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    hdr = _auth(monkeypatch)
    r = orch_client.post(
        "/api/v1/voice/transcribe",
        files={"file": ("x.webm", b"abc", "audio/webm")},
        headers=hdr,
    )
    assert r.status_code == 200
    js = r.json()
    assert js["provider"] == "fake_stt"
    assert js["segments"] == []


def test_oversize_413(orch_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    monkeypatch.setenv("STT_MAX_AUDIO_BYTES", "10")
    hdr = _auth(monkeypatch)
    r = orch_client.post(
        "/api/v1/voice/transcribe",
        files={"file": ("x.webm", b"x" * 20, "audio/webm")},
        headers=hdr,
    )
    assert r.status_code == 413
    assert r.json()["detail"]["code"] == "stt_audio_too_large"


def test_bad_mime_415(orch_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    hdr = _auth(monkeypatch)
    r = orch_client.post(
        "/api/v1/voice/transcribe",
        files={"file": ("x.png", b"abc", "image/png")},
        headers=hdr,
    )
    assert r.status_code == 415
    assert r.json()["detail"]["code"] == "stt_bad_mime"


def test_missing_file_422(orch_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    hdr = _auth(monkeypatch)
    r = orch_client.post("/api/v1/voice/transcribe", data={"language": "en"}, headers=hdr)
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "stt_multipart_invalid"


def test_openapi_has_transcribe_route() -> None:
    """Structured spec from the app — avoids auth middleware on ``GET /openapi.json``."""
    from scripts.dump_openapi import _build_openapi
    from scripts.dump_openapi import _normalise

    spec = _normalise(_build_openapi())
    assert "/api/v1/voice/transcribe" in (spec.get("paths") or {})


def test_admin_diagnostics_speech_to_text(
    orch_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pop_stt_adapter()
    monkeypatch.setenv("AUTH_SECRET", "test-voice-admin-diagnostics")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    from auth import mint_access_token

    hdr = {"Authorization": f"Bearer {mint_access_token('voice-admin', 'admin')}"}
    r = orch_client.get("/api/v1/admin/diagnostics", headers=hdr)
    assert r.status_code == 200
    st = r.json()["speech_to_text"]
    assert st["backend"] == "fake_stt"
    assert isinstance(st["transcribe_available"], bool)
    assert st["endpoint"] == "/api/v1/voice/transcribe"
    assert isinstance(st["max_audio_bytes"], int)


def test_admin_diagnostics_non_admin_403(
    orch_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AUTH_SECRET", "test-voice-admin-diagnostics")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    from auth import mint_access_token

    hdr = {"Authorization": f"Bearer {mint_access_token('bob-nonadmin', 'user')}"}
    r = orch_client.get("/api/v1/admin/diagnostics", headers=hdr)
    assert r.status_code == 403


def test_processing_error_503(orch_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    hdr = _auth(monkeypatch)

    import config as cfg

    class Bad:
        def ping(self) -> bool:
            return True

        def transcribe(self, *_a, **_k):
            raise RuntimeError("boom")

    _pop_stt_adapter()
    cfg._instances["speech_to_text:fake_stt"] = Bad()
    r = orch_client.post(
        "/api/v1/voice/transcribe",
        files={"file": ("x.webm", b"abc", "audio/webm")},
        headers=hdr,
    )
    assert r.status_code == 503
    assert r.json()["detail"]["code"] == "stt_processing_error"


def test_concurrent_two_posts(orch_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    hdr = _auth(monkeypatch)

    def one() -> int:
        rr = orch_client.post(
            "/api/v1/voice/transcribe",
            files={"file": ("x.webm", b"z", "audio/webm")},
            headers=hdr,
        )
        return rr.status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(lambda _: one(), range(2)))
    assert codes == [200, 200]


def test_no_full_transcript_in_default_logs(
    orch_client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    hdr = _auth(monkeypatch)
    monkeypatch.setenv("FAKE_STT_OUTPUT", "SECRET_LONG_TRANSCRIPT_PAYLOAD_XXXX")
    caplog.set_level(logging.INFO)
    r = orch_client.post(
        "/api/v1/voice/transcribe",
        files={"file": ("x.webm", b"abc", "audio/webm")},
        headers=hdr,
    )
    assert r.status_code == 200
    joined = " ".join(rec.getMessage() for rec in caplog.records)
    assert "SECRET_LONG_TRANSCRIPT_PAYLOAD_XXXX" not in joined


async def test_transcribe_calls_run_in_threadpool(
    orch_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    hits: dict[str, int] = {}

    async def _rtp(fn, *a, **kw):
        hits["calls"] = hits.get("calls", 0) + 1
        return fn(*a, **kw)

    import routes.api_v1.voice as vmod

    monkeypatch.setattr(vmod, "run_in_threadpool", _rtp)
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    hdr = _auth(monkeypatch)
    r = orch_client.post(
        "/api/v1/voice/transcribe",
        files={"file": ("x.webm", b"z", "audio/webm")},
        headers=hdr,
    )
    assert r.status_code == 200
    assert hits.get("calls") == 1


def test_whisper_sidecar_200_via_injected_adapter(
    orch_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "whisper_sidecar")
    monkeypatch.setenv("STT_SIDECAR_URL", "http://lumogis-stt:8080")
    monkeypatch.delenv("STT_SIDECAR_ALLOW_REMOTE", raising=False)

    from models.api_v1 import TranscriptionResult

    import config as cfg

    class Good:
        def ping(self) -> bool:
            return True

        def transcribe(self, *_a, **_k) -> TranscriptionResult:
            return TranscriptionResult(text="svc", provider="whisper_sidecar", model="m")

    cfg._instances["speech_to_text:whisper_sidecar"] = Good()
    hdr = _auth(monkeypatch)
    r = orch_client.post(
        "/api/v1/voice/transcribe",
        files={"file": ("x.webm", b"z", "audio/webm")},
        headers=hdr,
    )
    assert r.status_code == 200
    js = r.json()
    assert js["provider"] == "whisper_sidecar"
    assert js["text"] == "svc"


def test_whisper_diag_backend(monkeypatch: pytest.MonkeyPatch, orch_client: TestClient) -> None:
    _pop_stt_adapter()
    monkeypatch.setenv("AUTH_SECRET", "test-whisper-admin")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("STT_BACKEND", "whisper_sidecar")
    monkeypatch.setenv("STT_SIDECAR_URL", "http://lumogis-stt:8080")

    import config as cfg

    class Stub:
        def ping(self) -> bool:
            return True

        def transcribe(self, *_a, **_k):  # pragma: no cover - never called
            raise AssertionError()

    cfg._instances["speech_to_text:whisper_sidecar"] = Stub()
    from auth import mint_access_token

    hdr = {"Authorization": f"Bearer {mint_access_token('admin-w', 'admin')}"}
    r = orch_client.get("/api/v1/admin/diagnostics", headers=hdr)
    assert r.status_code == 200
    st = r.json()["speech_to_text"]
    assert st["backend"] == "whisper_sidecar"
    assert st["transcribe_available"] is True
    # a sidecar adapter that does not manage models: nothing to wait for (LUM-995)
    assert st["model_state"] == "not_applicable"
    assert st["model"]


# ── LUM-995: new 503 codes through the route; diagnostics model fields ────────


def _install_engine(error=None, ping=True) -> None:
    import config as cfg

    class Engine:
        def ping(self) -> bool:
            return ping

        def transcribe(self, *_a, **_k):
            raise error

    _pop_stt_adapter()
    cfg._instances["speech_to_text:fake_stt"] = Engine()


@pytest.mark.parametrize(
    "error, ping, code",
    [
        ("missing", True, "stt_model_missing"),
        ("unreachable", True, "stt_unreachable"),
        (None, False, "stt_unreachable"),
    ],
)
def test_voice_route_503_new_codes(
    orch_client: TestClient, monkeypatch: pytest.MonkeyPatch, error, ping, code
) -> None:
    from ports.speech_to_text import SttModelMissing
    from ports.speech_to_text import SttUnreachable

    from services import stt_model_readiness

    monkeypatch.setattr(stt_model_readiness, "note_model_missing", lambda: None)
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    hdr = _auth(monkeypatch)
    exc = {"missing": SttModelMissing("x"), "unreachable": SttUnreachable("x"), None: None}[error]
    _install_engine(exc, ping)
    r = orch_client.post(
        "/api/v1/voice/transcribe",
        files={"file": ("x.webm", b"abc", "audio/webm")},
        headers=hdr,
    )
    assert r.status_code == 503
    assert r.json()["detail"]["code"] == code


def test_whisper_diag_installer_states(
    monkeypatch: pytest.MonkeyPatch, orch_client: TestClient
) -> None:
    _pop_stt_adapter()
    monkeypatch.setenv("AUTH_SECRET", "test-whisper-admin-states")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("STT_BACKEND", "whisper_sidecar")
    monkeypatch.setenv("STT_SIDECAR_URL", "http://lumogis-stt:8080")
    monkeypatch.setenv("STT_MODEL", "Systran/faster-whisper-base.en")

    import config as cfg
    from services import stt_model_readiness

    class Installer:
        def ping(self) -> bool:
            return True

        def model_installed(self, model: str) -> bool:  # pragma: no cover
            raise AssertionError("diagnostics must not check or install")

        def install_model(self, model: str) -> None:  # pragma: no cover
            raise AssertionError("diagnostics must not check or install")

        def transcribe(self, *_a, **_k):  # pragma: no cover
            raise AssertionError()

    cfg._instances["speech_to_text:whisper_sidecar"] = Installer()
    from auth import mint_access_token

    hdr = {"Authorization": f"Bearer {mint_access_token('admin-s', 'admin')}"}
    for state, available in [
        ("installing", False),
        ("failed", False),
        ("unknown_model", False),
        ("ready", True),
    ]:
        monkeypatch.setattr(stt_model_readiness, "state", lambda s=state: s)
        st = orch_client.get("/api/v1/admin/diagnostics", headers=hdr).json()["speech_to_text"]
        assert st["model"] == "Systran/faster-whisper-base.en"
        assert st["model_state"] == state
        assert st["transcribe_available"] is available, state


# ── LUM-1216: Home Assistant's speech recognition ────────────────────────────


def _speaking_house(monkeypatch: pytest.MonkeyPatch, fail=None):
    """A switched-on house with one local engine, and our own engine counting its calls."""
    import io
    import wave

    import httpx
    from models.api_v1 import TranscriptionResult
    from services.house import connection
    from services.house import registry
    from services.house import speech

    import config as cfg
    from tests import _house_fakes as fakes

    ha = fakes.FakeHA(fail=fail)
    ha.stt["stt.faster_whisper"] = {"text": "from the house", "result": "success"}
    fakes.connect(monkeypatch, ha=ha)
    pipelines = [{"id": "p", "name": "n", "stt_engine": "stt.faster_whisper", "stt_language": "en"}]
    monkeypatch.setattr(registry, "load_assistants", lambda conn, *, deadline: (pipelines, "p"))
    monkeypatch.setattr(
        registry,
        "load",
        lambda conn, deadline=None: registry.Registry(
            "full", entity_platform={"stt.faster_whisper": "wyoming"}
        ),
    )
    monkeypatch.setattr(speech, "default_transport", httpx.MockTransport(ha))
    monkeypatch.setattr(connection, "speech_enabled", lambda: True)
    monkeypatch.delenv("STT_LANGUAGE", raising=False)
    connection.clear_cache()

    own: list[str] = []

    class Own:
        def ping(self) -> bool:
            return True

        def transcribe(self, *_a, **_k) -> TranscriptionResult:
            own.append("called")
            return TranscriptionResult(text="from here", provider="fake_stt")

    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    _pop_stt_adapter()
    cfg._instances["speech_to_text:fake_stt"] = Own()

    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 8000)
    return ha, own, out.getvalue()


@pytest.mark.parametrize(
    "fail, provider", [(None, "home_assistant"), ({"/api/stt/": 500}, "fake_stt")]
)
def test_transcribe_asks_the_house_and_falls_back_in_the_same_request(
    orch_client: TestClient, monkeypatch: pytest.MonkeyPatch, fail, provider
) -> None:
    ha, own, audio = _speaking_house(monkeypatch, fail)
    r = orch_client.post(
        "/api/v1/voice/transcribe",
        files={"file": ("x.wav", audio, "audio/wav")},
        headers=_auth(monkeypatch),
    )
    assert r.status_code == 200, r.text
    assert r.json()["provider"] == provider
    assert len(ha.posts) == 1
    assert own == ([] if fail is None else ["called"])


def test_a_voice_note_never_asks_the_house(monkeypatch: pytest.MonkeyPatch) -> None:
    import ast
    import inspect

    from services.speech_to_text import transcribe_blob

    from services import captures

    calls = [
        n
        for n in ast.walk(ast.parse(inspect.getsource(captures)))
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "transcribe_blob"
    ]
    assert calls and all("house" not in {k.arg for k in n.keywords} for n in calls)
    ha, own, audio = _speaking_house(monkeypatch)
    result = transcribe_blob(audio, mime_type="audio/wav", language=None, user_id="u")
    assert result.provider == "fake_stt" and own == ["called"]
    assert ha.requests == []
