# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Reading the page behind a saved link is documented where outbound contact is (LUM-1102)."""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]


def test_telemetry_describes_link_reads():
    text = (_ROOT / "TELEMETRY.md").read_text(encoding="utf-8")
    start = text.index("When a member saves a link in a note")
    para = text[start : text.index("\n\n", start)]
    for needle in (
        "no cookies",
        "Lumogis version",
        "sent as it was saved",
        "private or one-time",
        "at most three links",
        "standard web ports",
        "ignores any proxy",
        "LUMOGIS_NOTE_LINK_READS=false",
        "LUMOGIS_ALLOW_PRIVATE_OUTBOUND_URLS",
        "Local only nothing is read",
    ):
        assert needle in para, needle


def test_the_env_example_names_the_off_switch():
    assert "LUMOGIS_NOTE_LINK_READS" in (_ROOT / ".env.example").read_text(encoding="utf-8")


def test_capabilities_and_changelog_mention_it():
    assert "saved link's page is read" in (_ROOT / "docs/capabilities.md").read_text(
        encoding="utf-8"
    )
    log = (_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    # The whole file: at a release the entry moves out of [Unreleased] into the version.
    assert "Notes read the page behind a link" in log


# VERIFY-PLAN: Regenerate tells a web search step from the pages step by this label, so the
# Python and TypeScript copies must agree (verification finding).
def test_pages_used_label_matches_the_web_client():
    import pathlib
    import re

    from services import note_links

    ts = (
        pathlib.Path(__file__).resolve().parents[2]
        / "clients/lumogis-web/src/features/chat/chatTurn.ts"
    ).read_text(encoding="utf-8")
    m = re.search(r'export const PAGES_USED_LABEL = "([^"]+)";', ts)
    assert m is not None
    assert m.group(1) == note_links.LABEL_PAGES_USED
