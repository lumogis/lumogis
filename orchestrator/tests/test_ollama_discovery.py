# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Tests for GET /settings/ollama-discovery response shape (LUM-423)."""

import os
import unittest
from unittest.mock import MagicMock
from unittest.mock import patch


class TestOllamaDiscovery(unittest.TestCase):
    def test_ollama_discovery_includes_embedding_and_default_model(self):
        from services.admin_ollama import build_ollama_discovery

        local_models = [{"name": "llama3.2:3b", "size": 1_000_000}]
        catalog = [{"name": "phi3", "description": "test"}]
        all_models = {
            "llama": {
                "model": "llama3.2:3b",
                "base_url": "http://ollama:11434",
            },
        }
        store = MagicMock()

        with (
            patch("ollama_client.list_local_models", return_value=local_models),
            patch("ollama_client.fetch_catalog", return_value=catalog),
            patch("config.get_all_models_config", return_value=all_models),
            patch("config.get_metadata_store", return_value=store),
            patch("services.default_model._stored_default", return_value="llama"),
            patch("services.default_model._safe_is_enabled", return_value=True),
            patch.dict(os.environ, {"EMBEDDING_MODEL": "nomic-embed-text"}),
        ):
            response = build_ollama_discovery()

        self.assertIn("embedding_model", response)
        self.assertIn("default_model", response)
        self.assertEqual(response["embedding_model"], "nomic-embed-text")
        self.assertEqual(response["default_model"], "llama")
        # Gemma's tag is there also while the list leaves it out, for the page's Use button.
        self.assertEqual(
            response["alias_map"],
            {"llama3.2:3b": "llama", "gemma4:12b-it-qat": "gemma-standard"},
        )
        self.assertEqual(len(response["local"]), 1)
        self.assertIn("display_name", response["local"][0])
        self.assertFalse(response["catalog"][0]["installed"])


# ── LUM-1061: fit rule, suggestions ──────────────────────────────────

import pytest  # noqa: E402

from services import admin_ollama as ao  # noqa: E402

GIB = 1 << 30


@pytest.mark.parametrize(
    ("needed", "expected"),
    [
        (8 * GIB, "fits"),  # exactly 80 % of a 10 GiB budget
        (8 * GIB + 1, "tight"),
        (10 * GIB, "tight"),
        (10 * GIB + 1, "too_big"),
    ],
)
def test_model_fit_boundaries(needed, expected) -> None:
    assert ao.model_fit(needed, 14 * GIB) == expected


def test_model_fit_no_budget_is_too_big() -> None:
    assert ao.model_fit(1, 4 * GIB) == "too_big"


def test_model_fit_unknown_is_none() -> None:
    assert ao.model_fit(GIB, None) is None
    assert ao.model_fit(None, 16 * GIB) is None


def test_fit_matches_measured_models() -> None:
    """LUM-1008: 2.7 GiB to load the 3B (2.0 GB file), 5.3 GiB for the 8B (4.9 GB
    file), and Ollama refuses the 8B on an 8 GB machine (7.7 GiB reported)."""
    small = ao.memory_needed(2_000_000_000)
    large = ao.memory_needed(4_900_000_000)
    assert small >= 2.7 * GIB
    assert large >= 5.3 * GIB
    eight_gb = int(7.7 * GIB)
    sixteen_gb = int(15.6 * GIB)
    assert ao.model_fit(small, eight_gb) == "fits"
    assert ao.model_fit(large, eight_gb) == "too_big"
    assert ao.model_fit(large, sixteen_gb) == "fits"


def test_memory_needed() -> None:
    assert ao.memory_needed(2_000_000_000) == 2_000_000_000 + 2**30
    assert ao.memory_needed(None) is None
    assert ao.memory_needed(0) is None


def test_suggested_models_are_sane() -> None:
    assert len(ao.SUGGESTED_MODELS) == 4
    for s in ao.SUGGESTED_MODELS:
        assert s.size_bytes > 0
        base, _, tag = s.name.partition(":")
        assert base and tag
        assert "recommend" not in s.description.lower()


def test_suggestion_display_name() -> None:
    assert ao.friendly_model_name("llama3.2:3b") == "Llama 3.2 · 3B"
    assert ao.friendly_model_name("phi3:latest") == "Phi 3"
    assert ao.friendly_model_name("phi3") == "Phi 3"


def _discover(monkeypatch, local, total):
    monkeypatch.setattr("ollama_client.list_local_models", lambda: [dict(m) for m in local])
    monkeypatch.setattr("ollama_client.fetch_catalog", lambda: [])
    monkeypatch.setattr("config.get_all_models_config", lambda: {})
    monkeypatch.setattr("services.default_model._stored_default", lambda: None)
    monkeypatch.setattr("services.graph_status.total_memory_bytes", lambda: total)
    return ao.build_ollama_discovery()


def test_discovery_adds_fit_per_local_model(monkeypatch) -> None:
    body = _discover(
        monkeypatch,
        [
            {"name": "llama3.2:3b", "size": 2_000_000_000},
            {"name": "llama3.1:8b", "size": 4_900_000_000},
        ],
        int(7.7 * GIB),
    )
    assert body["machine_memory_bytes"] == int(7.7 * GIB)
    by = {m["name"]: m for m in body["local"]}
    assert by["llama3.2:3b"]["fit"] == "fits"
    assert by["llama3.2:3b"]["memory_needed_bytes"] == 2_000_000_000 + GIB
    assert by["llama3.2:3b"]["display_name"] == "Llama 3.2 · 3B"
    assert by["llama3.1:8b"]["fit"] == "too_big"


def test_discovery_suggestions_are_the_four_with_installed_by_exact_tag(monkeypatch) -> None:
    body = _discover(monkeypatch, [{"name": "qwen3:8b", "size": 1}], 16 * GIB)
    names = [s["name"] for s in body["suggestions"]]
    assert names == [
        "gemma4:12b-it-qat",
        "qwen3:4b",
        "gemma3:4b",
        "llama3.1:8b",
    ]
    assert body["suggestions"][1]["installed"] is False
    body = _discover(monkeypatch, [{"name": "qwen3:4b", "size": 1}], 16 * GIB)
    assert body["suggestions"][1]["installed"] is True
    assert all(s["fit"] for s in body["suggestions"])


def test_discovery_memory_unknown_omits_fit(monkeypatch) -> None:
    from models.api_v1 import OllamaDiscoveryResponse

    body = _discover(monkeypatch, [{"name": "llama3.2:3b", "size": 2_000_000_000}], None)
    dumped = OllamaDiscoveryResponse.model_validate(body).model_dump(exclude_none=True)
    assert "machine_memory_bytes" not in dumped
    assert "fit" not in dumped["local"][0]
    assert dumped["local"][0]["size"] == 2_000_000_000
    assert all("fit" not in s and s["size_bytes"] > 0 for s in dumped["suggestions"])


if __name__ == "__main__":
    unittest.main()
