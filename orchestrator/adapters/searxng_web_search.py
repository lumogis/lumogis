# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""SearXNG adapter for the web search port (LUM-56).

The only code that talks HTTP to SearXNG. The query goes in a POST *form body*
so it is never in a URL: httpx logs every request line at INFO and SearXNG's own
access log carries the request line too. The query is never logged here.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from urllib.parse import parse_qsl
from urllib.parse import urlencode
from urllib.parse import urlsplit
from urllib.parse import urlunsplit

import httpx
from ports.web_search import WebHit
from ports.web_search import WebSearchError
from ports.web_search import WebSearchResult
from services.email_body import html_to_text

_log = logging.getLogger(__name__)

_TIMEOUT = httpx.Timeout(6.0, connect=2.0)
_HEALTH_TIMEOUT = httpx.Timeout(2.0)
_HEALTH_CACHE_SEC = 30.0
_MAX_BODY_BYTES = 1024 * 1024
_MAX_URL_CHARS = 2048
_MAX_TITLE_CHARS = 200
_MAX_SNIPPET_CHARS = 300
_TRACKER_PARAMS = frozenset({"fbclid", "gclid", "mc_eid", "mc_cid", "ref_src"})


def _clean_text(raw: object, limit: int) -> str:
    text = html_to_text(raw) if isinstance(raw, str) else ""
    return " ".join(text.split())[:limit]


def _strip_trackers(url: str) -> str:
    parts = urlsplit(url)
    if not parts.query:
        return url
    kept = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not (k.lower().startswith("utm_") or k.lower() in _TRACKER_PARAMS)
    ]
    return urlunsplit(parts._replace(query=urlencode(kept)))


class SearxngWebSearch:
    """``WebSearchProvider`` over a SearXNG instance."""

    def __init__(self, base_url: str, *, client: httpx.Client | None = None) -> None:
        self._base = base_url.rstrip("/")
        self._client = client or httpx.Client(follow_redirects=False)
        self._health_lock = threading.Lock()
        self._health_at = 0.0
        self._health_ok = False

    # ── search ───────────────────────────────────────────────────────────

    def _read_capped(self, response: httpx.Response) -> bytes:
        chunks: list[bytes] = []
        size = 0
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > _MAX_BODY_BYTES:
                raise WebSearchError("bad_response")
            chunks.append(chunk)
        return b"".join(chunks)

    def search(
        self,
        query: str,
        *,
        max_results: int,
        language: str | None = None,
    ) -> WebSearchResult:
        form = {"q": query, "format": "json", "safesearch": "1"}
        if language:
            form["language"] = language
        try:
            with self._client.stream(
                "POST",
                f"{self._base}/search",
                data=form,
                timeout=_TIMEOUT,
                follow_redirects=False,
            ) as response:
                if response.status_code != 200:
                    raise WebSearchError("bad_response")
                body = self._read_capped(response)
        except WebSearchError:
            raise
        except httpx.TimeoutException as exc:
            raise WebSearchError("timeout") from exc
        except httpx.HTTPError as exc:
            raise WebSearchError("unreachable") from exc
        try:
            payload = json.loads(body)
        except ValueError as exc:
            raise WebSearchError("bad_response") from exc
        if not isinstance(payload, dict):
            raise WebSearchError("bad_response")
        return self._parse(payload, max_results)

    def _parse(self, payload: dict, max_results: int) -> WebSearchResult:
        merged: dict[str, WebHit] = {}
        order: list[str] = []
        results = payload.get("results")
        for item in results if isinstance(results, list) else []:
            if not isinstance(item, dict):
                continue
            raw_url = item.get("url")
            if not isinstance(raw_url, str) or len(raw_url) > _MAX_URL_CHARS:
                continue
            try:
                if urlsplit(raw_url).scheme.lower() not in ("http", "https"):
                    continue
                url = _strip_trackers(raw_url)
            except ValueError:  # e.g. "http://[abc/x": one bad result never costs the search
                continue
            if len(url) > _MAX_URL_CHARS:  # re-encoding can grow a URL; never truncate
                continue
            engines_raw = item.get("engines")
            engines = (
                tuple(e for e in engines_raw if isinstance(e, str))
                if isinstance(engines_raw, list)
                else ()
            )
            published = item.get("publishedDate")
            hit = WebHit(
                url=url,
                title=_clean_text(item.get("title"), _MAX_TITLE_CHARS),
                snippet=_clean_text(item.get("content"), _MAX_SNIPPET_CHARS),
                engines=engines,
                published=published if isinstance(published, str) else None,
            )
            prior = merged.get(url)
            if prior is None:
                merged[url] = hit
                order.append(url)
                continue
            merged[url] = WebHit(
                url=url,
                title=prior.title or hit.title,
                snippet=hit.snippet if len(hit.snippet) > len(prior.snippet) else prior.snippet,
                engines=tuple(dict.fromkeys(prior.engines + hit.engines)),
                published=prior.published or hit.published,
            )
        hits = tuple(merged[u] for u in order)[: max(1, max_results)]
        unresp: list[str] = []
        raw_unresp = payload.get("unresponsive_engines")
        for entry in raw_unresp if isinstance(raw_unresp, list) else []:
            if isinstance(entry, (list, tuple)) and entry and isinstance(entry[0], str):
                unresp.append(entry[0])
        return WebSearchResult(
            hits=hits,
            degraded=bool(unresp),
            unresponsive_engines=tuple(unresp),
        )

    # ── liveness ─────────────────────────────────────────────────────────

    def healthy(self) -> bool:
        now = time.monotonic()
        with self._health_lock:
            if self._health_at and now - self._health_at < _HEALTH_CACHE_SEC:
                return self._health_ok
        ok = False
        try:
            ok = (
                self._client.get(f"{self._base}/healthz", timeout=_HEALTH_TIMEOUT).status_code
                == 200
            )
        except Exception:  # noqa: BLE001 - liveness never raises
            ok = False
        with self._health_lock:
            self._health_at = now
            self._health_ok = ok
        return ok
