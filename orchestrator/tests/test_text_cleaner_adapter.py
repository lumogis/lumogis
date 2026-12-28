# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LumogisCleaner over httpx.MockTransport, and ``config.get_text_cleaner`` (LUM-1124)."""

from __future__ import annotations

import json
import logging

import httpx
import pytest
from adapters.lumogis_cleaner import LumogisCleaner
from ports.text_cleaner import CleanItem
from ports.text_cleaner import TextCleanerError

import config

TEXT = "Hi Zebulon Quagmire"
ITEM = {"start": 3, "end": 19, "type": "PERSON", "unsure": False}


def _adapter(handler) -> tuple[LumogisCleaner, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    client = httpx.Client(transport=httpx.MockTransport(wrapped))
    return LumogisCleaner("http://lumogis-cleaner:8002/", client=client), seen


def _items(*items, status=200):
    return lambda _r: httpx.Response(status, json={"items": list(items), "language": "en"})


def _code(handler, text=TEXT, **more) -> str:
    adapter, _ = _adapter(handler)
    with pytest.raises(TextCleanerError) as e:
        adapter.find(text, **more)
    return e.value.code


def test_items_and_request():
    adapter, seen = _adapter(_items(ITEM))
    assert adapter.find(TEXT, names=["Zebulon", " "], terms=["Hall"]) == (
        CleanItem(3, 19, "PERSON", False),
    )
    assert str(seen[0].url) == "http://lumogis-cleaner:8002/v1/detect"
    assert json.loads(seen[0].content) == {
        "text": TEXT,
        "language": "auto",
        "names": ["Zebulon"],
        "terms": ["Hall"],
    }


def test_nothing_found_is_empty_only_on_a_200():
    adapter, _ = _adapter(_items())
    assert adapter.find("hello") == ()


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (503, {"code": "busy"}, "busy"),
        (503, {"code": "timeout"}, "timeout"),
        (503, {"code": "loading"}, "unreachable"),
        (503, {"code": "detector_failed"}, "unreachable"),
        (413, {"code": "too_long"}, "too_long"),
        (422, {"code": "invalid"}, "bad_response"),
        (500, {"items": []}, "bad_response"),
        (302, {"items": []}, "bad_response"),
        (404, ["x"], "bad_response"),
        (503, {"code": ["busy"]}, "bad_response"),
    ],
)
def test_refusals(status, body, code):
    headers = {"Location": "http://elsewhere.example/"} if status == 302 else {}
    assert _code(lambda _r: httpx.Response(status, json=body, headers=headers)) == code


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not json",
        b"[]",
        b"{}",
        b'{"items": null}',
        b'{"items": {}}',
        b'{"items": ""}',
        b'{"items": [1]}',
        b'{"items": [{"start": 0}]}',
        b"[" * 100_000,
        *(
            json.dumps({"items": items}).encode()
            for items in (
                [{**ITEM, "start": -1}],
                [{**ITEM, "end": 20}],
                [{**ITEM, "end": 3}],
                [{**ITEM, "start": "3"}],
                [{**ITEM, "start": True}],
                [{**ITEM, "end": 19.0}],
                [{**ITEM, "type": "SOMETHING"}],
                [{**ITEM, "type": ["PERSON"]}],
                [{**ITEM, "unsure": 0}],
                [{**ITEM, "start": 5}, {**ITEM, "end": 4}],
                [ITEM, ITEM],
            )
        ),
        b'{"items": [], "x": "' + b"a" * (4 * 1024 * 1024) + b'"}',
    ],
)
def test_an_answer_that_is_not_as_agreed_is_an_error(body):
    assert _code(lambda _r: httpx.Response(200, content=body)) == "bad_response"


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (httpx.ReadTimeout, "timeout"),
        (httpx.ConnectTimeout, "timeout"),
        (httpx.ConnectError, "unreachable"),
        (httpx.RemoteProtocolError, "unreachable"),
    ],
)
def test_transport_errors(error, code):
    def fail(_r):
        raise error("boom")

    assert _code(fail) == code


def test_limits_are_refused_before_anything_is_sent():
    adapter, seen = _adapter(_items())
    for text, names in (("a" * 20_001, []), ("a", ["b"] * 5_001), ("a", ["b" * 101])):
        with pytest.raises(TextCleanerError) as e:
            adapter.find(text, names=names)
        assert e.value.code == "too_long"
    with pytest.raises(TextCleanerError) as e:
        adapter.find("half an emoji \ud83d")
    assert e.value.code == "bad_response"
    assert seen == []


def test_text_and_names_are_never_logged(caplog):
    caplog.set_level(logging.DEBUG)

    def fail(request):
        raise httpx.ConnectError(request.content.decode())

    for handler in (_items(ITEM), _items(status=500), fail):
        adapter, _ = _adapter(handler)
        try:
            adapter.find(TEXT, names=["Zebulon Quagmire"])
        except TextCleanerError as exc:
            assert "Zebulon" not in repr(exc)
            assert exc.__context__ is None or exc.__suppress_context__
    assert "text cleaner: unreachable" in caplog.text
    assert "Zebulon" not in caplog.text


def test_default_client_ignores_proxies_and_redirects(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example:3128")
    client = LumogisCleaner("http://lumogis-cleaner:8002")._client
    assert client.follow_redirects is False
    assert client.trust_env is False


@pytest.mark.parametrize(
    ("status", "body", "health"),
    [
        (200, {"status": "ok"}, "ok"),
        (503, {"status": "loading"}, "loading"),
        (503, {"status": "failed"}, "down"),
        (500, {"status": "ok"}, "down"),
        (200, [], "down"),
    ],
)
def test_health(status, body, health):
    adapter, _ = _adapter(lambda _r: httpx.Response(status, json=body))
    assert adapter.health() == health


def test_health_is_cached_longer_when_ok(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr("adapters.lumogis_cleaner.time.monotonic", lambda: clock[0])
    answers = [{"status": "loading"}, {"status": "ok"}, {"status": "failed"}]
    adapter, seen = _adapter(lambda _r: httpx.Response(200, json=answers[len(seen) - 1]))
    assert [adapter.health(), adapter.health()] == ["loading", "loading"]
    clock[0] += 4
    assert adapter.health() == "ok"
    clock[0] += 20
    assert adapter.health() == "ok" and len(seen) == 2


def test_get_text_cleaner(monkeypatch):
    url = "http://lumogis-cleaner:8002"
    monkeypatch.delenv("TEXT_CLEANER_URL", raising=False)
    assert config.get_text_cleaner() is None
    monkeypatch.setenv("TEXT_CLEANER_URL", url)
    # An old env file may still set the removed flag; it changes nothing.
    monkeypatch.setenv("LUMOGIS_FF_CLEANED_ONLINE_AI", "false")
    cleaner = config.get_text_cleaner()
    assert isinstance(cleaner, LumogisCleaner) and config.get_text_cleaner() is cleaner
    for bad in ("", "  ", "file:///etc/passwd"):
        monkeypatch.setenv("TEXT_CLEANER_URL", bad)
        assert config.get_text_cleaner() is None


def test_an_empty_text_holds_nothing_and_is_not_sent():
    adapter, seen = _adapter(lambda _r: httpx.Response(500))
    assert adapter.find("") == ()
    assert seen == []
