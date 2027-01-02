# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Wikipedia's own search behind the web search port (LUM-48, deep research only).

The words go in a POST form body, so they are in no URL and no log. The host is built from a
fixed list of language codes.
"""

from __future__ import annotations

import json
from urllib.parse import quote

import httpx
from ports.web_search import WebHit
from ports.web_search import WebSearchError
from ports.web_search import WebSearchResult
from services.email_body import html_to_text
from services.outbound_signal_fetch import USER_AGENT

LANGUAGES = frozenset({"en", "de", "fr", "es", "it", "nl", "pt", "pl"})
_TIMEOUT = httpx.Timeout(6.0, connect=2.0)
_MAX_BODY_BYTES = 1024 * 1024
_MAX_TITLE_CHARS = 200
_MAX_SNIPPET_CHARS = 300


def _clean(raw: object, limit: int) -> str:
    return " ".join(html_to_text(raw).split())[:limit] if isinstance(raw, str) else ""


class WikipediaSearch:
    """``WebSearchProvider`` over one Wikipedia edition per call."""

    def __init__(self, client: httpx.Client | None = None) -> None:
        self._client = client or httpx.Client(follow_redirects=False)

    def search(
        self, query: str, *, max_results: int, language: str | None = None
    ) -> WebSearchResult:
        code = language if language in LANGUAGES else "en"
        form = {
            "action": "query",
            "list": "search",
            "srsearch": query,
            "srlimit": str(max_results),
            "srnamespace": "0",
            "format": "json",
            "formatversion": "2",
        }
        try:
            with self._client.stream(
                "POST",
                f"https://{code}.wikipedia.org/w/api.php",
                data=form,
                headers={"User-Agent": USER_AGENT},
                timeout=_TIMEOUT,
                follow_redirects=False,
            ) as response:
                if response.status_code != 200:
                    raise WebSearchError("bad_response")
                body = bytearray()
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > _MAX_BODY_BYTES:
                        raise WebSearchError("bad_response")
        except httpx.TimeoutException as exc:
            raise WebSearchError("timeout") from exc
        except httpx.HTTPError as exc:
            raise WebSearchError("unreachable") from exc
        try:
            found = json.loads(bytes(body))["query"]["search"]
            hits = tuple(
                WebHit(
                    url=f"https://{code}.wikipedia.org/wiki/"
                    + quote(item["title"].replace(" ", "_"), safe="/:_,()'"),
                    title=_clean(item["title"], _MAX_TITLE_CHARS),
                    snippet=_clean(item.get("snippet"), _MAX_SNIPPET_CHARS),
                )
                for item in found[:max_results]
            )
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise WebSearchError("bad_response") from exc
        return WebSearchResult(hits=hits)

    def healthy(self) -> bool:
        return True
