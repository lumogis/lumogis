# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""SearxngWebSearch over httpx.MockTransport (LUM-56)."""

from __future__ import annotations

import json
import logging
from urllib.parse import parse_qs

import httpx
import pytest
from adapters.searxng_web_search import SearxngWebSearch
from ports.web_search import WebSearchError


def _adapter(handler) -> tuple[SearxngWebSearch, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    client = httpx.Client(transport=httpx.MockTransport(wrapped), follow_redirects=False)
    return SearxngWebSearch("http://searxng:8080", client=client), seen


def _json(payload: dict, status: int = 200):
    return lambda _req: httpx.Response(status, json=payload)


def _result(i: int, **over) -> dict:
    base = {
        "url": f"https://example.org/{i}",
        "title": f"<b>Title</b> {i}",
        "content": f"Snippet <i>{i}</i><br>second line",
        "engines": ["brave"],
    }
    base.update(over)
    return base


def test_parses_results_and_caps_fields():
    long = "x" * 900
    payload = {"results": [_result(i, title=long, content=long) for i in range(10)]}
    adapter, _ = _adapter(_json(payload))
    res = adapter.search("q", max_results=6)
    assert len(res.hits) == 6
    assert all(len(h.title) <= 200 and len(h.snippet) <= 300 for h in res.hits)
    assert res.hits[0].engines == ("brave",)
    adapter2, _ = _adapter(_json({"results": [_result(1)]}))
    hit = adapter2.search("q", max_results=3).hits[0]
    assert "<" not in hit.title and "<" not in hit.snippet
    assert "\n" not in hit.snippet


def test_sends_expected_params():
    adapter, seen = _adapter(_json({"results": []}))
    adapter.search("full moon december", max_results=3)
    req = seen[0]
    assert req.method == "POST"
    assert req.url.path == "/search"
    assert req.url.query == b""
    form = parse_qs(req.content.decode())
    assert form["q"] == ["full moon december"]
    assert form["format"] == ["json"]
    assert form["safesearch"] == ["1"]
    assert "language" not in form


def test_drops_overlong_urls():
    ok = "https://e.org/" + "a" * (2048 - len("https://e.org/"))
    too_long = ok + "b"
    assert len(ok) == 2048 and len(too_long) == 2049
    adapter, _ = _adapter(_json({"results": [_result(1, url=too_long), _result(2, url=ok)]}))
    res = adapter.search("q", max_results=6)
    assert [h.url for h in res.hits] == [ok]


def test_healthy_caches_and_never_raises():
    calls = []

    def handler(req):
        calls.append(req.url.path)
        return httpx.Response(200, text="OK")

    adapter, _ = _adapter(handler)
    assert adapter.healthy() is True
    assert adapter.healthy() is True
    assert calls == ["/healthz"]

    def boom(_req):
        raise httpx.ConnectError("down")

    dead, _ = _adapter(boom)
    assert dead.healthy() is False


def test_strips_html_with_email_body_helper():
    adapter, _ = _adapter(_json({"results": [_result(1, title="<b>a</b><br>b")]}))
    assert adapter.search("q", max_results=3).hits[0].title == "a b"


def test_merges_duplicate_urls():
    a = _result(1, content="short", engines=["brave"])
    b = _result(1, content="a much longer snippet here", engines=["bing", "brave"])
    adapter, _ = _adapter(_json({"results": [a, b]}))
    res = adapter.search("q", max_results=6)
    assert len(res.hits) == 1
    assert res.hits[0].snippet == "a much longer snippet here"
    assert res.hits[0].engines == ("brave", "bing")


def test_drops_non_http_urls():
    bad = [
        _result(i, url=u)
        for i, u in enumerate(["javascript:alert(1)", "ftp://x.org/a", "data:text/html,x"])
    ]
    adapter, _ = _adapter(_json({"results": bad + [_result(9)]}))
    assert [h.url for h in adapter.search("q", max_results=6).hits] == ["https://example.org/9"]


def test_strips_tracker_params():
    adapter, _ = _adapter(
        _json({"results": [_result(1, url="https://e.org/p?utm_source=x&id=3&fbclid=y")]})
    )
    assert adapter.search("q", max_results=6).hits[0].url == "https://e.org/p?id=3"


def test_unresponsive_engines_marks_degraded():
    adapter, _ = _adapter(_json({"results": [], "unresponsive_engines": [["brave", "timeout"]]}))
    res = adapter.search("q", max_results=6)
    assert res.degraded is True and res.unresponsive_engines == ("brave",)
    clean, _ = _adapter(_json({"results": []}))
    assert clean.search("q", max_results=6).degraded is False


@pytest.mark.parametrize(
    "handler,code",
    [
        (lambda r: httpx.Response(403, text="no"), "bad_response"),
        (lambda r: httpx.Response(500, text="no"), "bad_response"),
        (lambda r: httpx.Response(200, text="not json"), "bad_response"),
        (lambda r: httpx.Response(200, text=json.dumps([1, 2])), "bad_response"),
        (lambda r: httpx.Response(200, content=b"x" * (1024 * 1024 + 10)), "bad_response"),
    ],
)
def test_error_responses_map_to_codes(handler, code):
    adapter, _ = _adapter(handler)
    with pytest.raises(WebSearchError) as ei:
        adapter.search("q", max_results=3)
    assert ei.value.code == code


def test_connect_and_timeout_errors():
    def refuse(_r):
        raise httpx.ConnectError("refused")

    def slow(_r):
        raise httpx.ReadTimeout("slow")

    for handler, code in ((refuse, "unreachable"), (slow, "timeout")):
        adapter, _ = _adapter(handler)
        with pytest.raises(WebSearchError) as ei:
            adapter.search("q", max_results=3)
        assert ei.value.code == code


def test_redirect_is_not_followed():
    adapter, seen = _adapter(lambda r: httpx.Response(302, headers={"location": "http://evil/"}))
    with pytest.raises(WebSearchError):
        adapter.search("q", max_results=3)
    assert len(seen) == 1


def test_query_never_logged_by_adapter(caplog):
    adapter, _ = _adapter(_json({"results": [_result(1)]}))
    with caplog.at_level(logging.DEBUG):
        adapter.search("secret-words-here", max_results=3)
    assert all("secret-words-here" not in r.getMessage() for r in caplog.records)


def test_a_malformed_result_url_costs_only_that_result():
    bad = _result(1, url="http://[abc/x")
    adapter, _ = _adapter(_json({"results": [bad, _result(2)]}))
    assert [h.url for h in adapter.search("q", max_results=6).hits] == ["https://example.org/2"]


def test_a_url_that_grows_past_the_limit_when_re_encoded_is_dropped():
    url = "https://e.org/p?a=" + ",".join(["x"] * 700)  # 'urlencode' turns each comma into %2C
    assert len(url) <= 2048
    adapter, _ = _adapter(_json({"results": [_result(1, url=url), _result(2)]}))
    assert [h.url for h in adapter.search("q", max_results=6).hits] == ["https://example.org/2"]
