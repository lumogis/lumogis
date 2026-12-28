# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The Playwright overlay: the browser shares a network with Core only."""

from __future__ import annotations

from pathlib import Path

import yaml

_REPO = Path(__file__).resolve().parents[2]


class _ComposeLoader(yaml.SafeLoader):
    """Compose's own tags (``!reset``, ``!override``) read as plain values."""


def _tagged(loader, suffix, node):
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    return loader.construct_scalar(node)


_ComposeLoader.add_multi_constructor("!", _tagged)


def _compose(path: Path) -> dict:
    return yaml.load(path.read_text(encoding="utf-8"), Loader=_ComposeLoader) or {}


def test_the_browser_is_on_its_own_network_only():
    doc = _compose(_REPO / "docker-compose.playwright.yml")
    assert list(doc["services"]["playwright"]["networks"]) == ["playwright"]
    # The mapping form merges with Core's networks; a list or a tag could replace them.
    assert doc["services"]["orchestrator"]["networks"] == {"playwright": {}}
    assert "!override" not in (_REPO / "docker-compose.playwright.yml").read_text()
    assert not (doc["networks"]["playwright"] or {}).get("internal")


def test_only_core_and_the_browser_join_it():
    joined = set()
    for path in _REPO.glob("docker-compose*.yml"):
        for name, service in (_compose(path).get("services") or {}).items():
            if "playwright" in ((service or {}).get("networks") or []):
                joined.add(name)
    assert joined == {"playwright", "orchestrator"}
