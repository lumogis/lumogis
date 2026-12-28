# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Where published files live, for tests that read docs."""

from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def shipped_markdown() -> list[tuple[Path, Path]]:
    """``(file, link_base)`` for published Markdown, decision records excluded."""
    found: dict[Path, Path] = {}
    for path in [*REPO.glob("*.md"), *(REPO / "docs").rglob("*.md")]:
        rel = path.relative_to(REPO).as_posix()
        # CLAUDE.local.md is a local, ignored file, not part of the tree.
        if rel.startswith("docs/decisions/") or rel == "CLAUDE.local.md":
            continue
        found[path] = path.parent
    return sorted(found.items())
