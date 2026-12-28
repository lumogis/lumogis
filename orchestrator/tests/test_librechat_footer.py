# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The LibreChat footer links the dashboard only (LUM-960).

The legacy graph page is gone, so neither the generated ``librechat.yaml`` nor the
cold-start template links to it.
"""

from __future__ import annotations

import inspect
from pathlib import Path

import librechat_config
import yaml

_COLDSTART = Path(__file__).resolve().parents[2] / "config" / "librechat.coldstart.yaml"


def test_footer_links_dashboard_only(monkeypatch):
    monkeypatch.setenv("ORCHESTRATOR_EXTERNAL_URL", "https://h.example/")
    assert librechat_config._custom_footer() == "[Dashboard](https://h.example/dashboard)"

    monkeypatch.delenv("ORCHESTRATOR_EXTERNAL_URL")
    footer = librechat_config._custom_footer()
    assert "http://localhost:8000/dashboard" in footer
    assert "graph" not in footer.lower()


def test_footer_is_used_by_generator():
    assert "_custom_footer()" in inspect.getsource(librechat_config.generate_librechat_yaml)


def test_coldstart_footer_has_no_graph_link():
    cfg = yaml.safe_load(_COLDSTART.read_text(encoding="utf-8"))
    footer = cfg["interface"]["customFooter"]
    assert "/dashboard" in footer
    assert "/graph/mgm" not in footer
