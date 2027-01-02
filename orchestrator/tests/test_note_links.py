# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Links saved in notes — the pure parts (LUM-1102).

Everything that depends on Postgres semantics (reconcile, queue, dead-job rule, search)
runs on the live schema in ``tests/integration/test_note_links_db.py``.
"""

from __future__ import annotations

import functools
import re
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pathlib import Path
from typing import get_args

import httpx
import pytest
from models.api_v1 import LinkReason
from services.outbound_signal_fetch import fetch_page
from tests._httpx_streams import streamed_response

from services import captures
from services import link_reader
from services import note_links
from services import outbound_http_url
from services import page_quality

_REPO = Path(__file__).resolve().parents[2]


# ── find_links: the same case table as noteLinks.test.ts ──────────────


def test_find_links_matches_the_editor_rule():
    assert note_links.find_links("see https://a.example/x and http://b.example.") == [
        "https://a.example/x",
        "http://b.example",
    ]
    assert note_links.find_links("javascript:alert(1) ftp://f.example www.bare.example") == []
    assert note_links.find_links("https://a.example https://a.example (https://a.example)") == [
        "https://a.example"
    ]
    assert note_links.find_links("HTTPS://X.ORG/Path") == ["HTTPS://X.ORG/Path"]
    assert note_links.find_links(" ".join(f"https://h{i}.example" for i in range(30))) == [
        f"https://h{i}.example" for i in range(20)
    ]
    assert note_links.find_links(None) == [] and note_links.find_links("") == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("see https://a.example/x, then", ["https://a.example/x"]),
        ("(https://a.example/x)", ["https://a.example/x"]),
        ('"https://a.example/x"', ["https://a.example/x"]),
        ("https://a.example/x?q=1.", ["https://a.example/x?q=1"]),
        ("https://a.example/wiki/Heat_(pump)", ["https://a.example/wiki/Heat_(pump"]),
        ("https://a.example/x https://b.example", ["https://a.example/x", "https://b.example"]),
        ("https://a.example/x﻿https://b.example", ["https://a.example/x", "https://b.example"]),
        ("<https://a.example/x>", ["https://a.example/x"]),
    ],
)
def test_find_links_case_table_mirrors_the_editor(text, expected):
    assert note_links.find_links(text) == expected


def test_find_links_skips_what_new_url_rejects():
    got = note_links.find_links("bad http://[::1 and http://x:99999/a then https://ok.example/z")
    assert got == ["https://ok.example/z"]


def test_link_targets_url_field_first_then_text_three_at_most():
    text = "https://t1.example https://t2.example https://t3.example https://a.example"
    got = note_links.link_targets("https://a.example", text)
    assert got == ["https://a.example", "https://t1.example", "https://t2.example"]
    assert note_links.link_targets(None, "x") == []
    assert note_links.link_targets("ftp://a.example", None) == []


def test_link_targets_skips_overlong_urls():
    long = "https://a.example/" + "x" * 2100
    assert note_links.link_targets(None, f"{long} https://ok.example") == ["https://ok.example"]


# ── looks_private ─────────────────────────────────────────────────────

_PRIVATE = [
    "https://x.org/a?token=abc",
    "https://x.org/a?access_token=abc",
    "https://x.org/a?id_token=abc",
    "https://x.org/a?csrf_token=abc",
    "https://x.org/a?key=abc",
    "https://x.org/a?x_api_key=abc",
    "https://x.org/a?sig=abc",
    "https://x.org/a?X-Amz-Signature=abc",
    "https://x.org/a?X-Goog-Credential=abc",
    "https://x.org/a?code=abc",
    "https://www.dropbox.com/s/abc/file?rlkey=abc",
    "https://x.org/unsubscribe/abc",
    "https://x.org/auth/callback",
    "https://x.org/magic-link/abc",
    "https://x.org/page#access_token=abc",
    # VERIFY-PLAN: short forms led by an action word (verification finding)
    "https://x.org/unsubscribe.php?u=1",
    "https://x.org/verify-email/abc",
    "https://x.org/reset_password/abc",
    "https://x.org/confirm_subscription",
]
_PUBLIC = [
    "https://x.org/a?keywords=heat",
    "https://x.org/a?author=x",
    "https://x.org/a?q=significance",
    "https://x.org/a?sidebar=1",
    "https://x.org/a?codec=h264",
    "https://x.org/a?hashtag=x",
    "https://x.org/signup-tips",
    "https://x.org/blog/how-to-reset-a-router",
    "https://en.wikipedia.org/wiki/Heat_pump",
    "https://x.org/blog/cancel-your-gym-membership-guide",
]


@pytest.mark.parametrize("url", _PRIVATE)
def test_looks_private_true_on_secret_and_action_shapes(url):
    assert note_links.looks_private(url) is True


@pytest.mark.parametrize("url", _PUBLIC)
def test_looks_private_false_on_ordinary_pages(url):
    assert note_links.looks_private(url) is False


# ── the one reason vocabulary ─────────────────────────────────────────


def test_reason_vocabulary_parity():
    contract = set(get_args(LinkReason))
    assert set(get_args(page_quality.Reason)) <= contract
    assert set(get_args(link_reader.ReadReason)) <= contract
    assert set(get_args(link_reader.ReadReason)) == set(get_args(page_quality.Reason)) | {
        "refused",
        "unreachable",
        "too_large",
        "not_a_page",
        "private_link",
    }
    assert captures.RETRYABLE <= contract
    # the SQL CHECK
    sql = (_REPO / "postgres/migrations/106-capture-links.sql").read_text()
    check = re.search(r"reason\s+TEXT\s+CHECK \(reason IS NULL OR reason IN \((.*?)\)\)", sql, re.S)
    assert check, "reason CHECK not found in 106-capture-links.sql"
    assert set(re.findall(r"'([a-z_]+)'", check.group(1))) == contract
    # the web client's sentence map
    words = (_REPO / "clients/lumogis-web/src/features/capture/noteLinkWords.ts").read_text()
    block = re.search(r"REASON_SENTENCES[^{]*\{(.*?)\n\};?", words, re.S)
    assert block, "REASON_SENTENCES not found in noteLinkWords.ts"
    assert set(re.findall(r"^\s*([a-z_]+):", block.group(1), re.M)) == contract
    # audit outcomes use the same vocabulary
    for reason in get_args(link_reader.ReadReason):
        assert f"not_read:{reason}" in {f"not_read:{r}" for r in contract}


def test_link_summary_text_quotes_the_title_and_cuts_the_excerpt_at_whitespace():
    text = "word " * 600
    out = note_links._link_summary_text("Heat pumps", "example.org", text)
    head, excerpt = out.split("\n", 1)
    assert head == 'From the page "Heat pumps" (example.org), saved in a note:'
    assert len(excerpt) <= note_links.EXCERPT_CHARS and excerpt.endswith("word")
    assert note_links._link_summary_text(None, "example.org", "x").startswith(
        'From the page "example.org" (example.org)'
    )


def test_summary_sentence_for_a_waiting_row_whose_job_died_never_blames_the_site():
    from datetime import datetime
    from datetime import timedelta
    from datetime import timezone

    old = datetime.now(timezone.utc) - timedelta(minutes=10)
    row = {"id": "i", "url": "https://x.org", "state": "waiting", "reason": None, "updated_at": old}
    dead = captures._link_summary(row, lookups_allowed=True, job_alive=False)
    assert (dead.state, dead.reason, dead.can_retry) == ("not_read", "failed", True)
    alive = captures._link_summary(row, lookups_allowed=True, job_alive=True)
    assert (alive.state, alive.reason, alive.can_retry) == ("waiting", None, False)


def test_a_read_row_never_exposes_its_reason_and_privacy_retry_needs_the_level():
    from datetime import datetime
    from datetime import timezone

    now = datetime.now(timezone.utc)
    base = {"id": "i", "url": "https://x.org", "updated_at": now}
    row = {**base, "state": "not_read", "reason": "privacy_level"}
    assert captures._link_summary(row, lookups_allowed=False, job_alive=False).can_retry is False
    assert captures._link_summary(row, lookups_allowed=True, job_alive=False).can_retry is True
    for reason in (
        "refused",
        "too_large",
        "not_a_page",
        "login_wall",
        "cookie_wall",
        "needs_javascript",
        "too_little_text",
    ):
        row = {**base, "state": "not_read", "reason": reason}
        assert captures._link_summary(row, lookups_allowed=True, job_alive=False).can_retry is False


# ── a redirect to a private link ──────────────────────────────────────


def _redirecting_reader(monkeypatch, location: str) -> list[str]:
    """The real reader and fetch over a fake wire: ``/s`` redirects to ``location``."""
    seen: list[str] = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.path == "/s":
            return streamed_response(302, headers={"location": location})
        return streamed_response(404, headers={"content-type": "text/html"}, content=b"<html/>")

    monkeypatch.setattr(outbound_http_url, "_resolved_ips", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(
        link_reader,
        "fetch_page",
        functools.partial(fetch_page, transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(note_links, "lookups_allowed", lambda user_id: True)
    monkeypatch.setattr(note_links, "_audit_read", lambda user_id, outcome: None)
    return seen


@pytest.mark.parametrize("location", ["/confirm/abc", "https://other.example/a?token=abc"])
def test_a_redirect_to_a_private_link_is_not_opened_by_itself(monkeypatch, location):
    seen = _redirecting_reader(monkeypatch, location)
    got = note_links._decide("u", {"url": "https://example.org/s", "member_asked": False})
    assert (got.state, got.reason) == ("not_read", "private_link")
    assert seen == ["/s"]


@pytest.mark.parametrize("asked_ago,followed", [(1, True), (1200, False)])
def test_only_a_recent_press_follows_the_redirect(monkeypatch, asked_ago, followed):
    seen = _redirecting_reader(monkeypatch, "/confirm/abc")
    row = {
        "url": "https://example.org/s",
        "member_asked": True,
        "updated_at": datetime.now(timezone.utc) - timedelta(seconds=asked_ago),
    }
    got = note_links._decide("u", row)
    assert seen == (["/s", "/confirm/abc"] if followed else ["/s"])
    assert (got.reason == "private_link") is not followed
