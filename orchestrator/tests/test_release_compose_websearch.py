# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-56 — the Release compose file carries SearXNG under the ``websearch`` profile.

Off until Settings -> Web search turns it on (that adds ``websearch`` to COMPOSE_PROFILES).
The builder enforces the hardening so a regression in the overlay fails the release
build, not a household's install.
"""

from __future__ import annotations

import copy
import importlib.util
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _ROOT / "scripts" / "release" / "build_release_compose.py"
_EXAMPLE_ENV = _ROOT / "docker" / "release" / "example.env"

_spec = importlib.util.spec_from_file_location("build_release_compose_websearch", _SCRIPT)
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)


def _build_doc() -> dict:
    base_path = _ROOT / "docker-compose.yml"
    base = yaml.safe_load(base_path.read_text(encoding="utf-8"))
    return gen.transform(
        base,
        gen.load_graph_overlays(base_path.parent),
        gen.load_stt_overlay(base_path.parent),
        gen.load_websearch_overlay(base_path.parent),
        gen.load_cleaner_overlay(base_path.parent),
    )


@pytest.fixture(scope="module")
def doc() -> dict:
    return _build_doc()


def test_searxng_is_profiled_pinned_and_unexposed(doc):
    svc = doc["services"]["searxng"]
    assert svc["profiles"] == ["websearch"]
    assert "@sha256:" in svc["image"] and svc["image"].startswith("docker.io/searxng/searxng:")
    assert "ports" not in svc and "env_file" not in svc
    assert svc["networks"] == ["websearch"]
    assert svc["mem_limit"]


def test_searxng_is_hardened_and_reads_its_config_read_only(doc):
    svc = doc["services"]["searxng"]
    assert svc["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in svc["security_opt"]
    assert svc["read_only"] is True
    assert svc["environment"]["LUMOGIS_SEARXNG_SETTINGS_SHA"]
    (mount,) = svc["volumes"]
    assert mount["source"] == "searxng-config" and mount["read_only"] is True


def test_orchestrator_is_on_default_and_websearch_and_nobody_else_is(doc):
    orch = doc["services"]["orchestrator"]
    assert set(orch["networks"]) == {"default", "websearch", "cleaner"}
    on_net = {n for n, s in doc["services"].items() if "websearch" in (s.get("networks") or [])}
    assert on_net == {"orchestrator", "searxng"}
    assert "websearch" in doc["networks"] and "searxng-config" in doc["volumes"]
    assert "searxng-config:/searxng-config" in orch["volumes"]


def test_check_accepts_the_generated_doc(doc):
    assert gen.check(doc) == []


@pytest.mark.parametrize(
    "mutate,needle",
    [
        (lambda s: s.update(ports=["8080:8080"]), "publishes a host port"),
        (lambda s: s.update(env_file=[".env"]), "env_file"),
        (lambda s: s.update(image="docker.io/searxng/searxng:latest"), "not pinned by digest"),
        (lambda s: s.update(image="evil/searxng@sha256:abc"), "image is"),
        (lambda s: s.update(networks=["default"]), "websearch network only"),
        (lambda s: s.pop("mem_limit"), "mem_limit"),
        (lambda s: s.pop("cap_drop"), "cap_drop"),
        (lambda s: s.update(security_opt=[]), "no-new-privileges"),
        (lambda s: s.update(read_only=False), "read-only root"),
        (lambda s: s["environment"].pop("LUMOGIS_SEARXNG_SETTINGS_SHA"), "SETTINGS_SHA"),
        (lambda s: s["volumes"][0].update(read_only=False), "read-only"),
        (lambda s: s.update(profiles=["debug"]), "profile-only"),
    ],
)
def test_check_rejects_a_weakened_searxng(doc, mutate, needle):
    bad = copy.deepcopy(doc)
    mutate(bad["services"]["searxng"])
    problems = gen.check(bad)
    assert any(needle in p for p in problems), problems


def test_example_env_keeps_exactly_one_compose_profiles_line():
    lines = [
        ln
        for ln in _EXAMPLE_ENV.read_text(encoding="utf-8").splitlines()
        if ln.startswith("COMPOSE_PROFILES=")
    ]
    assert lines == ["COMPOSE_PROFILES=stt"]


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker not available")
def test_docker_compose_renders_with_and_without_the_profile(tmp_path):
    assert gen.main(["--check", "--out", str(tmp_path)]) == 0
    base = [
        "docker",
        "compose",
        "-f",
        str(tmp_path / "docker-compose.yml"),
        "--env-file",
        str(tmp_path / "example.env"),
    ]

    def services(profile: str | None) -> set[str]:
        env = {k: v for k, v in os.environ.items() if k != "COMPOSE_PROFILES"}
        if profile:
            env["COMPOSE_PROFILES"] = profile
        out = subprocess.run(
            [*base, "config", "--services"], capture_output=True, text=True, env=env, cwd=tmp_path
        )
        if out.returncode != 0:
            pytest.skip(f"docker compose unavailable here: {out.stderr[:120]}")
        return set(out.stdout.split())

    assert "searxng" not in services(None)
    assert "searxng" in services("websearch")
