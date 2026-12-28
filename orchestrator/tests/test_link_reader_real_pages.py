# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``link_reader.read`` over real public pages (LUM-1102) — opt-in, needs the internet.

Skipped unless ``LUMOGIS_REAL_WEB_TESTS=1``. No third-party page is committed (their
copyright): the synthetic fixtures prove the rules, this proves the check on the real web.
A mismatch is a finding for review, not an automatic fixture change: a threshold moves only
with a stated reason, and the synthetic fixture tests must still pass after the move.

Run: ``LUMOGIS_REAL_WEB_TESTS=1 python -m pytest tests/test_link_reader_real_pages.py -s``
prints the table (kind, verdict, word units, title found) for the implementation log.
"""

from __future__ import annotations

import os

import pytest

from services import link_reader
from services import page_quality

pytestmark = pytest.mark.skipif(
    os.environ.get("LUMOGIS_REAL_WEB_TESTS") != "1",
    reason="opt-in: set LUMOGIS_REAL_WEB_TESTS=1 (needs the public internet)",
)

# (kind, url, expected: "read" or a not-read reason)
_PAGES = [
    ("wikipedia article", "https://en.wikipedia.org/wiki/Heat_pump", "read"),
    ("wikipedia article (other language)", "https://de.wikipedia.org/wiki/W%C3%A4rmepumpe", "read"),
    ("documentation page", "https://docs.python.org/3/library/ipaddress.html", "read"),
    ("RFC text", "https://www.rfc-editor.org/rfc/rfc9110.html", "read"),
    (
        "blog post",
        "https://blog.cloudflare.com/the-linux-kernel-key-retention-service-and-why-you-should-use-it-in-your-next-application/",
        "read",
    ),
    ("JavaScript-only shell", "https://example.org/", "too_little_text"),
    ("sign-in page", "https://github.com/login", "login_wall"),
    (
        "error page",
        "https://en.wikipedia.org/wiki/Special:ThisPageDoesNotExist-lum1102",
        "error_page",
    ),
    ("a PDF", "https://www.rfc-editor.org/rfc/rfc9110.pdf", "not_a_page"),
    ("a private address", "http://127.0.0.1/", "refused"),
]


@pytest.mark.parametrize(("kind", "url", "expected"), _PAGES, ids=[p[0] for p in _PAGES])
def test_real_page_verdict(kind, url, expected, capsys):
    got = link_reader.read(url)
    verdict = got.reason if got.state == "not_read" else "read"
    words = page_quality.word_units(got.text or "")
    print(f"\nLUM-1102 real page | {kind} | {verdict} | {words} word units | title={got.title!r}")
    assert verdict == expected, f"{kind}: expected {expected}, got {verdict}"
