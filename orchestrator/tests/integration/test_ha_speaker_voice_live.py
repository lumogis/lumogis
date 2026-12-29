# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Lumogis's voice in a real Home Assistant (LUM-1218).

Live: needs ``scripts/test-env.sh run --with home-assistant`` (``make test-env-home-assistant``).
Home Assistant is the pinned release with Lumogis's own component, a Wyoming voice
(``wyoming-stub``, a 1000 Hz tone) and ``lumogis-stub`` for Core (a 440 Hz tone). Which voice
spoke is told by the tone. Home Assistant's store of finished sound is on, as at home.
"""

from __future__ import annotations

import io
import json
import struct
import time
import uuid
import wave
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from tests.integration.test_ha_component_live import Socket
from tests.integration.test_ha_component_live import owner_ws  # noqa: F401
from tests.integration.test_ha_component_live import stub  # noqa: F401

pytest_plugins = ["tests.integration._ha_fixtures"]

VOICE = "tts.lumogis"
LUMOGIS_HZ, PIPER_HZ = 440, 1000


def _tone(audio: bytes) -> int:
    """The tone of a WAV, from how often it crosses zero: the nearer of the two voices."""
    with wave.open(io.BytesIO(audio)) as wav:
        rate = wav.getframerate()
        raw = wav.readframes(10 * rate)
    samples = struct.unpack(f"<{len(raw) // 2}h", raw[: len(raw) // 2 * 2])
    assert len(samples) > rate // 10, "hardly any sound"
    signs = [s < 0 for s in samples if s]
    crossings = sum(a != b for a, b in zip(signs, signs[1:]))
    hz = crossings * rate / (2 * len(samples))
    nearest = min((LUMOGIS_HZ, PIPER_HZ), key=lambda known: abs(known - hz))
    assert abs(nearest - hz) < 60, f"an unknown tone of {hz:.0f} Hz"
    return nearest


def _say(ha: httpx.Client, message: str, language: str) -> bytes:
    """The sound of one plain message, as `tts.speak` or an assistant gets it."""
    made = ha.post(
        "/api/tts_get_url",
        json={
            "engine_id": VOICE,
            "message": message,
            "language": language,
            "options": {"preferred_format": "wav"},
        },
    )
    assert made.status_code == 200, made.text
    sound = ha.get(made.json()["path"], timeout=30)
    assert sound.status_code == 200, sound.text
    return sound.content


def _spoken(core: httpx.Client) -> list[dict[str, Any]]:
    return core.get("/api/stub/spoken").json()


@pytest.fixture
def message() -> str:
    """A sentence no earlier run has had spoken."""
    return f"The washing machine is done, {uuid.uuid4().hex[:6]}."


def _create_assistant(owner_ws: Socket, engine: str, language: str) -> str:  # noqa: F811
    created = owner_ws.call(
        {
            "type": "assist_pipeline/pipeline/create",
            "name": f"Lumogis voice test, {engine}",
            "language": "en",
            "conversation_engine": "conversation.lumogis",
            "conversation_language": "en",
            "stt_engine": None,
            "stt_language": None,
            "tts_engine": engine,
            "tts_language": language,
            "tts_voice": None,
            "wake_word_entity": None,
            "wake_word_id": None,
        }
    )
    assert created["success"], created
    return created["result"]["id"]


def _delete_assistant(owner_ws: Socket, pipeline_id: str) -> None:  # noqa: F811
    owner_ws.call({"type": "assist_pipeline/pipeline/delete", "pipeline_id": pipeline_id})


@pytest.fixture
def assistant(owner_ws: Socket, ha) -> Iterator[str]:  # noqa: F811
    """An assistant that speaks with Lumogis's voice: the engine can be chosen in one."""
    created = _create_assistant(owner_ws, VOICE, "en")
    yield created
    _delete_assistant(owner_ws, created)


@pytest.fixture
def piper_assistant(owner_ws: Socket, ha) -> Iterator[str]:  # noqa: F811
    """The assistant kept on the Wyoming voice, which makes that voice the other one."""
    created = _create_assistant(owner_ws, "tts.piper", "en_US")
    yield created
    _delete_assistant(owner_ws, created)


def test_an_assistant_speaks_text_in_lumogis_voice(
    owner_ws: Socket,  # noqa: F811
    assistant: str,
    stub,  # noqa: F811
    ha,
    message: str,
):
    owner_ws.n += 1
    owner_ws.ws.send(
        json.dumps(
            {
                "id": owner_ws.n,
                "type": "assist_pipeline/run",
                "start_stage": "tts",
                "end_stage": "tts",
                "input": {"text": message},
                "pipeline": assistant,
            }
        )
    )
    events: dict[str, Any] = {}
    deadline = time.monotonic() + 30
    while "run-end" not in events and time.monotonic() < deadline:
        msg = json.loads(owner_ws.ws.recv(timeout=30))
        assert msg.get("success", True), msg
        if msg.get("type") == "event":
            events[msg["event"]["type"]] = msg["event"].get("data")
            assert msg["event"]["type"] != "error", msg
    sound = ha.get(events["tts-end"]["tts_output"]["url"], timeout=30)
    assert sound.status_code == 200 and len(sound.content) > 1000
    assert _spoken(stub) == [{"text": message, "language": "en"}]


def test_a_plain_message_is_the_lumogis_tone(stub, ha, message: str):  # noqa: F811
    assert _tone(_say(ha, message, "en")) == LUMOGIS_HZ


def test_a_long_answer_reaches_lumogis_in_pieces_and_in_order(stub, ha):  # noqa: F811
    first = f"Here is the first part of the answer, {uuid.uuid4().hex[:6]}."
    text = f"{first} And here is the second part of it. Then comes the third and last part."
    assert _tone(_say(ha, text, "en")) == LUMOGIS_HZ
    sent = [body["text"] for body in _spoken(stub)]
    assert len(sent) > 1 and " ".join(sent) == text


def test_german_is_spoken_by_the_wyoming_voice(stub, ha, piper_assistant: str):  # noqa: F811
    # The stub refuses it as Core does: its voice speaks English only.
    assert _tone(_say(ha, f"Die Wäsche ist fertig, {uuid.uuid4().hex[:6]}.", "de")) == PIPER_HZ
    assert _spoken(stub) == []


def test_a_wyoming_voice_no_assistant_uses_is_never_asked(
    stub,  # noqa: F811
    ha,
    message: str,
):
    german = ha.post(
        "/api/tts_get_url", json={"engine_id": VOICE, "message": message, "language": "de"}
    )
    assert german.status_code >= 400, german.text  # not a language it offers
    stub.post("/api/stub/mute")
    made = ha.post(
        "/api/tts_get_url", json={"engine_id": VOICE, "message": message, "language": "en"}
    )
    try:
        sound = ha.get(made.json()["path"], timeout=30)
        assert sound.status_code != 200 or not sound.content
    except httpx.RemoteProtocolError:  # Home Assistant ends the stream without a sound
        pass


def test_after_an_outage_the_same_sentence_is_in_lumogis_voice_again(
    stub,  # noqa: F811
    ha,
    piper_assistant: str,
    message: str,
):
    stub.post("/api/stub/mute")  # `tts_busy`: no pause, so the next message asks again
    assert _tone(_say(ha, message, "en")) == PIPER_HZ
    stub.post("/api/stub/reset")
    assert _tone(_say(ha, message, "en")) == LUMOGIS_HZ
    # And a clean one is kept by Home Assistant: the same again asks nobody.
    assert _tone(_say(ha, message, "en")) == LUMOGIS_HZ
    assert len(_spoken(stub)) == 1
