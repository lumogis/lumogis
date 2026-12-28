# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``scripts/check_public_tree.py``: one passing and one failing case per gate."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
CHECK = REPO / "scripts" / "check_public_tree.py"
RUNNER_CHOICE = """${{ fromJSON(vars.CI_RUNNER || '"ubuntu-latest"') }}"""

CLEAN = {
    "LICENSE": "                    GNU AFFERO GENERAL PUBLIC LICENSE\n",
    "NOTICE": "Copyright (C) Example\nSPDX-License-Identifier: AGPL-3.0-only\n",
    "README.md": "[licence](LICENSE)\n",
    ".github/workflows/ci.yml": f"jobs:\n  a:\n    runs-on: {RUNNER_CHOICE}\n",
}


def run_check(
    tmp_path: Path, files: dict[str, str], *args: str
) -> subprocess.CompletedProcess[str]:
    for rel, text in {**CLEAN, **files}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(CHECK), *args, str(tmp_path)], capture_output=True, text=True
    )


def test_clean_tree_passes_every_gate(tmp_path):
    proc = run_check(tmp_path, {})
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize(
    "rel,text,finding",
    [
        ("LICENSE", "MIT License\n", "LICENSE must be the unmodified"),
        ("NOTICE", "Copyright (C) Example\n", "NOTICE must carry"),
        (
            "scripts/x.py",
            "# SPDX-License-" + "Identifier: AGPL-3.0-" + "or-later\n",
            "comment header in scripts/x.py:1",
        ),
        ("premium/engine.py", "x = 1\n", "unclassified directory: premium "),
        ("notes.txt", "x\n", "unclassified file: notes.txt "),
        ("apps/x/y.py", "x = 1\n", "unclassified directory: apps/x "),
        ("docs/guides/LICENSE", "x\n", "unclassified licence file: docs/guides/LICENSE"),
        (
            ".github/workflows/x.yml",
            "jobs:\n  a:\n    runs-on: [self-hosted, box]\n",
            "runs-on label 'self-hosted'",
        ),
        (
            ".github/workflows/x.yml",
            "jobs:\n  a:\n    runs-on: ${{ fromJSON(vars.OTHER || '\"ubuntu-latest\"') }}\n",
            "not statically resolvable",
        ),
        ("docs/guides/a.md", "one\n[x](gone.md)\n", "broken link in docs/guides/a.md:2 "),
        ("orchestrator/x.py", "# https://linear" + ".app/x\n", "Linear URL in orchestrator/x.py:1"),
        ("docs/guides/a.md", "LUM-1\n", "tracker ID in docs/guides/a.md:1"),
    ],
)
def test_gate_refuses(tmp_path, rel, text, finding):
    proc = run_check(tmp_path, {rel: text})
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert finding in proc.stderr


def _or_later() -> str:
    return "AGPL-3.0-" + "or-later"


def test_notice_identifier_and_licence_must_share_a_line(tmp_path):
    notice = "SPDX-License-Identifier:\nAGPL-3.0-only\n"
    proc = run_check(tmp_path, {"NOTICE": notice}, "--only", "licence")
    assert "NOTICE must carry" in proc.stderr


@pytest.mark.parametrize(
    "rel,line",
    [
        ("clients/lumogis-web/node_modules/a/package.json", '{{"license": "{}"}}\n'),
        (".venv/pyproject.toml", 'license = "{}"\n'),
    ],
)
def test_manifests_are_checked_everywhere_but_in_git_ignored_trees(tmp_path, rel, line):
    files = {rel: line.format(_or_later()), ".gitignore": "node_modules/\n.venv/\n"}
    proc = run_check(tmp_path, files, "--only", "licence")
    assert f"in {rel}:1 " in proc.stderr, "a folder that is not a git working copy is read whole"

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    proc = run_check(tmp_path, files)
    assert proc.returncode == 0, proc.stderr


def test_a_working_copy_checks_tracked_and_new_files(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    ignored = {".gitignore": "premium/\n", "premium/engine.py": "x = 1\n"}
    assert run_check(tmp_path, ignored).returncode == 0
    subprocess.run(["git", "add", "-f", "premium"], cwd=tmp_path, check=True)
    assert "unclassified directory: premium " in run_check(tmp_path, ignored).stderr
    proc = run_check(tmp_path, {**ignored, "notes.txt": "x\n"})
    assert "unclassified file: notes.txt " in proc.stderr


@pytest.mark.parametrize(
    "matrix,finding",
    [
        ("{os: [ubuntu-latest, [self-hosted]]}", "matrix value ['self-hosted']"),
        ("{os: [ubuntu-latest, {labels: self-hosted}]}", "matrix value {'labels'"),
        ("{os: [ubuntu-latest, null]}", "matrix value None"),
        ("{os: [ubuntu-latest], include: [{os: [self-hosted]}]}", "matrix value ['self-hosted']"),
        ("{os: [ubuntu-latest], include: '${{ fromJSON(vars.X) }}'}", "is not a list"),
        ("{os: [ubuntu-latest], include: ['${{ fromJSON(vars.X) }}']}", "is not a mapping"),
        ("{os: '${{ fromJSON(vars.X) }}', include: [{os: ubuntu-latest}]}", "matrix value '${{"),
    ],
)
def test_a_matrix_that_cannot_be_read_is_refused(tmp_path, matrix, finding):
    job = f"    strategy:\n      matrix: {matrix}\n    runs-on: ${{{{ matrix.os }}}}\n"
    workflow = "jobs:\n  a:\n" + job
    proc = run_check(tmp_path, {".github/workflows/x.yml": workflow}, "--only", "runners")
    assert proc.returncode == 1
    assert finding in proc.stderr


def test_broken_link_target_is_not_printed(tmp_path):
    proc = run_check(tmp_path, {"docs/guides/a.md": "[x](some-private-name.md)\n"})
    assert proc.returncode == 1
    assert "some-private-name" not in proc.stdout + proc.stderr


def test_only_runs_the_named_gate(tmp_path):
    proc = run_check(tmp_path, {"premium/engine.py": "x = 1\n"}, "--only", "links")
    assert proc.returncode == 0, proc.stderr


def test_a_missing_directory_is_refused(tmp_path):
    proc = subprocess.run(
        [sys.executable, str(CHECK), str(tmp_path / "gone")], capture_output=True, text=True
    )
    assert proc.returncode != 0
