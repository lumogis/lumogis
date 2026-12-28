# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The graph service's copy of the weekly quality job works for each member (LUM-196, LUM-985).

``quality.edge_quality`` is a generated twin of Core's
``orchestrator/services/edge_quality.py`` (LUM-985; edit Core's copy and run
``make sync-vendored``). ``orchestrator/tests/graph/test_edge_quality.py`` holds the
same cases for Core's copy.
"""

from __future__ import annotations

from unittest.mock import MagicMock
from unittest.mock import patch

from quality.edge_quality import _scoring_members
from quality.edge_quality import run_weekly_quality_job

_SUMMARY = {"pairs_computed": 2, "pairs_upserted": 2, "falkordb_updated": 1, "duration_ms": 3}


def test_weekly_job_scores_each_member():
    with (
        patch("quality.edge_quality._scoring_members", return_value=["alice", "bob"]),
        patch("quality.deduplication.entity_members", return_value=["alice", "bob"]),
        patch("quality.deduplication.start_dedup_runs", return_value=["r1", "r2"]),
        patch("quality.deduplication.close_unfinished_runs"),
        patch("quality.edge_quality.config.get_metadata_store", return_value=MagicMock()),
        patch("quality.edge_quality.run_edge_quality_job", return_value=_SUMMARY) as edge,
        patch("quality.entity_constraints.check_orphan_entities", return_value=0) as orphan,
        patch("quality.entity_constraints.check_alias_uniqueness", return_value=0) as alias,
        patch("quality.deduplication.run_deduplication_job", return_value={}) as dedup,
    ):
        result = run_weekly_quality_job()

    assert [c.kwargs for c in edge.call_args_list] == [{"user_id": "alice"}, {"user_id": "bob"}]
    assert result["pairs_computed"] == 4 and result["falkordb_updated"] == 2
    assert (result["members_scored"], result["members_failed"]) == (2, 0)
    # Orphan, alias and dedup run for every member, not only "default".
    assert [c.kwargs for c in orphan.call_args_list] == [{"user_id": "alice"}, {"user_id": "bob"}]
    assert [c.kwargs for c in alias.call_args_list] == [{"user_id": "alice"}, {"user_id": "bob"}]
    assert [c.kwargs for c in dedup.call_args_list] == [
        {"user_id": "alice", "run_id": "r1"},
        {"user_id": "bob", "run_id": "r2"},
    ]
    assert (result["members_checked"], result["members_check_failed"]) == (2, 0)


def test_member_with_entries_but_no_relations_is_checked():
    with (
        patch("quality.edge_quality._scoring_members", return_value=["alice"]),
        patch("quality.deduplication.entity_members", return_value=["alice", "carol"]),
        patch("quality.deduplication.start_dedup_runs", return_value=["r1", "r2"]),
        patch("quality.deduplication.close_unfinished_runs"),
        patch("quality.edge_quality.config.get_metadata_store", return_value=MagicMock()),
        patch("quality.edge_quality.run_edge_quality_job", return_value=_SUMMARY) as edge,
        patch("quality.entity_constraints.check_orphan_entities", return_value=0) as orphan,
        patch("quality.entity_constraints.check_alias_uniqueness", return_value=0) as alias,
        patch("quality.deduplication.run_deduplication_job", return_value={}) as dedup,
    ):
        run_weekly_quality_job()

    assert [c.kwargs for c in edge.call_args_list] == [{"user_id": "alice"}]
    for mock in (orphan, alias, dedup):
        assert [c.kwargs["user_id"] for c in mock.call_args_list] == ["alice", "carol"]


def test_a_member_whose_scoring_fails_inside_the_job_counts_as_failed():
    # The real run_edge_quality_job never raises (it returns an empty summary), so the
    # weekly loop reads that summary rather than an exception.
    def _cooc(ms, user_id):
        if user_id == "alice":
            raise RuntimeError("db down")
        return {"total_evidence": 0, "entity_counts": {}, "pair_data": {}}

    with (
        patch("quality.edge_quality._scoring_members", return_value=["alice", "bob"]),
        patch("quality.edge_quality.config.get_metadata_store", return_value=MagicMock()),
        patch("quality.edge_quality._fetch_cooccurrence_data", side_effect=_cooc),
        patch("quality.edge_quality._upsert_edge_scores", return_value=0),
        patch("quality.edge_quality._update_falkordb", return_value=0),
        patch("quality.entity_constraints.check_orphan_entities", return_value=0),
        patch("quality.entity_constraints.check_alias_uniqueness", return_value=0),
        patch("quality.deduplication.run_deduplication_job", return_value={}),
    ):
        result = run_weekly_quality_job()

    assert (result["members_scored"], result["members_failed"]) == (1, 1)


def test_member_list_failure_falls_back_to_default():
    ms = MagicMock()
    ms.fetch_all.side_effect = RuntimeError("db down")
    with (
        patch("quality.edge_quality.config.get_metadata_store", return_value=ms),
        patch("quality.edge_quality.run_edge_quality_job", return_value=_SUMMARY) as edge,
        patch("quality.entity_constraints.check_orphan_entities", return_value=0),
        patch("quality.entity_constraints.check_alias_uniqueness", return_value=0),
        patch("quality.deduplication.run_deduplication_job", return_value={}),
    ):
        result = run_weekly_quality_job()

    edge.assert_called_once_with(user_id="default")
    assert result["members_failed"] == 1 and result["members_scored"] == 1


def test_scoring_members_reads_relation_owners():
    ms = MagicMock()
    ms.fetch_all.return_value = [{"user_id": "alice"}, {"user_id": "bob"}]
    assert _scoring_members(ms) == ["alice", "bob"]
    ms.fetch_all.return_value = []
    assert _scoring_members(ms) == ["default"]
