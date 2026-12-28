# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Subprocess tests for scripts/pip_audit_allowlist.py (the fail-closed pip-audit allowlist)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "pip_audit_allowlist.py"

CVE = "CVE-2026-137940"
GHSA = "GHSA-rr9w-vmjp-9cg9"
CORE = "orchestrator/requirements-core.txt"


def _vuln(id_: str = CVE, aliases: tuple[str, ...] = (GHSA,), fixes: tuple[str, ...] = ()) -> dict:
    return {
        "id": id_,
        "aliases": list(aliases),
        "fix_versions": list(fixes),
        "description": "d",
    }


def _dep(*vulns: dict, name: str = "pillow", version: str = "13.0.0") -> dict:
    return {"name": name, "version": version, "vulns": list(vulns)}


CLEAN = _dep(name="fastapi", version="1.0.0")


def _run(
    tmp_path: Path,
    *deps: dict,
    today: str = "2026-12-23",
    requirements: str = CORE,
    source: dict[str, str] | None = None,
    raw: str | None = None,
    root: Path | None = None,
) -> subprocess.CompletedProcess:
    if root is None:
        root = tmp_path / "repo"
        for rel, text in {"orchestrator/main.py": "import os\n", **(source or {})}.items():
            f = root / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
    report = tmp_path / "report.json"
    report.write_text(raw if raw is not None else json.dumps({"dependencies": [CLEAN, *deps]}))
    cmd = [sys.executable, str(SCRIPT), str(root), requirements, str(report), "--today", today]
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


# --- positive -------------------------------------------------------------------------------


@pytest.mark.parametrize("vuln", [_vuln(), _vuln(GHSA, (CVE,))], ids=["cve-first", "ghsa-first"])
@pytest.mark.parametrize("requirements", [CORE, "orchestrator/requirements.txt"])
def test_known_pillow_advisory_is_allowlisted(tmp_path, vuln, requirements):
    r = _run(tmp_path, _dep(vuln), requirements=requirements)
    assert r.returncode == 0, r.stderr
    assert "allowlisted pillow 13.0.0" in r.stderr
    assert "review by 2027-01-16" in r.stderr


def test_review_by_boundary_inclusive(tmp_path):
    assert _run(tmp_path, _dep(_vuln()), today="2027-01-16").returncode == 0


def test_real_core_source_does_not_use_the_affected_module(tmp_path):
    r = _run(tmp_path, _dep(_vuln()), root=REPO)
    assert r.returncode == 0, r.stderr


def test_tests_and_venvs_are_not_scanned(tmp_path):
    source = {
        "orchestrator/tests/test_x.py": "ImageMath",
        "orchestrator/.venv/lib/PIL/ImageMath.py": "ImageMath",
    }
    assert _run(tmp_path, _dep(_vuln()), source=source).returncode == 0


# --- negative -------------------------------------------------------------------------------


def test_expired_entry_fails(tmp_path):
    r = _run(tmp_path, _dep(_vuln()), today="2027-01-17")
    assert r.returncode == 1
    assert "review_by 2027-01-16 passed" in r.stderr


def test_listed_fix_fails(tmp_path):
    r = _run(tmp_path, _dep(_vuln(fixes=("13.1.0",))))
    assert r.returncode == 1
    assert "a fix is listed" in r.stderr


@pytest.mark.parametrize("version", ["13.0.1", "13.1.0", "13.0.0.post1", "13.0", "13.0.0\n", ""])
def test_other_version_fails(tmp_path, version):
    r = _run(tmp_path, _dep(_vuln(), version=version))
    assert r.returncode == 1
    assert "is not a plain release" in r.stderr


def test_second_advisory_on_pillow_fails(tmp_path):
    r = _run(tmp_path, _dep(_vuln(), _vuln("CVE-2026-1", ())))
    assert r.returncode == 1
    assert "still reports after allowlist: pillow 13.0.0 CVE-2026-1\n" in r.stderr


@pytest.mark.parametrize("vuln", [_vuln(aliases=(GHSA, "PYSEC-2027-1")), _vuln(CVE + "0", ())])
def test_unreviewed_id_or_alias_fails(tmp_path, vuln):
    r = _run(tmp_path, _dep(vuln))
    assert r.returncode == 1
    assert "ids not covered" in r.stderr


def test_other_package_fails(tmp_path):
    assert _run(tmp_path, _dep(_vuln(), name="pillow-simd")).returncode == 1


def test_other_requirements_file_fails(tmp_path):
    r = _run(tmp_path, _dep(_vuln()), requirements="stack-control/requirements.txt")
    assert r.returncode == 1
    assert "is not covered by the entry" in r.stderr


@pytest.mark.parametrize(
    "line",
    [
        "from PIL import ImageMath\n",
        "import PIL.ImageMath as m\n",
        "x = PIL.ImageMath.lambda_eval\n",
        "from PIL import _imagingmath\n",
    ],
)
def test_use_of_the_affected_module_fails(tmp_path, line):
    r = _run(tmp_path, _dep(_vuln()), source={"orchestrator/services/x.py": line})
    assert r.returncode == 1
    assert "orchestrator/services/x.py matches " in r.stderr


def test_missing_source_root_fails_closed(tmp_path):
    (tmp_path / "empty").mkdir()
    r = _run(tmp_path, _dep(_vuln()), root=tmp_path / "empty")
    assert r.returncode == 1
    assert "fail closed" in r.stderr


def test_report_without_findings_fails_closed(tmp_path):
    r = _run(tmp_path)
    assert r.returncode == 1
    assert "the report has no findings" in r.stderr


def test_unaudited_package_fails(tmp_path):
    r = _run(tmp_path, _dep(_vuln()), {"name": "private-pkg", "skip_reason": "not on PyPI"})
    assert r.returncode == 1
    assert "private-pkg (not audited" in r.stderr


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "not json",
        "[]",
        "{}",
        '{"dependencies": null}',
        '{"dependencies": []}',
        '{"dependencies": [{"name": "pillow", "version": "13.0.0"}]}',
        '{"dependencies": [{"name": "pillow", "version": "13.0.0", "vulns": [{"id": "CVE-1"}]}]}',
    ],
)
def test_malformed_report_fails_closed(tmp_path, raw):
    r = _run(tmp_path, raw=raw)
    assert r.returncode == 1
    assert "fail closed" in r.stderr
