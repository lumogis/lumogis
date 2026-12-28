# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Port: a web search backend (LUM-56).

One backend today (a self-hosted SearXNG); paid or keyed backends would be more
adapters behind the same contract. Adapters resolve from :mod:`config` only —
services never import adapters.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from typing import Protocol


@dataclass(frozen=True)
class WebHit:
    """One search result, already stripped of markup and length-capped."""

    url: str
    title: str
    snippet: str
    engines: tuple[str, ...] = ()
    published: str | None = None


@dataclass(frozen=True)
class WebSearchResult:
    """What a search returned. ``degraded`` means some engines did not answer."""

    hits: tuple[WebHit, ...] = ()
    degraded: bool = False
    unresponsive_engines: tuple[str, ...] = ()


class WebSearchError(Exception):
    """The backend could not answer. ``code`` is a closed set, never the query."""

    def __init__(self, code: Literal["timeout", "unreachable", "bad_response"]) -> None:
        super().__init__(code)
        self.code = code


class WebSearchProvider(Protocol):
    """Provider-agnostic web search; implementations live under ``adapters/``."""

    def search(
        self,
        query: str,
        *,
        max_results: int,
        language: str | None = None,
    ) -> WebSearchResult:
        """Search the web. Raises :class:`WebSearchError` when the backend cannot answer."""

    def healthy(self) -> bool:
        """Cheap liveness check. Never raises."""
