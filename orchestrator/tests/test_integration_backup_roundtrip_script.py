# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""scripts/integration-backup-roundtrip.sh — the guard and the shape (LUM-1012).

The round trip itself needs a Docker daemon and is proven live (five consecutive local runs, the
negative controls). What a unit test can pin is what made the lane lie or collide:

* the project-name guard runs before the EXIT trap and before any docker call, so a refused name
  never reaches ``compose down -v``;
* the wipe is a ``down`` plus a checked ``volume rm``, and the stores are proven empty before the
  restore, so the restore assertions cannot pass on the old data;
* the graph read fails loudly, ``up --wait`` is bounded, and the image tags are removed in one
  place.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent.parent
_SCRIPT = _ROOT / "scripts" / "integration-backup-roundtrip.sh"

FAKE_DOCKER = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_DOCKER_LOG"
exit 99
"""


@pytest.fixture
def sandbox(tmp_path):
    """A copy of the script in a tree of its own: ROOT is derived from the script's location, so
    the run's `cp … .env` and workspace folder land here, never in the checkout."""
    root = tmp_path / "tree"
    (root / "scripts").mkdir(parents=True)
    (root / "config").mkdir()
    shutil.copy(_SCRIPT, root / "scripts" / "integration-backup-roundtrip.sh")
    (root / "config" / "test.env.example").write_text("POSTGRES_HOST=localhost\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "docker"
    fake.write_text(FAKE_DOCKER)
    fake.chmod(0o755)
    log = tmp_path / "docker.log"
    log.write_text("")
    return root, bindir, log


def _run(sandbox, project: str | None, **extra: str):
    root, bindir, log = sandbox
    env = {
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "FAKE_DOCKER_LOG": str(log),
        "HOME": str(root),
    }
    if project is not None:
        env["BACKUP_ROUNDTRIP_PROJECT"] = project
    env.update(extra)
    return subprocess.run(
        ["bash", str(root / "scripts" / "integration-backup-roundtrip.sh")],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_refused_project_exits_2_without_touching_docker(sandbox):
    proc = _run(sandbox, "lumogis")
    assert proc.returncode == 2
    assert "lumogis" in proc.stderr and "refusing" in proc.stderr
    assert sandbox[2].read_text() == ""


@pytest.mark.parametrize(
    "name",
    [
        "lumogis-ci-backup-x-1",
        "lumogis-ci-backup-1",
        "lumogis-ci-web-e2e-1-1",
        "lumogis-test-backup2",
    ],
)
def test_ci_project_pattern_is_the_only_other_name(sandbox, name):
    proc = _run(sandbox, name)
    assert proc.returncode == 2, proc.stderr
    assert sandbox[2].read_text() == ""


def test_fake_docker_is_actually_on_path(sandbox):
    """Positive control: a valid name reaches docker, so the empty logs above mean something."""
    proc = _run(sandbox, "lumogis-ci-backup-1-1")
    assert proc.returncode != 0
    assert sandbox[2].read_text().strip() != ""
    # The refused-name tests rely on the guard, not on the fake failing: this one got past it.
    assert "refusing" not in proc.stderr


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("BACKUP_HOST_DIR", "./ai-workspace/backups"),
        ("BACKUP_HOST_DIR", "/srv/household/backups"),
        ("BACKUP_HOST_DIR", "./ai-workspace/backups-test/.."),
        ("WORKSPACE_HOST_DIR", "./ai-workspace"),
        # Compose gets the absolute path as it is, not one inside the checkout.
        ("WORKSPACE_HOST_DIR", "/ai-workspace/workspace-test"),
    ],
)
def test_folder_outside_the_test_folders_is_refused_before_docker(sandbox, name, value):
    """LUM-1226: the run prunes and wipes. No docker call, not even the EXIT trap's cleanup,
    which empties the mounted workspace."""
    proc = _run(sandbox, "lumogis-ci-backup-1-1", **{name: value})
    assert proc.returncode == 2, proc.stderr
    assert "refusing" in proc.stderr and name in proc.stderr
    assert sandbox[2].read_text() == ""


@pytest.mark.parametrize("value", ["", "./ai-workspace/backups-test"])
def test_test_backups_folder_is_accepted(sandbox, value):
    proc = _run(sandbox, "lumogis-ci-backup-1-1", BACKUP_HOST_DIR=value)
    assert "refusing" not in proc.stderr
    assert sandbox[2].read_text().strip() != ""


def test_a_linked_test_workspace_is_refused(sandbox, tmp_path):
    real = tmp_path / "documents"
    real.mkdir()
    (sandbox[0] / "ai-workspace").mkdir()
    (sandbox[0] / "ai-workspace" / "workspace-test").symlink_to(real)
    proc = _run(sandbox, "lumogis-ci-backup-1-1")
    assert proc.returncode == 2, proc.stderr
    assert sandbox[2].read_text() == ""


def test_the_developers_env_file_is_put_back(sandbox):
    env_file = sandbox[0] / ".env"
    env_file.write_text("POSTGRES_PASSWORD=mine\n")
    proc = _run(sandbox, "lumogis-ci-backup-1-1")
    assert proc.returncode != 0
    assert sandbox[2].read_text().strip() != ""
    assert env_file.read_text() == "POSTGRES_PASSWORD=mine\n"
    assert not (sandbox[0] / ".env.roundtrip.local").exists()


def test_an_env_file_left_aside_by_a_killed_run_is_put_back(sandbox):
    root = sandbox[0]
    (root / ".env.roundtrip.local").write_text("POSTGRES_PASSWORD=mine\n")
    shutil.copy(root / "config" / "test.env.example", root / ".env")
    _run(sandbox, "lumogis-ci-backup-1-1")
    assert (root / ".env").read_text() == "POSTGRES_PASSWORD=mine\n"


def test_two_different_env_files_are_refused_and_kept(sandbox):
    root = sandbox[0]
    (root / ".env.roundtrip.local").write_text("POSTGRES_PASSWORD=mine\n")
    (root / ".env").write_text("POSTGRES_PASSWORD=newer\n")
    proc = _run(sandbox, "lumogis-ci-backup-1-1")
    assert proc.returncode == 2, proc.stderr
    assert sandbox[2].read_text() == ""
    assert (root / ".env").read_text() == "POSTGRES_PASSWORD=newer\n"
    assert (root / ".env.roundtrip.local").read_text() == "POSTGRES_PASSWORD=mine\n"


# ---------------------------------------------------------------- shape (static)


def _text() -> str:
    return _SCRIPT.read_text()


def test_script_shape():
    text = _text()
    lines = text.splitlines()

    # The wipe is checked: no `docker volume rm` is swallowed.
    assert not [ln for ln in lines if "docker volume rm" in ln and ln.rstrip().endswith("|| true")]
    assert "docker volume rm" in text

    # `compose stop` never stands in for the removal that precedes the wipe.
    wiped_at = text.index('log "wiped:')
    assert "compose stop" not in text[:wiped_at]

    # Every `up -d --wait` lives inside up_wait().
    occurrences = [m.start() for m in re.finditer(r"up -d --wait", text)]
    assert len(occurrences) == 1
    body_start = text.index("up_wait() {")
    body_end = text.index("\n}\n", body_start)
    assert body_start < occurrences[0] < body_end
    assert "--wait-timeout" in text[body_start:body_end]

    # The graph read does not swallow errors.
    start = text.index("falkor_graph_read_name() {")
    fn = text[start : text.index("\n}\n", start)]
    assert "2>/dev/null || true" not in fn

    # The guard comes before the trap.
    assert text.index("refusing: project must be") < text.index("trap cleanup EXIT")

    # The emptiness assertion sits between the wipe and the restore, and checks the real answers.
    verified = text.index("wipe verified: fixtures absent before restore")
    assert text.index("done\n", text.index("for vol in")) < verified < text.index("restore.sh")
    block = text[text.index("entity_count_wiped=") : verified]
    assert '"404"' in block and "find /workspace -mindepth 1" in block

    # One implementation of "remove this CI project's image tags".
    start = text.index("cleanup() {")
    cleanup = text[start : text.index("\n}\n", start)]
    assert re.search(r'sweep-stale-ci-stacks\.sh"? +--teardown', cleanup.replace("\\\n", ""))
    assert "image rm" not in text

    # No host port is published for this lane any more.
    assert not re.search(r"^\s*export (QDRANT|FALKORDB)_HOST_PORT", text, re.M)
