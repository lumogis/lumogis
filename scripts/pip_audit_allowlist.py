#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Fail-closed allowlist for ``pip-audit -f json`` (called by scripts/audit_local.sh).

Usage::

    python3 scripts/pip_audit_allowlist.py <repo_root> <requirements_file> <audit_json> [--today YYYY-MM-DD]

``<requirements_file>`` is the audited file, relative to ``<repo_root>``. A finding is suppressed only
when EVERY condition of an ``ALLOWLIST`` entry holds (see ``entry_applies``). Anything left over, a
package pip-audit could not audit, a report without findings (the script is only called when pip-audit
failed) or one that cannot be read makes the script exit 1. All output goes to stderr; stdout is unused.

An entry is only for an advisory without a fixed release; when a fix exists, upgrade instead. Every
entry must carry a ``review_by`` date: past it, the gate fails until someone re-checks upstream. The npm
counterpart is scripts/npm_audit_allowlist.py.

``--today`` exists for tests only; audit_local.sh never passes it.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AllowEntry:
    # Every id the advisory is known by. A finding with any other id or alias is not suppressed.
    ids: frozenset[str]
    package: str
    max_version: tuple[int, int, int]
    # Requirements files (relative to the repo root) in which the finding may be suppressed.
    requirements: frozenset[str]
    # The entry lapses when this matches in a Python file under ``source_root`` (tests excluded).
    # Installed dependencies are not scanned; check them by hand when adding or renewing an entry.
    source_root: str
    forbidden_pattern: str
    review_by: datetime.date
    rationale: str
    removal_condition: str


ALLOWLIST: tuple[AllowEntry, ...] = (
    AllowEntry(
        ids=frozenset({"CVE-2026-137940", "GHSA-rr9w-vmjp-9cg9"}),
        package="pillow",
        max_version=(13, 0, 0),
        requirements=frozenset(
            {"orchestrator/requirements.txt", "orchestrator/requirements-core.txt"}
        ),
        source_root="orchestrator",
        forbidden_pattern=r"\b(ImageMath|_imagingmath)\b",
        review_by=datetime.date(2027, 1, 16),
        rationale=(
            "no fixed release exists; the crash needs an ImageMath divide or modulo, and Core never "
            "uses ImageMath"
        ),
        removal_condition="a Pillow release above 13.0.0 is published",
    ),
)

_SKIP_DIRS = {"__pycache__", "node_modules", "tests", "venv"}


def parse_ver(v: object) -> tuple[int, int, int] | None:
    m = re.fullmatch(r"([0-9]+)\.([0-9]+)\.([0-9]+)", v) if isinstance(v, str) else None
    if not m:
        return None
    return int(m[1]), int(m[2]), int(m[3])


def normalise(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _raise(err: OSError) -> None:
    raise err


def source_match(source_root: Path, pattern: str) -> Path | None:
    """First Python file under ``source_root`` that matches ``pattern``, tests and venvs excluded.

    A missing or unreadable folder raises, so the caller fails closed instead of passing vacuously.
    """
    if not source_root.is_dir():
        raise FileNotFoundError(f"source root not found: {source_root}")
    for folder, dirs, files in os.walk(source_root, onerror=_raise):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS and not d.startswith("."))
        for name in sorted(files):
            path = Path(folder) / name
            if name.endswith(".py") and re.search(
                pattern, path.read_text(encoding="utf-8", errors="replace")
            ):
                return path
    return None


def entry_applies(
    entry: AllowEntry,
    version: object,
    vuln: dict,
    requirements: str,
    repo_root: Path,
    today: datetime.date,
) -> tuple[bool, str]:
    """All-of check for a finding on ``entry.package``. ``reason`` is the first failed condition."""
    # 1. Exactly this advisory: every id and alias is one we reviewed.
    unknown = {vuln["id"], *vuln["aliases"]} - entry.ids
    if unknown:
        return False, f"ids not covered by the entry: {', '.join(sorted(unknown))}"

    # 2. In a requirements file the review covered.
    if requirements not in entry.requirements:
        return False, f"{requirements} is not covered by the entry"

    # 3. At or below max_version.
    ver = parse_ver(version)
    if ver is None or ver > entry.max_version:
        return False, (
            f"version {version!r} is not a plain release at or below "
            f"{'.'.join(map(str, entry.max_version))}"
        )

    # 4. pip-audit lists no fixed release.
    if vuln["fix_versions"] != []:
        return False, f"a fix is listed ({vuln['fix_versions']}) — upgrade and remove the entry"

    # 5. Not expired.
    if today > entry.review_by:
        return False, (
            f"review_by {entry.review_by.isoformat()} passed — re-check upstream; "
            f"remove the entry when {entry.removal_condition}"
        )

    # 6. The affected module is not used.
    hit = source_match(repo_root / entry.source_root, entry.forbidden_pattern)
    if hit is not None:
        return False, f"{hit.relative_to(repo_root)} matches {entry.forbidden_pattern}"

    return True, ""


def check(repo_root: Path, requirements: str, report: dict, today: datetime.date) -> list[str]:
    """Findings that stay red, as printable strings."""
    if not any(dep.get("vulns") for dep in report["dependencies"]):
        raise ValueError("the report has no findings, but pip-audit failed")
    left: list[str] = []
    for dep in report["dependencies"]:
        name = dep["name"]
        if "skip_reason" in dep:
            left.append(f"{name} (not audited: {dep['skip_reason']})")
            continue
        for vuln in dep["vulns"]:
            label = f"{name} {dep['version']} {vuln['id']}"
            applied = False
            for entry in ALLOWLIST:
                if normalise(name) != entry.package:
                    continue
                applied, reason = entry_applies(
                    entry, dep["version"], vuln, requirements, repo_root, today
                )
                if applied:
                    print(
                        f"audit_local: allowlisted {label} "
                        f"(review by {entry.review_by.isoformat()}): {entry.rationale}",
                        file=sys.stderr,
                    )
                    break
                print(f"audit_local: {label} — NOT allowlisted: {reason}", file=sys.stderr)
            if not applied:
                left.append(label)
    return left


def main(argv: list[str]) -> int:
    args = list(argv)
    today = datetime.date.today()
    if "--today" in args:
        i = args.index("--today")
        raw = args[i + 1] if i + 1 < len(args) else ""
        try:
            today = datetime.date.fromisoformat(raw)
        except ValueError:
            print(f"audit_local: invalid --today value {raw} (expected YYYY-MM-DD)", file=sys.stderr)
            return 2
        del args[i : i + 2]
        print("audit_local: --today override in effect (tests only)", file=sys.stderr)
    if len(args) != 3:
        print(
            "usage: pip_audit_allowlist.py <repo_root> <requirements_file> <audit_json> "
            "[--today YYYY-MM-DD]",
            file=sys.stderr,
        )
        return 2

    try:
        report = json.loads(Path(args[2]).read_text(encoding="utf-8"))
        left = check(Path(args[0]), args[1], report, today)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as err:
        print(
            f"audit_local: could not check the pip-audit report (fail closed): {err!r}",
            file=sys.stderr,
        )
        return 1

    if left:
        print(
            "audit_local: pip-audit still reports after allowlist: " + ", ".join(left),
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
