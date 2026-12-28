# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""SearXNG settings writer, the settings/overlay link and the image wiring (LUM-56)."""

from __future__ import annotations

import hashlib
import re
import stat
from pathlib import Path

import pytest
import yaml

from services import web_search_setup

REPO = Path(__file__).resolve().parents[2]
SETTINGS = REPO / "config" / "searxng" / "settings.yml"


def test_writes_when_dir_exists(tmp_path):
    src = tmp_path / "src.yml"
    src.write_text("a: 1\n")
    dest = tmp_path / "cfg"
    dest.mkdir()
    assert web_search_setup.write_searxng_settings(src, dest) is True
    assert (dest / "settings.yml").read_text() == "a: 1\n"
    assert stat.S_IMODE((dest / "settings.yml").stat().st_mode) == 0o644


def test_skips_when_missing(tmp_path):
    src = tmp_path / "src.yml"
    src.write_text("a: 1\n")
    assert web_search_setup.write_searxng_settings(src, tmp_path / "absent") is False


def test_no_rewrite_when_identical(tmp_path):
    src = tmp_path / "src.yml"
    src.write_text("a: 1\n")
    dest = tmp_path / "cfg"
    dest.mkdir()
    assert web_search_setup.write_searxng_settings(src, dest) is True
    assert web_search_setup.write_searxng_settings(src, dest) is False
    src.write_text("a: 2\n")
    assert web_search_setup.write_searxng_settings(src, dest) is True


def test_oserror_logs_and_returns_false(tmp_path, monkeypatch, caplog):
    src = tmp_path / "src.yml"
    src.write_text("secret-content\n")
    dest = tmp_path / "cfg"
    dest.mkdir()

    def boom(*a, **k):
        raise OSError(13, "denied")

    monkeypatch.setattr(web_search_setup, "atomic_write_text", boom)
    assert web_search_setup.write_searxng_settings(src, dest) is False
    assert "secret-content" not in caplog.text and "errno 13" in caplog.text


def test_settings_file_is_valid_and_lists_only_working_engines():
    doc = yaml.safe_load(SETTINGS.read_text())
    # DuckDuckGo and Bing were dropped after a check from a home address (LUM-1093).
    assert doc["use_default_settings"]["engines"]["keep_only"] == ["brave", "mojeek"]
    assert "secret_key" not in doc.get("server", {})
    assert doc["server"]["method"] == "POST" and doc["general"]["debug"] is False
    # the engines SearXNG ships off or inactive are switched on explicitly
    on = {e["name"]: e for e in doc["engines"]}
    assert on["brave"]["disabled"] is False
    assert on["mojeek"]["inactive"] is False


def test_settings_sha_matches_overlay():
    overlay = (REPO / "docker-compose.searxng.yml").read_text()
    m = re.search(r"LUMOGIS_SEARXNG_SETTINGS_SHA:\s*\"?([0-9a-f]{64})", overlay)
    assert m, "overlay carries no LUMOGIS_SEARXNG_SETTINGS_SHA"
    assert m.group(1) == hashlib.sha256(SETTINGS.read_bytes()).hexdigest()


def test_dockerfile_and_entrypoint_own_the_searxng_config_volume():
    dockerfile = (REPO / "orchestrator" / "Dockerfile").read_text()
    assert re.search(r"mkdir -p[^&]*?/searxng-config", dockerfile, re.S)
    assert re.search(r"chown -R 10001:10001[^\n]*/searxng-config", dockerfile)
    entry = (REPO / "orchestrator" / "docker-entrypoint.sh").read_text()
    assert '_LUM_DEFAULT_SEARXNG_CONFIG="${_LUM_DEFAULT_SEARXNG_CONFIG:-/searxng-config}"' in entry
    assert '_lum_own_tree owned "$_LUM_DEFAULT_SEARXNG_CONFIG"' in entry


@pytest.mark.parametrize("name", ["searxng-config"])
def test_base_compose_wires_the_config_volume_and_network(name):
    doc = yaml.safe_load((REPO / "docker-compose.yml").read_text())
    assert name in doc["volumes"] and "websearch" in doc["networks"]
    orch = doc["services"]["orchestrator"]
    assert "searxng-config:/searxng-config" in orch["volumes"]
    assert orch["environment"]["SEARXNG_CONFIG_DIR"] == "/searxng-config"
    nets = orch["networks"]
    assert "default" in nets and "websearch" in nets
    users = [n for n, s in doc["services"].items() if "websearch" in (s.get("networks") or {})]
    assert users == ["orchestrator"]
