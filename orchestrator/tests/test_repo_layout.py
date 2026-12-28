# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Static guards for the repository layout.

Single responsibility: the layout cannot drift silently. The root holds only the
compose files for running Lumogis, test and CI compose files live in
``tests/compose/``, no path is named "premium", and every literal ``COMPOSE_FILE``
value inside a compose file names files that exist.

Tracked paths are read from git: a household's own untracked, gitignored files
(``docker-compose.override.yml``, local policy fixtures) never fail these tests.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from tests._compose_helpers import find_repo_root
from tests._compose_helpers import load_compose

_ROOT = find_repo_root()

_ROOT_COMPOSE = {
    "docker-compose.yml",
    "docker-compose.activepieces.yml",
    "docker-compose.cleaner.yml",
    "docker-compose.dev.yml",
    "docker-compose.egress.yml",
    "docker-compose.falkordb.yml",
    "docker-compose.ghcr.yml",
    "docker-compose.gpu.yml",
    "docker-compose.graph.yml",
    "docker-compose.litellm.yml",
    "docker-compose.playwright.yml",
    "docker-compose.searxng.yml",
    "docker-compose.stt.yml",
    "docker-compose.override.yml.linux",
    "docker-compose.override.yml.macos",
    "docker-compose.override.yml.windows",
}

_TEST_COMPOSE = {
    "tests/compose/docker-compose.backup-roundtrip.falkordb.yml",
    "tests/compose/docker-compose.backup-roundtrip.yml",
    "tests/compose/docker-compose.egress-containment-test.yml",
    "tests/compose/docker-compose.egress-guard-test.yml",
    "tests/compose/docker-compose.egress-imap-test.yml",
    "tests/compose/docker-compose.mock-capability.yml",
    "tests/compose/docker-compose.paperless-test.yml",
    "tests/compose/docker-compose.parity-graph.yml",
    "tests/compose/docker-compose.parity.yml",
    "tests/compose/docker-compose.public-rc-stack.yml",
    "tests/compose/docker-compose.test-doctor.yml",
    "tests/compose/docker-compose.test-policy-adversarial-envfile.yml",
    "tests/compose/docker-compose.test-policy-adversarial.yml",
    "tests/compose/docker-compose.test-policy-community-capability.yml",
    "tests/compose/docker-compose.test-policy-community-egress-violation.yml",
    "tests/compose/docker-compose.test-policy-name-squat.yml",
    "tests/compose/docker-compose.test.yml",
    "tests/compose/docker-compose.web-e2e-ci.yml",
    "tests/compose/docker-compose.web-e2e-fresh.yml",
    "tests/compose/docker-compose.web-e2e-ollama-ci.yml",
}


def _tracked_paths() -> list[str] | None:
    """Repo-relative tracked paths, or None when git cannot list this tree."""
    # ".git" is a file in a worktree and a folder in a clone.
    if shutil.which("git") is None or not (_ROOT / ".git").exists():
        return None
    run = subprocess.run(["git", "-C", str(_ROOT), "ls-files", "-z"], capture_output=True)
    if run.returncode != 0:
        return None
    return [p for p in run.stdout.decode().split("\0") if p]


def _compose_paths(folder: str) -> set[str]:
    """Compose files directly in ``folder`` ("" is the root), as repo-relative paths."""
    prefix = f"{folder}/" if folder else ""
    tracked = _tracked_paths()
    if tracked is not None:
        return {
            p
            for p in tracked
            if p.startswith(f"{prefix}docker-compose") and "/" not in p[len(prefix) :]
        }
    return {
        f"{prefix}{f.name}"
        for f in (_ROOT / folder).glob("docker-compose*")
        if f.name != "docker-compose.override.yml" and "local" not in f.name
    }


def test_root_compose_set_is_pinned():
    assert _compose_paths("") == _ROOT_COMPOSE, (
        "test and CI compose files go in tests/compose/ (see tests/compose/README.md); "
        "a compose file for households goes at the root and is added here"
    )


def test_tests_compose_holds_the_moved_files():
    assert _compose_paths("tests/compose") == _TEST_COMPOSE
    readme = (_ROOT / "tests/compose/README.md").read_text(encoding="utf-8")
    assert [p for p in sorted(_TEST_COMPOSE) if f"`{p}`" not in readme] == []
    for path in sorted(_TEST_COMPOSE):
        assert "include" not in load_compose(_ROOT / path), (
            f"{path}: a file in tests/compose/ must not include: another file; list "
            "docker-compose.yml first at the caller (the policy checker resolves include: "
            "against the file's own folder)"
        )


def test_no_tracked_path_says_premium():
    tracked = _tracked_paths()
    if tracked is None:
        pytest.skip(
            "needs a git checkout: untracked runtime and household files would give false failures"
        )
    # The one exception is the decision record that retired the word.
    allowed = {"docs/decisions/311-lum-855-premium-wording-retired.md"}
    assert [p for p in tracked if "premium" in p.lower() and p not in allowed] == []


def _environment(service: dict) -> dict:
    env = service.get("environment") or {}
    if isinstance(env, list):
        return dict(item.split("=", 1) for item in env if "=" in item)
    return env


def test_compose_file_env_values_name_existing_files():
    checked = 0
    for path in sorted(_compose_paths("") | _compose_paths("tests/compose")):
        if not path.endswith(".yml"):
            continue
        for name, service in (load_compose(_ROOT / path).get("services") or {}).items():
            value = _environment(service or {}).get("COMPOSE_FILE")
            if value is None or "${" in str(value):
                continue
            missing = [e for e in str(value).split(":") if not Path(_ROOT / e).is_file()]
            assert missing == [], f"{path}: {name} COMPOSE_FILE names missing files {missing}"
            checked += 1
    assert checked >= 4, "no literal COMPOSE_FILE value was checked"
