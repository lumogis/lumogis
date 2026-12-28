# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The pinned SearXNG image reads the project's settings under the overlay's hardening (LUM-56).

Skipped without docker or without the image in the local cache (CI never pulls a third-party
image just for this). It never contacts a search engine: the container runs with no network,
and ``POST /search`` is only asked for a 200 JSON answer, which proves the project's settings
file was read (JSON output is off in SearXNG's own defaults).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[2]
_OVERLAY = yaml.safe_load((_ROOT / "docker-compose.searxng.yml").read_text())["services"]["searxng"]
_SETTINGS = _ROOT / "config" / "searxng" / "settings.yml"

pytestmark = pytest.mark.skipif(shutil.which("docker") is None, reason="docker not available")


def _docker(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)


@pytest.fixture(scope="module")
def image() -> str:
    ref = _OVERLAY["image"]
    probe = _docker("image", "inspect", ref)
    if probe.returncode != 0:
        pytest.skip(f"{ref} is not in the local image cache")
    return ref


def _run_args(name: str, ref: str) -> list[str]:
    env = dict(_OVERLAY["environment"])
    env["SEARXNG_SECRET"] = "x" * 64
    args = [
        "run", "-d", "--name", name, "--network", "none",
        "--user", _OVERLAY["user"], "--read-only",
        "--security-opt", "no-new-privileges:true", "--cap-drop", "ALL",
        "-v", f"{_SETTINGS}:/lumogis-searxng/settings.yml:ro",
    ]  # fmt: skip
    for tmpfs in _OVERLAY["tmpfs"]:
        args += ["--tmpfs", tmpfs]
    for key, value in env.items():
        args += ["-e", f"{key}={value}"]
    return [*args, ref]


def test_hardened_container_serves_json_from_the_project_settings(image):
    name = f"lumogis-searxng-test-{uuid.uuid4().hex[:8]}"
    try:
        started = _docker(*_run_args(name, image))
        assert started.returncode == 0, started.stderr[-300:]
        deadline = time.monotonic() + 60
        healthy = False
        while time.monotonic() < deadline:
            probe = _docker("exec", name, "wget", "-qO-", "http://127.0.0.1:8080/healthz")
            if probe.returncode == 0:
                healthy = True
                break
            time.sleep(2)
        assert healthy, _docker("logs", name).stdout[-400:]
        out = _docker(
            "exec", name, "wget", "-qO-", "--post-data", "q=test&format=json",
            "http://127.0.0.1:8080/search",
        )  # fmt: skip
        assert out.returncode == 0, out.stderr[-300:]
        body = json.loads(out.stdout)
        assert "results" in body and "unresponsive_engines" in body
    finally:
        _docker("rm", "-f", name)
