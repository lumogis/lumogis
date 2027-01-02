# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Wikipedia's search as deep research asks it (LUM-48)."""

from __future__ import annotations

from urllib.parse import parse_qs

import httpx
import pytest
from adapters.wikipedia_search import WikipediaSearch
from ports.web_search import WebSearchError
from services.outbound_signal_fetch import USER_AGENT


def _search(handler) -> WikipediaSearch:
    return WikipediaSearch(httpx.Client(transport=httpx.MockTransport(handler)))


def _found(*hits):
    return lambda _: httpx.Response(200, json={"query": {"search": list(hits)}})


def test_the_words_go_in_a_form_body_to_the_edition_of_the_language():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"query": {"search": []}})

    assert _search(handler).search("Wärmepumpe Strom", max_results=3, language="de").hits == ()
    (request,) = seen
    assert request.method == "POST"
    assert str(request.url) == "https://de.wikipedia.org/w/api.php"
    assert request.headers["User-Agent"] == USER_AGENT
    assert parse_qs(request.content.decode()) == {
        "action": ["query"],
        "list": ["search"],
        "srsearch": ["Wärmepumpe Strom"],
        "srlimit": ["3"],
        "srnamespace": ["0"],
        "format": ["json"],
        "formatversion": ["2"],
    }


@pytest.mark.parametrize("language", ["other", None, "en.evil.example/x?"])
def test_an_unknown_language_asks_the_english_edition(language):
    seen = []

    def handler(request):
        seen.append(request.url.host)
        return httpx.Response(200, json={"query": {"search": []}})

    _search(handler).search("x", max_results=3, language=language)
    assert seen == ["en.wikipedia.org"]


def test_a_hit_gets_its_address_from_the_title_and_a_snippet_without_tags():
    hit = {"title": "Wärme pumpe", "snippet": 'Eine <span class="searchmatch">Wärme</span> x'}
    (got,) = _search(_found(hit)).search("x", max_results=3, language="de").hits
    assert got.url == "https://de.wikipedia.org/wiki/W%C3%A4rme_pumpe"
    assert got.title == "Wärme pumpe"
    assert got.snippet == "Eine Wärme x"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(429, text="slow down"),
        httpx.Response(302, headers={"Location": "https://elsewhere.example/"}),
        httpx.Response(200, text="<html>sorry</html>"),
        httpx.Response(200, json={"error": {"code": "x"}}),
        httpx.Response(200, content=b" " * (1024 * 1024 + 1)),
    ],
)
def test_an_answer_that_is_none_raises(response):
    with pytest.raises(WebSearchError):
        _search(lambda _: response).search("x", max_results=3)


def test_no_connection_raises():
    def handler(request):
        raise httpx.ConnectError("no", request=request)

    with pytest.raises(WebSearchError):
        _search(handler).search("x", max_results=3)
