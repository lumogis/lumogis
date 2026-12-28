# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The Release file's text cleaner: no way out, no secret, nobody else on its network (LUM-1124)."""

from __future__ import annotations

import copy

import pytest
import yaml
from tests.test_release_compose_websearch import _ROOT
from tests.test_release_compose_websearch import _build_doc
from tests.test_release_compose_websearch import gen


@pytest.fixture(scope="module")
def doc() -> dict:
    return _build_doc()


def test_the_generated_file_is_accepted(doc):
    assert gen.check(doc) == []
    svc = doc["services"]["lumogis-cleaner"]
    assert svc["image"] == "ghcr.io/lumogis/lumogis-cleaner:${LUMOGIS_VERSION:-release}"
    assert svc["profiles"] == ["cleaner"] and "build" not in svc
    assert doc["networks"]["cleaner"] == {"internal": True, "enable_ipv6": False}


@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        (lambda d, s: s.update(ports=["8002:8002"]), "ports"),
        (lambda d, s: s.update(env_file=".env"), "env_file"),
        (lambda d, s: s.update(environment={"A": "b"}), "environment"),
        (lambda d, s: s.update(volumes=["qdrant_data:/x"]), "volumes"),
        (lambda d, s: s.update(network_mode="host"), "network_mode"),
        (lambda d, s: s.update(extra_hosts=["a:host-gateway"]), "extra_hosts"),
        (lambda d, s: s.update(networks=["cleaner", "default"]), "cleaner network only"),
        (lambda d, s: s.pop("networks"), "cleaner network only"),
        (lambda d, s: d["networks"].update(cleaner={}), "internal: true"),
        (lambda d, s: d["networks"]["cleaner"].pop("enable_ipv6"), "enable_ipv6"),
        (lambda d, s: d["services"]["caddy"].update(networks=["default", "cleaner"]), "members"),
        (lambda d, s: d["services"]["orchestrator"]["networks"].pop("cleaner"), "members"),
        (lambda d, s: d["services"]["orchestrator"]["networks"].pop("default"), "default network"),
        (lambda d, s: d["networks"]["cleaner"].update(external=True), "no more"),
        (
            lambda d, s: d["services"]["caddy"].update(network_mode="service:lumogis-cleaner"),
            "members",
        ),
        (lambda d, s: s.update(volumes_from=["orchestrator"]), "volumes_from"),
        (lambda d, s: s.update(pid="host"), "pid"),
        (lambda d, s: s.pop("dns"), "dns"),
        (lambda d, s: s.pop("mem_limit"), "mem_limit"),
        (lambda d, s: s.pop("pids_limit"), "pids_limit"),
        (lambda d, s: s.update(user="0:0"), "user 1001"),
        (lambda d, s: s.pop("cap_drop"), "capability"),
        (lambda d, s: s.update(cap_add=["NET_ADMIN"]), "cap_add"),
        (lambda d, s: s.update(privileged=True), "capability"),
        (lambda d, s: s.update(security_opt=[]), "no-new-privileges"),
        (lambda d, s: s.update(read_only=False), "read-only root"),
        (lambda d, s: s.pop("profiles"), "must sit under profiles"),
        (lambda d, s: s.update(image="evil/cleaner"), "image is"),
        (lambda d, s: d["services"].pop("lumogis-cleaner"), "missing"),
    ],
)
def test_check_rejects_a_weakened_cleaner(doc, mutate, needle):
    bad = copy.deepcopy(doc)
    mutate(bad, bad["services"]["lumogis-cleaner"])
    assert any(needle in p for p in gen.check(bad)), gen.check(bad)


def test_memory_ceiling_fits_the_floor_core_asks_for():
    """8 GB for Lumogis, this ceiling and 1 GB to spare make the 14 GB of the Settings page."""
    from services.text_cleaner_toggle import CLEANER_MIN_TOTAL_MEMORY_BYTES

    overlay = yaml.safe_load((_ROOT / "docker-compose.cleaner.yml").read_text(encoding="utf-8"))
    assert overlay["services"]["lumogis-cleaner"]["mem_limit"] == "${TEXT_CLEANER_MEM_LIMIT:-5g}"
    assert CLEANER_MIN_TOTAL_MEMORY_BYTES == (8 + 5 + 1) * 1024**3
