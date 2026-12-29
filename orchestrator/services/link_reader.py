# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Turn one member link into a stored-page result (LUM-1102).

``read(url)`` fetches the page (public addresses only, see
``outbound_signal_fetch``), extracts its text, title, site and publish date,
and asks ``page_quality`` whether it is a readable page. It never raises and it
never logs the URL, the host, the title or the text: those are member content.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Literal
from urllib.parse import urlsplit

import trafilatura
from services.outbound_signal_fetch import OutboundURLBlocked
from services.outbound_signal_fetch import fetch_page

from services import page_quality

_log = logging.getLogger(__name__)

ReadReason = Literal[
    "refused",
    "unreachable",
    "too_large",
    "not_a_page",
    "bot_challenge",
    "login_wall",
    "cookie_wall",
    "error_page",
    "needs_javascript",
    "too_little_text",
    "private_link",
]

MAX_PAGE_BYTES = 5 * 1024 * 1024
#: The whole read: every DNS lookup, connect, redirect and body chunk. One run of
#: the household's single background worker never waits longer (plus one read
#: slice of overshoot, see ``outbound_signal_fetch.READ_SLICE_SECONDS``).
FETCH_DEADLINE_SECONDS = 10.0
MAX_PAGE_TEXT_CHARS = 100_000
MAX_TITLE_CHARS = 300
MAX_SITE_CHARS = 200


@dataclass(frozen=True)
class LinkReadResult:
    state: Literal["read", "not_read"]
    reason: ReadReason | None
    title: str | None = None
    site: str | None = None
    published: date | None = None
    text: str | None = None


def _not_read(reason: ReadReason) -> LinkReadResult:
    return LinkReadResult("not_read", reason)


def clean_label(value: str | None, limit: int) -> str:
    """Attacker-written title or site name, made safe to quote in a sentence.

    Drops control and format characters (newlines, bidi marks), collapses runs of
    whitespace, replaces ``"`` with ``'`` (the recall summary quotes the title).
    """
    if not value:
        return ""
    kept = "".join(
        " " if ch.isspace() else ch
        for ch in value
        if unicodedata.category(ch) not in ("Cc", "Cf") or ch.isspace()
    )
    kept = re.sub(r"\s+", " ", kept).replace('"', "'").strip()
    return kept[:limit].strip()


def _cut_at_whitespace(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    boundary = max(cut.rfind(" "), cut.rfind("\n"), cut.rfind("\t"))
    return (cut[:boundary] if boundary > 0 else cut).rstrip()


def _host(final_url: str) -> str:
    host = (urlsplit(final_url).hostname or "").lower()
    return host.removeprefix("www.")


def _extract(body: bytes, final_url: str) -> tuple[str, str | None, str | None, str | None]:
    """(text, title, site, date string) from the page, ``""`` / ``None`` on any failure."""
    try:
        doc = trafilatura.bare_extraction(body, url=final_url, with_metadata=True)
    except Exception as exc:  # noqa: BLE001 - the extractor must never fail a read
        _log.debug("link_extract_failed cls=%s", type(exc).__name__)
        return "", None, None, None
    if doc is None:
        return "", None, None, None
    return (
        getattr(doc, "text", None) or "",
        getattr(doc, "title", None),
        getattr(doc, "sitename", None),
        getattr(doc, "date", None),
    )


def read(url: str, *, stop_at: Callable[[str], bool] | None = None) -> LinkReadResult:
    """Read the page behind ``url``. Never raises.

    ``stop_at``: redirect targets not to open (see ``fetch_page``).
    """
    try:
        fetched = fetch_page(
            url,
            max_bytes=MAX_PAGE_BYTES,
            deadline_seconds=FETCH_DEADLINE_SECONDS,
            require_global=True,
            stop_at=stop_at,
        )
    except OutboundURLBlocked:
        return _not_read("refused")
    except Exception as exc:  # noqa: BLE001 - a link read is best effort
        _log.info("link_fetch_failed cls=%s", type(exc).__name__)
        return _not_read("unreachable")
    if fetched.error is not None:
        return _not_read(fetched.error)

    text, title, site, published = _extract(fetched.body, fetched.final_url)
    html = fetched.body.decode("utf-8", errors="replace")
    verdict = page_quality.assess(
        status=fetched.status, headers=fetched.headers, html=html, text=text, title=title
    )
    if not verdict.readable:
        assert verdict.reason is not None
        return _not_read(verdict.reason)

    clean_title = clean_label(title, MAX_TITLE_CHARS)
    clean_site = clean_label(site, MAX_SITE_CHARS) or _host(fetched.final_url)[:MAX_SITE_CHARS]
    parsed_date: date | None = None
    if published:
        try:
            parsed_date = date.fromisoformat(published[:10])
        except ValueError:
            parsed_date = None
    return LinkReadResult(
        state="read",
        reason=None,
        title=clean_title or None,
        site=clean_site or None,
        published=parsed_date,
        text=_cut_at_whitespace(text, MAX_PAGE_TEXT_CHARS),
    )
