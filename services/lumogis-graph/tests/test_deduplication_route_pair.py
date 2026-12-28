# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The vendored duplicate search asks in the graph process too (LUM-985).

The file is a generated copy of Core's and this tree has no ``services`` package, so
a run here proves the copy imports and works on its own. Nothing of the matching is
patched; the rule itself is tested in Core.
"""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock
from unittest.mock import patch

from quality.deduplication import run_deduplication_job


def _entity(name: str, mentions: int) -> dict:
    return {
        "entity_id": str(uuid.uuid4()),
        "name": name,
        "entity_type": "PERSON",
        "aliases": [],
        "mention_count": mentions,
    }


def test_the_graph_service_asks_about_a_real_pair_and_nothing_else():
    often, once, other = _entity("Sarah Lind", 3), _entity("Sara Lind", 1), _entity("Paula", 3)
    paul = _entity("Paul", 3)
    ms = MagicMock()
    ms.fetch_one.side_effect = lambda sql, params=None: (
        {"run_id": "run-1"} if "deduplication_runs" in sql else {"id": 1}
    )
    ms.fetch_all.side_effect = lambda sql, params=None: (
        [often, once, other, paul] if "FROM entities" in sql else []
    )

    with patch("quality.deduplication.config") as cfg:
        cfg.get_metadata_store.return_value = ms
        summary = run_deduplication_job("alice")

    asked = [c.args[1][:4] for c in ms.fetch_one.call_args_list if "review_queue" in c.args[0]]
    assert asked == [
        (often["entity_id"], once["entity_id"], "duplicate_search:sounds_alike", "alice")
    ]
    assert (summary["queued_for_review"], summary["auto_merged"]) == (1, 0)
    assert "failed" not in summary
