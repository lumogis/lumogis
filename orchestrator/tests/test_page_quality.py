# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Page check (LUM-1102): every fixture lands on its intended verdict.

The fixtures are synthetic pages written for these tests (no third-party copies
live in the repo); the opt-in real-page check covers the real web.
"""

from __future__ import annotations

import json
import pathlib

import pytest
import trafilatura

from services import page_quality as pq

FIX = pathlib.Path(__file__).parent / "fixtures" / "link_pages"


def _verdict(name: str, *, status: int | None = None, headers: dict | None = None):
    html = (FIX / f"{name}.html").read_text(encoding="utf-8")
    meta_path = FIX / f"{name}.headers.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    doc = trafilatura.bare_extraction(html, with_metadata=True)
    text = getattr(doc, "text", "") or ""
    title = getattr(doc, "title", None)
    return pq.assess(
        status=status if status is not None else meta.get("status", 200),
        headers=headers if headers is not None else meta.get("headers", {}),
        html=html,
        text=text,
        title=title,
    )


@pytest.mark.parametrize(
    "name",
    [
        "article",
        "article_with_cookie_banner",
        "article_with_signin_link",
        "article_bread",
        "article_bike",
        "chinese_article",
    ],
)
def test_readable_pages_are_readable(name):
    v = _verdict(name)
    assert v.readable and v.reason is None


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("cloudflare_challenge", "bot_challenge"),
        ("datadome", "bot_challenge"),
        ("login_wall", "login_wall"),
        ("cookie_wall", "cookie_wall"),
        ("not_found", "error_page"),
        ("soft_404", "error_page"),
        ("spa_shell", "needs_javascript"),
        ("short", "too_little_text"),
        ("chinese_short", "too_little_text"),
    ],
)
def test_walls_and_junk_get_their_reason(name, reason):
    v = _verdict(name)
    assert not v.readable and v.reason == reason


def test_cloudflare_body_with_status_200_and_no_header_is_still_a_challenge():
    v = _verdict("cloudflare_challenge", status=200, headers={})
    assert v.reason == "bot_challenge"


def test_cf_mitigated_header_alone_decides_even_on_a_long_page():
    html = (FIX / "article.html").read_text()
    v = pq.assess(
        status=200, headers={"cf-mitigated": "challenge"}, html=html, text="word " * 500, title="x"
    )
    assert v.reason == "bot_challenge"


def test_a_long_article_mentioning_cookies_or_sign_in_is_not_a_wall():
    text = "cookies sign in password consent " * 100
    v = pq.assess(status=200, headers={}, html="<input type=password>", text=text, title="Log in")
    assert v.readable


def test_word_units_counts_unspaced_scripts():
    assert pq.word_units("hello brave new world") == 4
    assert pq.word_units("热泵" * 250) == 250  # 500 characters -> 250 units
    assert pq.word_units("热泵 and heat") == 1 + 2
    assert pq.word_units("") == 0
