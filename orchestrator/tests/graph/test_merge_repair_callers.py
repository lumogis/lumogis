# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Who may start the repair of links left by old merges (LUM-1122).

Reads source files only, so it lives here and not in ``tests/integration/``, where every
test needs a real backend (LUM-753).
"""

from __future__ import annotations

from pathlib import Path


def test_nothing_starts_the_repair_by_itself():
    """Only the admin route and the by-hand shim may import it."""
    root = Path(__file__).resolve().parents[3]
    users = {
        str(p.relative_to(root))
        for base in ("orchestrator", "services/lumogis-graph")
        for p in (root / base).rglob("*.py")
        if "tests" not in p.parts and "merge_repair" in p.read_text(encoding="utf-8")
    }
    assert users == {
        "services/lumogis-graph/graph/merge_repair.py",
        "orchestrator/plugins/graph/merge_repair.py",
        "services/lumogis-graph/routes/graph_admin_routes.py",
    }
