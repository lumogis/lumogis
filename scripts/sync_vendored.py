# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Generate the graph service's vendored copies from Core's canonical files.

``make sync-vendored`` runs this script. ``orchestrator/tests/test_vendored_models_in_sync.py``
imports :func:`expected_text` so the CI gate and the generator can never disagree.

Core's ``orchestrator/`` files are the only hand-edited copies. Each twin gets the
two-line license header of its source, a "DO NOT EDIT" header, and then the rest of
the source. Twins under ``services/lumogis-graph/quality/`` also get one fixed import
rewrite (``IMPORT_REWRITES``), applied only to ``from services.X import`` lines.

Usage::

    python3 scripts/sync_vendored.py          # write every twin
    python3 scripts/sync_vendored.py --check  # write nothing; exit 1 if a twin is stale
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

# (src, dst) repo-relative pairs. The single list of what the graph tree vendors.
VENDORED: tuple[tuple[str, str], ...] = (
    ("orchestrator/models/webhook.py", "services/lumogis-graph/models/webhook.py"),
    ("orchestrator/models/capability.py", "services/lumogis-graph/models/capability.py"),
    (
        "orchestrator/services/entity_constraints.py",
        "services/lumogis-graph/quality/entity_constraints.py",
    ),
    (
        "orchestrator/services/edge_quality.py",
        "services/lumogis-graph/quality/edge_quality.py",
    ),
    (
        "orchestrator/services/deduplication.py",
        "services/lumogis-graph/quality/deduplication.py",
    ),
)

# Core's module path -> the graph tree's. Any other services import is left as it is.
IMPORT_REWRITES: tuple[tuple[str, str], ...] = (
    ("services.entity_constraints", "quality.entity_constraints"),
    ("services.deduplication", "quality.deduplication"),
)

_QUALITY_DIR = "services/lumogis-graph/quality/"
_REWRITABLE_IMPORT = re.compile(
    r"^\s*from\s+services\.(entity_constraints|deduplication)\s+import\b"
)
_BARE_IMPORT = re.compile(r"^\s*import\s+services\.")


def _rewrite_line(line: str) -> str:
    if not _REWRITABLE_IMPORT.match(line):
        return line
    for old, new in IMPORT_REWRITES:
        line = line.replace(f"from {old} import", f"from {new} import", 1)
    return line


def expected_text(repo_root: Path, src: str, dst: str) -> str:
    """Return the exact text the twin ``dst`` must hold for the canonical ``src``."""
    lines = (repo_root / src).read_text(encoding="utf-8").splitlines(keepends=True)
    if len(lines) < 2:
        raise ValueError(f"{src} has fewer than 2 lines")
    if not lines[0].startswith("# SPDX-License-Identifier:"):
        raise ValueError(f"{src} line 1 does not start with '# SPDX-License-Identifier:'")
    body = lines[2:]
    if dst.startswith(_QUALITY_DIR):
        for line in body:
            if _BARE_IMPORT.match(line):
                raise ValueError(
                    f"{src} uses a bare 'import services.x'; use 'from services.x import y' "
                    "so the twin's imports can be rewritten"
                )
        body = [_rewrite_line(line) for line in body]
    return (
        "".join(lines[:2])
        + f"# VENDORED FROM {src} — DO NOT EDIT BY HAND.\n"
        + "# Run `make sync-vendored` after changing the canonical Core copy.\n"
        + "".join(body)
    )


def main(argv: list[str] | None = None, repo_root: Path | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    check = "--check" in args
    root = repo_root if repo_root is not None else Path(__file__).resolve().parent.parent
    stale = 0
    for src, dst in VENDORED:
        if not (root / src).is_file():
            print(f"ERROR: {src} not found", file=sys.stderr)
            return 1
        text = expected_text(root, src, dst)
        target = root / dst
        if check:
            if not target.is_file() or target.read_text(encoding="utf-8") != text:
                print(f"sync-vendored: stale {dst} (run `make sync-vendored`)")
                stale += 1
            continue
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, target)
        print(f"sync-vendored: re-vendored {src} → {dst}")
    return 1 if stale else 0


if __name__ == "__main__":
    raise SystemExit(main())
