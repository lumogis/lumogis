# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Static guard for the graph prune-mark contract (LUM-968).

Any member write that moves ``entity_relations`` rows from one entry to another must
set ``entities.graph_prune_pending_at`` on the entry that lost them, or the graph keeps
stale edges. Today every mover lives in ``services/entity_merge.py`` (merge, move,
undo). A new mover elsewhere fails here: put it in ``entity_merge.py`` or set the mark.
"""

from __future__ import annotations

import re
from pathlib import Path

SERVICES = Path(__file__).resolve().parents[1] / "services"
_MOVER = re.compile(r"UPDATE\s+entity_relations\b.{0,200}?SET\s+source_id", re.S | re.I)


def test_every_entity_relations_mover_sits_in_entity_merge():
    offenders = [
        p.name
        for p in sorted(SERVICES.glob("*.py"))
        if p.name != "entity_merge.py" and _MOVER.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == [], (
        f"{offenders} move entity_relations rows between entries. The graph prune mark "
        "(entities.graph_prune_pending_at, set by entity_merge.move_mentions_in_transaction) "
        "is a contract: any writer that moves mentions or typed edges off an entry must set it."
    )


def test_the_guard_sees_the_existing_movers():
    text = (SERVICES / "entity_merge.py").read_text(encoding="utf-8")
    assert len(_MOVER.findall(text)) >= 3  # merge, move, undo
