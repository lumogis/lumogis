# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The path gates that decide whether a check runs on a pull request.

A gate that misses a change leaves a required check green without testing anything, so each
one must see a moved file and a non-ASCII name, and must fail when git does.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]

# script -> (a folder it watches, the output that is "true" when the check must run)
GATES = {
    "backup-integration": ("scripts/backup", "should_run"),
    "changelog": ("orchestrator", "should_run"),
    "doctor-integration": ("scripts/doctor", "should_run"),
    "openapi-check": ("orchestrator", "should_run"),
    "overlay-e2e": ("clients/lumogis-search", "should_run"),
    "security-audit": ("orchestrator", "should_run"),
    "web-checks": ("clients/lumogis-web", "should_run"),
    "web-docker-build": ("clients/lumogis-web", "should_build"),
    "web-e2e": ("orchestrator", "should_run"),
}
LOCAL = "check-changelog-touched"
BAD_SHA = "0" * 40


def git(repo: Path, *args: str) -> str:
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args]
    done = subprocess.run(cmd, cwd=repo, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def pull_request(repo: Path, folder: str, change: str) -> str:
    """Two commits; returns the base. The head commit makes `change`."""
    git(repo, "init", "-q")
    watched = repo / folder / "a.py"
    watched.parent.mkdir(parents=True)
    watched.write_text("x = 1\n" * 20)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    base = git(repo, "rev-parse", "HEAD")
    if change == "moved":
        (repo / "elsewhere").mkdir()
        git(repo, "mv", f"{folder}/a.py", "elsewhere/a.py")
    else:
        name = f"{folder}/é.py" if change == "non-ascii" else "elsewhere.txt"
        (repo / name).write_text("y = 2\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "head")
    return base


@pytest.mark.parametrize("change", ["moved", "non-ascii", "unrelated", "bad sha"])
@pytest.mark.parametrize("gate", [*GATES, LOCAL])
def test_path_gate(tmp_path, gate, change):
    local = gate == LOCAL
    folder, key = ("orchestrator", "") if local else GATES[gate]
    script = f"scripts/{gate}.sh" if local else f".github/scripts/{gate}-paths.sh"
    if not (REPO / script).is_file():
        pytest.skip(f"{script} is not in this tree")
    repo = tmp_path / "repo"
    repo.mkdir()
    base = pull_request(repo, folder, change)
    for rel in (script, "scripts/changelog-gate-paths.txt"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, repo / rel)
    if change == "bad sha":
        base = BAD_SHA
    output = tmp_path / "output"
    done = subprocess.run(
        ["bash", script, *([base] if local else [])],
        cwd=repo,
        env={
            **os.environ,
            "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_OUTPUT": str(output),
            "BASE_SHA": base,
            "HEAD_SHA": git(repo, "rev-parse", "HEAD"),
            "CHANGELOG_GATE_PR_BODY": "",
        },
        capture_output=True,
        text=True,
    )
    runs = change != "unrelated"
    if change == "bad sha":
        assert done.returncode != 0
    elif local:
        assert done.returncode == int(runs), done.stderr
    else:
        assert done.returncode == 0, done.stderr
        assert output.read_text() == f"{key}={str(runs).lower()}\n"


@pytest.mark.parametrize("gate", [*GATES, LOCAL])
def test_path_gate_fails_when_git_diff_does(tmp_path, gate):
    """A commit that exists can still fail to diff; that is not "nothing changed"."""
    local = gate == LOCAL
    folder, _ = ("orchestrator", "") if local else GATES[gate]
    script = f"scripts/{gate}.sh" if local else f".github/scripts/{gate}-paths.sh"
    if not (REPO / script).is_file():
        pytest.skip(f"{script} is not in this tree")
    repo = tmp_path / "repo"
    repo.mkdir()
    base = pull_request(repo, folder, "unrelated")
    for rel in (script, "scripts/changelog-gate-paths.txt"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, repo / rel)
    real = shutil.which("git")
    fake = tmp_path / "bin" / "git"
    fake.parent.mkdir()
    fake.write_text(
        f'#!/usr/bin/env bash\ncase " $* " in *" diff "*) exit 128 ;; esac\nexec "{real}" "$@"\n'
    )
    fake.chmod(0o755)
    done = subprocess.run(
        ["bash", script, *([base] if local else [])],
        cwd=repo,
        env={
            **os.environ,
            "PATH": f"{fake.parent}{os.pathsep}{os.environ['PATH']}",
            "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_OUTPUT": str(tmp_path / "output"),
            "BASE_SHA": base,
            "HEAD_SHA": git(repo, "rev-parse", "HEAD"),
        },
        capture_output=True,
    )
    assert done.returncode != 0
