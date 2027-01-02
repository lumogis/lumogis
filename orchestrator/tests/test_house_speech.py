# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Talk's recordings through Home Assistant's speech recognition (LUM-1216)."""

from __future__ import annotations

import ast
import io
import logging
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import settings_store
from services.house import connection
from services.house import registry
from services.house import speech
from services.speech_to_text import SttDisabled
from services.speech_to_text import transcribe_blob

import config
from services import outbound_http_url
from tests import _house_fakes as fakes

SAMPLES = b"\x01\x02" * 16000  # one second
TEXT = "turn on the porch light"
LOCAL = "stt.faster_whisper"
REAL_LOAD = registry.load


def wav(samples: bytes = SAMPLES, *, rate=16000, channels=1, width=2) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(samples)
    return out.getvalue()


def pipeline(engine=LOCAL, language="en", pid="p1", name="Kitchen helper"):
    return {"id": pid, "name": name, "stt_engine": engine, "stt_language": language}


class Clock:
    """``time.monotonic`` that a test can push forward."""

    def __init__(self) -> None:
        self.ahead = 0.0

    def monotonic(self) -> float:
        return time.monotonic() + self.ahead


class House:
    """A connected house: the fake behind the client, the lists behind the registry."""

    def __init__(self, monkeypatch) -> None:
        self.ha = fakes.FakeHA()
        self.ha.stt[LOCAL] = {"text": f" {TEXT} ", "result": "success"}
        self.pipelines = [pipeline()]
        self.preferred = "p1"
        self.platforms: dict[str, str] | None = {LOCAL: "wyoming"}
        self.lookups = 0
        self.settings = {connection.SPEECH_KEY: "true"}
        self.clock = Clock()
        monkeypatch.setenv("STT_BACKEND", "fake_stt")
        fakes.connect(monkeypatch, ha=self.ha)
        monkeypatch.setattr(speech, "default_transport", httpx.MockTransport(self.ha))
        monkeypatch.setattr(speech, "time", SimpleNamespace(monotonic=self.clock.monotonic))
        monkeypatch.setattr(settings_store, "get_setting", lambda k, store: self.settings.get(k))
        monkeypatch.setattr(config, "get_metadata_store", lambda: None)
        monkeypatch.setattr(config, "get_stt_language", lambda: None)
        monkeypatch.setattr(registry, "load_assistants", self._assistants)
        monkeypatch.setattr(registry, "load", self._registry)

    def _assistants(self, conn, *, deadline):
        self.lookups += 1
        return None if self.pipelines is None else (self.pipelines, self.preferred)

    def _registry(self, conn, *, deadline=None):
        if self.platforms is None:
            return None
        return registry.Registry("full", entity_platform=self.platforms)

    def hear(self, audio: bytes | None = None, language: str | None = None):
        return speech.transcribe(wav() if audio is None else audio, language=language)


@pytest.fixture
def house(monkeypatch):
    connection.clear_cache()
    yield House(monkeypatch)
    connection.clear_cache()


def test_the_samples_go_to_the_assistants_engine_and_text_comes_back(house):
    result = house.hear()
    (request,) = house.ha.requests
    assert str(request.url) == f"{fakes.HA_URL}/api/stt/{LOCAL}"
    assert request.headers["x-speech-content"] == (
        "format=wav; codec=pcm; sample_rate=16000; bit_rate=16; channel=1; language=en"
    )
    assert request.content == SAMPLES and b"RIFF" not in request.content
    assert result.text == TEXT and result.provider == "home_assistant"
    assert result.model is None and result.language == "en"
    assert result.duration_seconds == 1.0


@pytest.mark.parametrize("stored", [None, "false", "TRUE ", ""])
def test_switched_off_nothing_is_sent(house, stored):
    house.settings = {} if stored is None else {connection.SPEECH_KEY: stored}
    assert house.hear() is None
    assert house.ha.requests == [] and house.lookups == 0


@pytest.mark.parametrize(
    "platforms, state",
    [
        ({LOCAL: "cloud"}, "online_only"),
        ({LOCAL: "some_new_integration"}, "online_only"),
        ({}, "none"),
        (None, "unreadable"),
    ],
)
def test_an_engine_that_is_not_known_to_be_local_gets_nothing(house, platforms, state):
    house.platforms = platforms
    assert house.hear() is None
    assert house.ha.posts == []
    assert speech.status().state == state


def test_unreadable_assistants_are_said_so(house):
    house.pipelines = None
    assert house.hear() is None
    assert speech.status() == speech.SpeechStatus("unreadable")
    assert house.ha.posts == []


def test_a_local_second_assistant_is_used_when_the_preferred_one_is_online(house):
    house.platforms = {"stt.home_assistant_cloud": "cloud", LOCAL: "wyoming"}
    house.pipelines = [
        pipeline("stt.home_assistant_cloud", "en-US", "p1"),
        pipeline(LOCAL, "de", "p2", "Local"),
    ]
    assert house.hear().language == "de"
    assert speech.status() == speech.SpeechStatus("ready", "Local", "de")


def test_the_preferred_assistant_wins_although_it_is_listed_last(house):
    house.platforms["stt.other"] = "wyoming"
    house.pipelines = [pipeline("stt.other", pid="p0"), pipeline(LOCAL, pid="p1")]
    house.hear()
    assert house.ha.posts[0].url.path == f"/api/stt/{LOCAL}"


@pytest.mark.parametrize(
    "engine, state",
    [
        ("stt.speech_to_phrase", "none"),
        (None, "none"),
        ("stt.x/../../api/services", "online_only"),
        ("cloud", "online_only"),
        ("stt.ok\n", "online_only"),
    ],
)
def test_an_engine_that_must_not_be_used_is_skipped(house, engine, state):
    house.platforms = {engine: "wyoming"}
    house.pipelines = [pipeline(engine)]
    assert house.hear() is None
    assert house.ha.requests == []
    assert speech.status().state == state


@pytest.mark.parametrize("language", [None, "", "en\r\nX-Other: 1", "x" * 36])
def test_an_assistant_without_a_usable_language_is_skipped(house, language):
    house.pipelines = [pipeline(language=language)]
    assert house.hear() is None
    assert house.ha.requests == []


@pytest.mark.parametrize("requested, used", [("de", False), ("en-GB", True), ("EN", True)])
def test_another_language_keeps_our_own_model(house, requested, used):
    assert (house.hear(language=requested) is not None) is used
    assert bool(house.ha.posts) is used


@pytest.mark.parametrize("set_, used", [("de", False), ("en-AU", True)])
def test_the_servers_language_counts_too(house, monkeypatch, set_, used):
    monkeypatch.setattr(config, "get_stt_language", lambda: set_)
    assert (house.hear() is not None) is used


@pytest.mark.parametrize(
    "audio",
    [
        b"\x1aE\xdf\xa3webm",
        wav(rate=44100),
        wav(channels=2),
        wav(width=1),
        wav()[:20],
        wav(b""),
        b"",
    ],
    ids=["webm", "44k", "stereo", "8bit", "cut_header", "no_samples", "empty"],
)
def test_only_the_wav_talk_sends_goes_to_the_house(house, audio):
    assert house.hear(audio) is None
    assert house.ha.requests == []


@pytest.mark.parametrize(
    "failure, pauses",
    [
        (httpx.ConnectError("refused"), True),
        (httpx.ConnectTimeout("slow"), True),
        (500, True),
        (401, True),
        (403, True),
        (302, True),
        (400, False),
        (415, False),
    ],
)
def test_a_failed_request_falls_back_and_some_pause(house, failure, pauses):
    house.ha.fail = {"/api/stt/": failure}
    assert house.hear() is None
    assert house.hear() is None
    assert len(house.ha.posts) == (1 if pauses else 2)
    assert speech.status().state == ("paused" if pauses else "ready")


@pytest.mark.parametrize(
    "answer",
    [
        {"text": None, "result": "error"},
        {"text": "x", "result": "error"},
        {"text": 3, "result": "success"},
        {"result": "success"},
        {"text": "x" * (64 * 1024), "result": "success"},
    ],
)
def test_a_bad_answer_falls_back_without_a_pause(house, answer):
    house.ha.stt[LOCAL] = answer
    assert house.hear() is None
    assert house.hear() is None
    assert len(house.ha.posts) == 2


@pytest.mark.parametrize("body", [b"not json", b"[]"])
def test_an_answer_that_is_no_object_falls_back(house, monkeypatch, body):
    monkeypatch.setattr(
        speech,
        "default_transport",
        httpx.MockTransport(lambda r: httpx.Response(200, content=body)),
    )
    assert house.hear() is None


def test_the_pause_ends_after_a_minute_or_on_an_admin_write(house):
    house.ha.fail = {"/api/stt/": 500}
    house.hear()
    house.ha.fail = {}
    house.clock.ahead = 59.0
    assert house.hear() is None
    house.clock.ahead = 61.0
    assert house.hear().text == TEXT
    house.ha.fail = {"/api/stt/": 500}
    house.hear()
    house.ha.fail = {}
    connection.clear_cache()
    assert house.hear().text == TEXT


def test_an_engine_that_is_gone_is_looked_up_again(house):
    house.hear()
    del house.ha.stt[LOCAL]
    assert house.hear() is None
    assert house.lookups == 1
    house.ha.stt[LOCAL] = {"text": "again", "result": "success"}
    assert house.hear().text == "again"
    assert house.lookups == 2


def test_nothing_said_is_an_answer(house):
    house.ha.stt[LOCAL] = {"text": "", "result": "success"}
    assert house.hear().text == ""


def test_only_the_second_read_timeout_in_a_row_pauses(house):
    timeout = {"/api/stt/": httpx.ReadTimeout("slow")}
    house.ha.fail = timeout
    house.hear()
    house.ha.fail = {}
    assert house.hear().text == TEXT  # one timeout: no pause
    house.ha.fail = timeout
    house.hear()
    assert speech.status().state == "ready"  # the success between them counted anew
    house.hear()
    assert speech.status().state == "paused"
    sent = len(house.ha.posts)
    assert house.hear() is None
    assert len(house.ha.posts) == sent


def test_the_lookup_counts_towards_the_ten_seconds(house, monkeypatch):
    def slow(conn, *, deadline):
        house.clock.ahead += 4.0
        return house.pipelines, house.preferred

    monkeypatch.setattr(registry, "load_assistants", slow)
    house.hear()
    assert 5.0 < house.ha.posts[0].extensions["timeout"]["read"] <= 6.0


def test_with_no_time_left_nothing_is_started(house, monkeypatch):
    def slow(conn, *, deadline):
        house.clock.ahead += 9.8
        return house.pipelines, house.preferred

    monkeypatch.setattr(registry, "load_assistants", slow)
    assert house.hear() is None
    assert house.ha.requests == []


def test_an_answer_that_drips_ends_at_the_deadline(house, monkeypatch):
    class Drip(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(50):
                time.sleep(0.05)
                yield b" "

    monkeypatch.setattr(speech, "TOTAL_SEC", 0.8)
    monkeypatch.setattr(
        speech,
        "default_transport",
        httpx.MockTransport(lambda r: httpx.Response(200, stream=Drip())),
    )
    start = time.monotonic()
    assert house.hear() is None
    assert time.monotonic() - start < 2.0


def test_the_engine_is_looked_up_once_until_an_admin_writes(house):
    house.hear()
    house.hear()
    assert house.lookups == 1
    connection.clear_cache()
    house.hear()
    assert house.lookups == 2
    house.clock.ahead = 301.0
    house.hear()
    assert house.lookups == 3


def test_a_lookup_cut_short_by_the_page_is_not_remembered(house, monkeypatch):
    def cut(conn, *, deadline):
        house.clock.ahead += speech.STATUS_SEC
        return None

    monkeypatch.setattr(registry, "load_assistants", cut)
    assert speech.status().state == "unreadable"
    monkeypatch.setattr(registry, "load_assistants", house._assistants)
    assert speech.status().state == "ready"


def test_a_public_address_gets_no_lookup_and_no_recording(house, monkeypatch):
    monkeypatch.setattr(
        connection,
        "load_home_assistant",
        lambda: connection.HomeAssistantConnection("https://ha.example.org", fakes.TOKEN),
    )
    monkeypatch.setattr(outbound_http_url, "_resolved_ips", lambda host: ["93.184.216.34"])
    assert house.hear() is None
    assert speech.status().state == "remote"
    assert speech.status(lookup=False).state == "remote"
    assert house.lookups == 0 and house.ha.requests == []


def test_no_log_line_holds_text_token_address_or_name(house, caplog):
    caplog.set_level(logging.DEBUG, logger="services.house")
    house.hear()
    house.ha.fail = {"/api/stt/": httpx.ConnectError(f"{fakes.HA_URL} {fakes.TOKEN}")}
    house.hear()
    house.hear()
    lines = [r.getMessage() for r in caplog.records if r.name.startswith("services.")]
    joined = "\n".join(lines)
    assert "event=stt_house ms=" in joined and "reason=unreachable" in joined
    assert "reason=paused" in joined
    for secret in (TEXT, fakes.TOKEN, "10.0.0.5", "Kitchen helper"):
        assert secret not in joined


@pytest.mark.parametrize(
    "error, reason",
    [
        (connection.HouseNotConnected("off"), "not_connected"),
        (speech.HouseReadError("invalid_url"), "invalid_address"),
        (speech.HouseReadError("credential_unavailable"), "not_connected"),
        (RuntimeError("db down"), "settings"),
    ],
)
def test_a_connection_that_cannot_be_loaded_falls_back(house, monkeypatch, caplog, error, reason):
    def boom():
        raise error

    monkeypatch.setattr(connection, "load_home_assistant", boom)
    caplog.set_level(logging.DEBUG, logger="services.house.speech")
    assert house.hear() is None
    assert f"reason={reason}" in caplog.text
    assert house.ha.requests == []


def test_a_settings_store_that_is_down_falls_back(house, monkeypatch):
    def down(key, store):
        raise RuntimeError("db down")

    monkeypatch.setattr(settings_store, "get_setting", down)
    assert house.hear() is None


def test_speech_to_text_off_means_no_request_to_the_house(house, monkeypatch):
    monkeypatch.setenv("STT_BACKEND", "none")
    with pytest.raises(SttDisabled):
        transcribe_blob(wav(), mime_type="audio/wav", language=None, user_id="u", house=True)
    assert speech.status().state == "stt_off"
    assert house.lookups == 0 and house.ha.requests == []


def test_the_module_names_no_path_but_speech_to_text():
    """It only asks for text: no service call and no run of a pipeline."""
    source = Path(speech.__file__).read_text()
    strings = [
        n.value
        for n in ast.walk(ast.parse(source))
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
    ]
    assert [s for s in strings if "/api/" in s] == ["/api/stt/"]
    assert "assist_pipeline/run" not in source and "/api/services/" not in source


def test_the_address_is_checked_for_every_recording(house, monkeypatch):
    here = [["10.0.0.5"], ["93.184.216.34"], ["10.0.0.5"]]
    monkeypatch.setattr(outbound_http_url, "_resolved_ips", lambda host: here.pop(0))
    assert house.hear().text == TEXT
    assert house.hear() is None  # the name now leads out of the home: the found engine is no excuse
    assert house.hear() is None and len(here) == 1  # left alone for a minute, not asked again
    house.clock.ahead = speech.PAUSE_SEC + 1
    assert house.hear().text == TEXT
    assert len(house.ha.posts) == 2


def _named_house(monkeypatch, base_url, ips):
    monkeypatch.setattr(
        connection,
        "load_home_assistant",
        lambda: connection.HomeAssistantConnection(base_url, fakes.TOKEN),
    )
    monkeypatch.setattr(outbound_http_url, "_resolved_ips", lambda host: ips)


@pytest.mark.parametrize(
    "ips", [["100.101.102.103"], ["fd7a:115c:a1e0::1"], ["10.0.0.5", "93.184.216.34"], []]
)
def test_the_list_of_hosts_for_models_does_not_open_the_home(house, monkeypatch, ips):
    monkeypatch.setenv("EMAIL_LLM_ALLOWLIST", "ha.tailnet.example")
    _named_house(monkeypatch, "http://ha.tailnet.example:8123", ips)
    assert house.hear() is None
    assert speech.status().state == "remote"
    assert house.lookups == 0 and house.ha.requests == []


def test_the_recording_goes_to_the_address_that_was_checked(house, monkeypatch):
    _named_house(monkeypatch, "https://ha.home.example:8443/ha", ["10.0.0.7"])
    sent = []

    def answer(request):
        sent.append(request)
        return httpx.Response(200, json={"text": TEXT, "result": "success"})

    monkeypatch.setattr(speech, "default_transport", httpx.MockTransport(answer))
    assert house.hear().text == TEXT
    (request,) = sent
    assert str(request.url) == f"https://10.0.0.7:8443/ha/api/stt/{LOCAL}"
    assert request.headers["host"] == "ha.home.example:8443"
    assert request.extensions["sni_hostname"] == "ha.home.example"
    assert request.headers["authorization"] == f"Bearer {fakes.TOKEN}"


@pytest.mark.parametrize(
    "error, tried", [(httpx.ConnectError, 2), (httpx.ConnectTimeout, 2), (httpx.ReadTimeout, 1)]
)
def test_the_next_address_is_tried_only_when_nothing_was_sent(house, monkeypatch, error, tried):
    _named_house(monkeypatch, "http://ha.home.example:8123", ["fd00::5", "10.0.0.5"])
    hosts = []

    def answer(request):
        hosts.append(request.url.host)
        if len(hosts) == 1:
            raise error("no")
        return httpx.Response(200, json={"text": TEXT, "result": "success"})

    monkeypatch.setattr(speech, "default_transport", httpx.MockTransport(answer))
    assert (house.hear() is not None) is (tried == 2)
    assert hosts == ["fd00::5", "10.0.0.5"][:tried]


def test_the_page_says_when_the_servers_language_rules_the_assistant_out(house, monkeypatch):
    monkeypatch.setattr(config, "get_stt_language", lambda: "de")
    assert speech.status() == speech.SpeechStatus("other_language", "Kitchen helper", "en")
    monkeypatch.setattr(config, "get_stt_language", lambda: "en-AU")
    assert speech.status().state == "ready"


def test_a_new_engine_is_not_hidden_by_the_kept_lists(house, monkeypatch):
    """With the real keeping of the lists, which outlasts the minute."""
    monkeypatch.setattr(registry, "load", REAL_LOAD)
    read = []

    def fetch(conn, stop):
        read.append(1)
        return registry.Registry("full", entity_platform=dict(house.platforms))

    monkeypatch.setattr(registry, "_fetch", fetch)
    house.platforms = {}
    assert speech.status().state == "none"
    house.platforms = {LOCAL: "wyoming"}
    house.clock.ahead = speech.NO_ENGINE_TTL_SEC + 1
    assert speech.status().state == "ready"
    assert len(read) == 2


def test_a_new_preferred_engine_is_found_although_an_older_one_serves(house, monkeypatch):
    forgotten = []
    monkeypatch.setattr(registry, "forget", lambda conn: forgotten.append(1))
    house.pipelines = [pipeline("stt.new", pid="p1"), pipeline(LOCAL, pid="p2", name="Old")]
    assert speech.status() == speech.SpeechStatus("ready", "Old", "en")
    assert forgotten == [1]


def test_an_engine_added_later_is_found_within_a_minute(house):
    house.platforms = {}
    assert speech.status().state == "none"
    house.platforms = {LOCAL: "wyoming"}
    assert speech.status().state == "none"
    house.clock.ahead = speech.NO_ENGINE_TTL_SEC + 1
    assert speech.status().state == "ready"


def test_an_address_that_cannot_be_used_is_left_alone_for_a_minute(house, monkeypatch):
    asked = []

    def unusable():
        asked.append(1)
        raise connection.HouseReadError("invalid_url")

    monkeypatch.setattr(connection, "load_home_assistant", unusable)
    assert house.hear() is None and house.hear() is None
    assert len(asked) == 1
    house.clock.ahead = speech.PAUSE_SEC + 1
    house.hear()
    assert len(asked) == 2


def test_a_proxy_setting_does_not_get_the_recording(house, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example:3128")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.example:3128")
    monkeypatch.setattr(speech, "default_transport", None)
    built = []
    real = speech.ha_http_client

    def client(conn, **kw):
        built.append(real(conn, **kw))
        raise httpx.ConnectError("not in a test")

    monkeypatch.setattr(speech, "ha_http_client", client)
    assert house.hear() is None
    (c,) = built
    assert not c._mounts  # httpx's routes to a proxy


def test_a_dictate_recording_warns_nobody(house, caplog):
    with caplog.at_level(logging.INFO):
        assert house.hear(b"\x1a\x45\xdf\xa3webm") is None
    assert caplog.records == []
