# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The built lumogis-cleaner image under its overlay's own hardening and network (LUM-1124).

Skipped without docker or without the image, which `docker compose -f docker-compose.yml -f
docker-compose.cleaner.yml build lumogis-cleaner` makes. ``LUMOGIS_REQUIRE_CLEANER_IMAGE=1`` turns
the skip into a failure (.github/workflows/cleaner-image.yml).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[2]
_SERVICE = yaml.safe_load((_ROOT / "docker-compose.cleaner.yml").read_text(encoding="utf-8"))[
    "services"
]["lumogis-cleaner"]
_NETWORK = yaml.safe_load((_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["networks"][
    "cleaner"
]
IMAGE = os.environ.get("LUMOGIS_CLEANER_IMAGE", _SERVICE["image"])
SENTINEL = "Zebulon Quagmire"

# Runs inside a container on the same network, as Core does. Prints one JSON line.
_ASK = """
import json, sys, urllib.error, urllib.request
path, body = sys.argv[1], sys.stdin.buffer.read() or None
try:
    r = urllib.request.urlopen("http://lumogis-cleaner:8002" + path, body, timeout=90)
except urllib.error.HTTPError as e:
    r = e
except OSError as e:
    print(json.dumps([0, str(e)])); sys.exit()
print(json.dumps([r.status, json.loads(r.read())]))
"""
_REACH = """
import json, socket
out = {}
for name, target in {"address": ("1.1.1.1", 443), "name": ("github.com", 443)}.items():
    try:
        # A name that resolves is a way out already; an IP address has to connect.
        if name == "name":
            socket.getaddrinfo(*target)
        else:
            socket.create_connection(target, 5).close()
        out[name] = True
    except OSError:
        out[name] = False
print(json.dumps(out))
"""


def _docker(*args: str, stdin: str | None = None, timeout: int = 120) -> str:
    done = subprocess.run(
        ["docker", *args], capture_output=True, text=True, input=stdin, timeout=timeout
    )
    assert done.returncode == 0, done.stderr[-500:]
    return done.stdout + (done.stderr if args[0] == "logs" else "")


def _missing(reason: str) -> None:
    if os.environ.get("LUMOGIS_REQUIRE_CLEANER_IMAGE") == "1":
        pytest.fail(reason)
    pytest.skip(reason)


def _hardening() -> list[str]:
    args = ["--user", _SERVICE["user"], "--pids-limit", str(_SERVICE["pids_limit"])]
    args += ["--memory", _SERVICE["mem_limit"].split(":-")[1].rstrip("}")]
    args += ["--read-only"] if _SERVICE["read_only"] else []
    for flag, key in (
        ("--cap-drop", "cap_drop"),
        ("--security-opt", "security_opt"),
        ("--dns", "dns"),
        ("--tmpfs", "tmpfs"),
    ):
        for value in _SERVICE[key]:
            args += [flag, value]
    return args


class Stack:
    """The cleaner on its network, and a neighbour in Core's place."""

    def __init__(self) -> None:
        tag = uuid.uuid4().hex[:8]
        self.net, self.name, self.core = f"cl-net-{tag}", f"cl-{tag}", f"cl-core-{tag}"

    def start(self) -> None:
        internal = ["--internal"] if _NETWORK["internal"] else []
        _docker("network", "create", *internal, self.net)
        _docker(
            "run", "-d", "--name", self.name, "--network", self.net,
            "--network-alias", "lumogis-cleaner", *_hardening(), IMAGE,
        )  # fmt: skip
        # Core is on `default` as well; the neighbour joins the second network after its start.
        _docker("run", "-d", "--name", self.core, "--entrypoint", "sleep", IMAGE, "3600")
        _docker("network", "connect", self.net, self.core)
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            status, body = self.ask("/health")
            if status == 200:
                return
            assert not (isinstance(body, dict) and body.get("status") == "failed"), self.logs()
            time.sleep(2)
        raise AssertionError(self.logs())

    def ask(self, path: str, body: dict | None = None) -> tuple[int, object]:
        stdin = json.dumps(body) if body else ""
        out = _docker("exec", "-i", self.core, "python", "-c", _ASK, path, stdin=stdin)
        status, answer = json.loads(out)
        return status, answer

    def reach(self, container: str) -> dict:
        return json.loads(_docker("exec", container, "python", "-c", _REACH))

    def logs(self) -> str:
        return _docker("logs", self.name)

    def stop(self) -> None:
        for args in (["rm", "-f", self.name, self.core], ["network", "rm", self.net]):
            subprocess.run(["docker", *args], capture_output=True, timeout=60)


@pytest.fixture(scope="module")
def stack():
    if shutil.which("docker") is None:
        _missing("docker not available")
    found = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, timeout=30)
    if found.returncode != 0:
        _missing(f"{IMAGE} is not built")
    running = Stack()
    try:
        running.start()
        yield running
    finally:
        running.stop()


def test_finds_a_name_and_a_number(stack):
    text = f"Please call {SENTINEL} on 0412 345 678."
    status, body = stack.ask("/v1/detect", {"text": text, "names": [SENTINEL]})
    assert status == 200
    found = {(text[i["start"] : i["end"]], i["type"], i["unsure"]) for i in body["items"]}
    assert (SENTINEL, "PERSON", False) in found
    assert ("0412 345 678", "PHONE", False) in found


def test_the_cleaner_cannot_reach_the_internet(stack):
    assert stack.reach(stack.name) == {"address": False, "name": False}


def test_core_keeps_its_way_out(stack):
    """The same probe from the neighbour on both networks: proves that the check can succeed."""
    if stack.reach(stack.core) != {"address": True, "name": True}:
        _missing("this machine itself can't reach the internet directly")


def test_nothing_of_the_text_in_the_logs(stack):
    stack.ask("/v1/detect", {"text": f"{SENTINEL} again", "names": [SENTINEL]})
    stack.ask("/v1/detect", {"text": SENTINEL, "surprise": SENTINEL})
    stack.ask(f"/v1/detect?{SENTINEL.split()[0]}=1", {"text": ""})
    logs = stack.logs()
    assert "ready" in logs and "Zebulon" not in logs and "Quagmire" not in logs


def test_the_longest_text_stays_under_the_memory_ceiling(stack):
    text = ("Anna Berg called 0412 345 678 about the roof at 14 Wattle Street. " * 400)[:20_000]
    status, body = stack.ask("/v1/detect", {"text": text})
    assert status == 200 and len(body["items"]) > 200
    state = json.loads(_docker("inspect", stack.name))[0]
    assert state["RestartCount"] == 0 and not state["State"]["OOMKilled"]
