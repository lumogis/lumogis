# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Qdrant in the Release file sends no usage reports to its maker. No Docker needed."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parent.parent.parent
_SCRIPT = _ROOT / "scripts" / "release" / "build_release_compose.py"

_spec = importlib.util.spec_from_file_location("build_release_compose_qdrant", _SCRIPT)
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)


@pytest.fixture
def doc() -> dict:
    base_path = _ROOT / "docker-compose.yml"
    return gen.transform(
        yaml.safe_load(base_path.read_text(encoding="utf-8")),
        gen.load_graph_overlays(base_path.parent),
        gen.load_stt_overlay(base_path.parent),
        gen.load_websearch_overlay(base_path.parent),
        gen.load_cleaner_overlay(base_path.parent),
    )


def test_release_file_switches_qdrant_reporting_off(doc):
    assert doc["services"]["qdrant"]["environment"]["QDRANT__TELEMETRY_DISABLED"] == "true"


def test_check_refuses_a_release_file_with_reporting_on(doc):
    assert gen.check(doc) == []
    doc["services"]["qdrant"].pop("environment")
    assert any("QDRANT__TELEMETRY_DISABLED" in p for p in gen.check(doc))
