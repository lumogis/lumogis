# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Where published files live, for tests that read docs.

The export templates folder and the strip lists are read when present; without them a
file is looked up at its published path and nothing is treated as left out.
"""

from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
STRIP_LIST = REPO / "scripts" / "public-export-strip-list.txt"
STRIP_LIST_LOCAL = REPO / "scripts" / "public-export-strip-list.local.txt"
TEMPLATES = REPO / "docs" / "public-export"
TEMPLATE_NAMES = ("AGENTS.md", "CONTRIBUTING-BEGINNERS.md", "EVALUATION.md")


def strip_entries() -> set[str]:
    """Main strip list plus the local list when present, as the export reads them."""
    out: set[str] = set()
    for path in (STRIP_LIST, STRIP_LIST_LOCAL):
        if not path.is_file():
            continue
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.split("#", 1)[0].strip()
            if line:
                out.add(line.rstrip("/"))
    return out


def is_dropped(protected: str, entries: set[str]) -> bool:
    """True if any strip entry equals `protected` or a path-prefix ancestor of it."""
    parts = protected.rstrip("/").split("/")
    # Every ancestor directory prefix, plus the path itself.
    ancestors = {"/".join(parts[: i + 1]) for i in range(len(parts))}
    return bool(ancestors & entries)


def template(name: str) -> Path:
    """The source of a published root file that may come from the templates folder."""
    source = TEMPLATES / name
    return source if source.is_file() else REPO / name


def shipped_markdown() -> list[tuple[Path, Path]]:
    """``(file, link_base)`` for published Markdown, decision records excluded."""
    entries = strip_entries()
    found: dict[Path, Path] = {}
    for path in [*REPO.glob("*.md"), *(REPO / "docs").rglob("*.md")]:
        rel = path.relative_to(REPO).as_posix()
        if rel.startswith(("docs/decisions/", "docs/public-export/")) or is_dropped(rel, entries):
            continue
        found[path] = path.parent
    for name in TEMPLATE_NAMES:
        # Templates are written relative to the root of the published tree.
        found[template(name)] = REPO
    return sorted(found.items())
