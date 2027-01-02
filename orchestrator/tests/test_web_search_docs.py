# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The engines Lumogis tells people about are the engines SearXNG is configured with (LUM-56)."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parents[2]
_DISPLAY = {"duckduckgo": "DuckDuckGo", "brave": "Brave", "mojeek": "Mojeek", "bing": "Bing"}
_ALL_KNOWN = {
    "DuckDuckGo",
    "Brave",
    "Mojeek",
    "Bing",
    "Wikipedia",
    "Startpage",
    "Google",
    "Yahoo",
    "Qwant",
}


def _engines() -> set[str]:
    doc = yaml.safe_load((_ROOT / "config" / "searxng" / "settings.yml").read_text())
    return {_DISPLAY[e] for e in doc["use_default_settings"]["engines"]["keep_only"]}


def _section(path: str, heading: str) -> str:
    text = (_ROOT / path).read_text(encoding="utf-8")
    start = text.index(heading)
    nxt = re.search(r"\n(?:## |When )", text[start + len(heading) :])
    return text[start : start + len(heading) + (nxt.start() if nxt else len(text))]


def _named(section: str) -> set[str]:
    return {name for name in _ALL_KNOWN if re.search(rf"\b{name}\b", section)}


def test_telemetry_names_exactly_the_configured_engines():
    section = _section("TELEMETRY.md", "When web search is on")
    assert _named(section) == _engines() | {"Wikipedia"}  # deep research asks it directly


def test_quickstart_names_exactly_the_configured_engines():
    section = _section("docs/deployment/quickstart.md", "## Turn on web search")
    assert _named(section) == _engines() | {"Wikipedia"}  # deep research asks it directly


def test_every_configured_engine_is_known_to_the_display_table():
    doc = yaml.safe_load((_ROOT / "config" / "searxng" / "settings.yml").read_text())
    assert set(doc["use_default_settings"]["engines"]["keep_only"]) <= set(_DISPLAY)


def test_the_documented_env_keys_exist_in_the_examples():
    for key in (
        "WEB_SEARCH_SEARXNG_URL",
        "WEB_SEARCH_SEARXNG_SECRET",
        "WEB_SEARCH_MAX_RESULTS",
        "WEB_SEARCH_PER_MEMBER_PER_MINUTE",
        "WEB_SEARCH_MEM_LIMIT",
    ):
        for path in (
            ".env.example",
            "docker/release/example.env",
            "docs/LUMOGIS_REFERENCE_MANUAL.md",
        ):
            assert key in (_ROOT / path).read_text(encoding="utf-8"), (key, path)
