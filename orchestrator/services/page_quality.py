# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Is this fetched HTML a readable page, or a wall? (LUM-1102)

A member saves a link in a note and Core reads the page behind it. Many pages
cannot be read honestly: a bot challenge, a sign-in form, a cookie notice, an
error page that answered 200, a shell that only a browser fills in. Indexing
those would put junk in the member's recall, so this check names the reason and
the reader stores nothing for it.

Pure: no I/O, no logging. ``text`` is the extractor's output (``""`` when it
found none). The rules, in order, are heuristics; a rule change applies to the
next read, because a flagged page keeps no HTML to re-check.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

Reason = Literal[
    "bot_challenge",
    "login_wall",
    "cookie_wall",
    "error_page",
    "needs_javascript",
    "too_little_text",
]

#: Below this many word units a page is "tiny": a challenge or error page is
#: expected to be this short, an article is not.
_TINY_WORDS = 150
_WALL_WORDS = 200
_MIN_WORDS = 80
#: Share of consent vocabulary in a short page's words that makes it a cookie wall.
_CONSENT_SHARE = 0.08

#: Scripts written without spaces between words (Thai, Lao, Myanmar, Khmer,
#: kana, CJK). Each counts one unit per two characters, so a 500-character
#: Chinese article scores about 250 units rather than a handful.
_UNSPACED = re.compile("[฀-໿က-႟ក-៿぀-ヿ㐀-䶿一-鿿豈-﫿]")

_CHALLENGE_MARKERS = (
    "cf-chl",
    "challenge-platform",
    "<title>just a moment",
    "attention required! | cloudflare",
    "captcha-delivery.com",
    "datadome",
    "px-captcha",
    "perimeterx",
    "checking your browser",
)
_ERROR_TITLE = re.compile(r"\b(404|not found|page not found|error|forbidden)\b", re.IGNORECASE)
_LOGIN_TITLE = re.compile(r"\b(sign in|log in|login|sign up)\b", re.IGNORECASE)
_PASSWORD_INPUT = re.compile(r"<input\b[^>]*\btype\s*=\s*[\"']?password", re.IGNORECASE)
_CONSENT_WORDS = frozenset(
    {"cookie", "cookies", "consent", "gdpr", "partners", "accept", "preferences"}
)
_NOSCRIPT = re.compile(r"<noscript\b[^>]*>(.*?)</noscript>", re.IGNORECASE | re.DOTALL)
_EMPTY_APP_ROOT = re.compile(
    r"<div\s+id\s*=\s*[\"']?(?:root|app|__next|__nuxt)[\"']?\s*>\s*</div>", re.IGNORECASE
)
_HTML_TITLE = re.compile(r"<title\b[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_TAGS = re.compile(r"<(script|style)\b.*?</\1>|<[^>]+>", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True)
class Verdict:
    readable: bool
    reason: Reason | None


def word_units(text: str) -> int:
    """Words in ``text``, counting unspaced scripts one unit per two characters."""
    unspaced = len(_UNSPACED.findall(text))
    rest = _UNSPACED.sub(" ", text)
    return unspaced // 2 + len(re.findall(r"\w+", rest))


def _visible_text(html: str) -> str:
    return _TAGS.sub(" ", html)


def _consent_share(words: list[str], units: int) -> float:
    if not units:
        return 0.0
    return sum(1 for w in words if w.lower() in _CONSENT_WORDS) / units


def assess(
    *,
    status: int,
    headers: Mapping[str, str],
    html: str,
    text: str,
    title: str | None,
) -> Verdict:
    """Classify one fetched page. First matching rule wins."""
    words = word_units(text)
    # The extractor often picks a heading ("Oops") over the page's own <title>,
    # which says what the page is ("Page not found", "Sign in"): judge both.
    html_title = m.group(1) if (m := _HTML_TITLE.search(html)) else ""
    title_s = f"{title or ''} | {html_title}"
    html_lower = html.lower()
    tiny = words < _TINY_WORDS

    # 1. A challenge only a person can pass.
    if (headers.get("cf-mitigated") or "").strip().lower() == "challenge":
        return Verdict(False, "bot_challenge")
    if (status in (403, 429, 503) or tiny) and any(m in html_lower for m in _CHALLENGE_MARKERS):
        return Verdict(False, "bot_challenge")

    # 2. An error page, including one that answered 200.
    if not 200 <= status < 300:
        return Verdict(False, "error_page")
    if tiny and _ERROR_TITLE.search(title_s):
        return Verdict(False, "error_page")

    # 3. A sign-in wall.
    if words < _WALL_WORDS and (_PASSWORD_INPUT.search(html) or _LOGIN_TITLE.search(title_s)):
        return Verdict(False, "login_wall")

    # 4. A consent notice and nothing else. An extractor often drops the notice
    # as boilerplate and returns nothing, so fall back to what the page shows.
    if words < _WALL_WORDS:
        basis = text if text.strip() else _visible_text(html)
        basis_words = re.findall(r"\w+", basis)
        if _consent_share(basis_words, len(basis_words)) >= _CONSENT_SHARE:
            return Verdict(False, "cookie_wall")

    # 5. A page a browser would fill in.
    if words < _MIN_WORDS:
        noscript = " ".join(_NOSCRIPT.findall(html))
        if (
            "javascript" in text.lower()
            or "javascript" in noscript.lower()
            or _EMPTY_APP_ROOT.search(html)
        ):
            return Verdict(False, "needs_javascript")
        # 6. Too little to learn from.
        return Verdict(False, "too_little_text")

    return Verdict(True, None)
