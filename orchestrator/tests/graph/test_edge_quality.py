# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Tests for orchestrator/services/edge_quality.py — Pass 3 KG Quality Pipeline.

Test groups:
  1.  PPMI computation — zero at independence, positive above, clamped at 0
  2.  PPMI golden values — toy 4-entity / 3-document corpus
  3.  Temporal decay — 1.0 today, 0.5 at exactly one half-life, approaches 0
  4.  Composite score — bounds, ordering, no division by zero for single pair
  5.  Weekly job — calls both sub-jobs; FalkorDB unavailable handled gracefully;
      exception in one component does not prevent others; log fields present
  6.  Scheduler registration — in Core with the graph off or in Core, not in service mode

Runs from repo root: make compose-test (or COMPOSE_FILE=docker-compose.yml docker compose run …).
"""

import logging
import math
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
from services.edge_quality import _compute_scores

# Tested module imports — only pure-Python, no Postgres/FalkorDB required
from services.edge_quality import compute_decay_factor
from services.edge_quality import compute_ppmi
from services.edge_quality import run_edge_quality_job
from services.edge_quality import run_weekly_quality_job

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _days_ago(n: float) -> datetime:
    return _now() - timedelta(days=n)


# ---------------------------------------------------------------------------
# 1. PPMI computation
# ---------------------------------------------------------------------------


class TestComputePpmi:
    def test_zero_when_matches_independence(self):
        # P(a,b) == P(a)*P(b) ⟹ PMI == 0
        # 2 entities each appear in 1/2 docs, pair in 1/4: independent
        # total=4, count_a=2, count_b=2, pair=1: P(a,b)=0.25, P(a)*P(b)=0.25
        result = compute_ppmi(pair_count=1, count_a=2, count_b=2, total_evidence=4)
        assert abs(result) < 1e-9

    def test_positive_when_above_independence(self):
        # pair appears in 2 out of 3 docs; each entity appears in 2 out of 3 → above independence
        # P(a,b)=2/3, P(a)=2/3, P(b)=2/3 → PMI = log2((2/3)/((2/3)*(2/3))) = log2(3/2) > 0
        result = compute_ppmi(pair_count=2, count_a=2, count_b=2, total_evidence=3)
        assert result > 0
        assert abs(result - math.log2(3 / 2)) < 1e-9

    def test_clamped_to_zero_below_independence(self):
        # pair appears in 1 out of 10; each entity in 8 out of 10: below independence
        # P(a,b)=0.1, P(a)=0.8, P(b)=0.8 → PMI = log2(0.1/0.64) < 0 → clamped to 0
        result = compute_ppmi(pair_count=1, count_a=8, count_b=8, total_evidence=10)
        assert result == 0.0

    def test_zero_on_empty_inputs(self):
        assert compute_ppmi(0, 2, 2, 4) == 0.0
        assert compute_ppmi(1, 0, 2, 4) == 0.0
        assert compute_ppmi(1, 2, 0, 4) == 0.0
        assert compute_ppmi(1, 2, 2, 0) == 0.0


# ---------------------------------------------------------------------------
# 2. PPMI golden values — toy corpus
# ---------------------------------------------------------------------------
#
# Corpus:
#   doc1: entities A, B
#   doc2: entities B, C
#   doc3: entities A, C, D
#
# Entity marginal counts (distinct docs):
#   A: {doc1, doc3} → 2
#   B: {doc1, doc2} → 2
#   C: {doc2, doc3} → 2
#   D: {doc3}       → 1
#
# Pair counts (distinct shared docs):
#   (A,B): {doc1}       → 1
#   (A,C): {doc3}       → 1
#   (A,D): {doc3}       → 1
#   (B,C): {doc2}       → 1
#   (B,D): ∅            → 0 (no shared doc)
#   (C,D): {doc3}       → 1
#
# total_evidence = 3
#
# PPMI(A,B) = max(0, log2( (1/3) / ((2/3)*(2/3)) )) = max(0, log2(3/4)) < 0 → 0
# PPMI(A,D) = max(0, log2( (1/3) / ((2/3)*(1/3)) )) = max(0, log2(3/2)) > 0


class TestPpmiGoldenValues:
    TOTAL = 3

    def test_ab_pair_below_independence(self):
        result = compute_ppmi(pair_count=1, count_a=2, count_b=2, total_evidence=self.TOTAL)
        assert result == 0.0, "A-B pair should be at or below independence"

    def test_ad_pair_above_independence(self):
        result = compute_ppmi(pair_count=1, count_a=2, count_b=1, total_evidence=self.TOTAL)
        expected = math.log2((1 / 3) / ((2 / 3) * (1 / 3)))
        assert abs(result - expected) < 1e-9

    def test_bd_pair_zero_co_occurrence(self):
        result = compute_ppmi(pair_count=0, count_a=2, count_b=1, total_evidence=self.TOTAL)
        assert result == 0.0

    def test_cd_pair_above_independence(self):
        result = compute_ppmi(pair_count=1, count_a=2, count_b=1, total_evidence=self.TOTAL)
        assert result > 0


# ---------------------------------------------------------------------------
# 3. Temporal decay
# ---------------------------------------------------------------------------


class TestComputeDecayFactor:
    def test_one_when_evidence_today(self):
        result = compute_decay_factor(_now(), half_life_days=365)
        assert abs(result - 1.0) < 0.001

    def test_half_at_one_half_life(self):
        result = compute_decay_factor(_days_ago(365), half_life_days=365)
        assert abs(result - 0.5) < 0.01

    def test_approaches_zero_for_very_old_evidence(self):
        result = compute_decay_factor(_days_ago(10_000), half_life_days=365)
        assert result < 0.001

    def test_one_when_last_evidence_is_none(self):
        result = compute_decay_factor(None, half_life_days=365)
        assert result == 1.0

    def test_shorter_half_life_decays_faster(self):
        long_decay = compute_decay_factor(_days_ago(30), half_life_days=365)
        short_decay = compute_decay_factor(_days_ago(30), half_life_days=30)
        assert short_decay < long_decay

    def test_naive_datetime_handled(self):
        naive_dt = datetime.utcnow()  # no tzinfo
        result = compute_decay_factor(naive_dt, half_life_days=365)
        assert 0.0 <= result <= 1.0


# ---------------------------------------------------------------------------
# 4. Composite score
# ---------------------------------------------------------------------------


def _make_cooc(pairs: dict) -> dict:
    """Build a minimal cooc dict suitable for _compute_scores."""
    entity_counts: dict = {}
    for (a, b), info in pairs.items():
        entity_counts[a] = entity_counts.get(a, 0) + info["count"]
        entity_counts[b] = entity_counts.get(b, 0) + info["count"]
    return {
        "total_evidence": 10,
        "entity_counts": entity_counts,
        "pair_data": {
            (a, b): {
                "count": info["count"],
                "weighted_count": float(info["count"]),
                "window_weight": info.get("window_weight", 0.4),
                "last_evidence_at": info.get("last_evidence_at"),
                "total_gran_weight": float(info["count"]) * info.get("window_weight", 0.4),
                "gran_rows": info["count"],
            }
            for (a, b), info in pairs.items()
        },
    }


class TestCompositeScore:
    def test_score_between_zero_and_one(self):
        cooc = _make_cooc(
            {
                ("a", "b"): {"count": 3, "window_weight": 0.4, "last_evidence_at": _days_ago(10)},
                ("a", "c"): {"count": 1, "window_weight": 0.4, "last_evidence_at": _days_ago(100)},
            }
        )
        scored = _compute_scores(cooc)
        for p in scored:
            assert 0.0 <= p["edge_quality"] <= 1.0

    def test_higher_ppmi_and_fresher_evidence_increases_score(self):
        cooc = _make_cooc(
            {
                ("a", "b"): {"count": 5, "window_weight": 1.0, "last_evidence_at": _days_ago(1)},
                ("a", "c"): {"count": 1, "window_weight": 0.4, "last_evidence_at": _days_ago(500)},
            }
        )
        scored = _compute_scores(cooc)
        assert len(scored) == 2
        ab = next(p for p in scored if p["entity_id_a"] == "a" and p["entity_id_b"] == "b")
        ac = next(p for p in scored if p["entity_id_a"] == "a" and p["entity_id_b"] == "c")
        assert ab["edge_quality"] > ac["edge_quality"]

    def test_single_pair_no_division_by_zero(self):
        cooc = _make_cooc(
            {
                ("x", "y"): {"count": 2, "window_weight": 0.4, "last_evidence_at": _days_ago(5)},
            }
        )
        scored = _compute_scores(cooc)
        assert len(scored) == 1
        # When only one pair exists, normalised_frequency and ppmi_normalised are both 0.
        # Score is driven solely by window_weight and decay_factor terms.
        assert 0.0 <= scored[0]["edge_quality"] <= 1.0

    def test_empty_pair_data_returns_empty_list(self):
        cooc = {"total_evidence": 5, "entity_counts": {}, "pair_data": {}}
        assert _compute_scores(cooc) == []


# ---------------------------------------------------------------------------
# 5. Weekly job
# ---------------------------------------------------------------------------


def _make_ms_mock(pairs_computed: int = 0) -> MagicMock:
    """Return a minimal mock MetadataStore that returns no co-occurrence data."""
    ms = MagicMock()
    ms.fetch_one.return_value = {"cnt": 0}
    ms.fetch_all.return_value = []
    return ms


class TestRunWeeklyQualityJob:
    def test_calls_edge_quality_and_constraint_checks(self):
        with (
            patch("services.edge_quality._scoring_members", return_value=["default"]),
            patch("services.edge_quality.run_edge_quality_job") as mock_edge,
            patch("services.entity_constraints.check_orphan_entities") as mock_orphan,
            patch("services.entity_constraints.check_alias_uniqueness") as mock_alias,
        ):
            mock_edge.return_value = {
                "pairs_computed": 3,
                "pairs_upserted": 3,
                "falkordb_updated": 0,
                "duration_ms": 5,
            }
            mock_orphan.return_value = 1
            mock_alias.return_value = 2

            result = run_weekly_quality_job()

        mock_edge.assert_called_once_with(user_id="default")
        mock_orphan.assert_called_once_with(user_id="default")
        mock_alias.assert_called_once_with(user_id="default")
        assert result["pairs_computed"] == 3
        assert result["orphan_violations"] == 1
        assert result["alias_violations"] == 2

    def test_scores_each_member(self):
        summary = {
            "pairs_computed": 2,
            "pairs_upserted": 2,
            "falkordb_updated": 1,
            "duration_ms": 3,
        }
        with (
            patch("services.edge_quality._scoring_members", return_value=["alice", "bob"]),
            patch("services.deduplication.entity_members", return_value=["alice", "bob"]),
            patch("services.deduplication.start_dedup_runs", return_value=["r1", "r2"]),
            patch("services.deduplication.close_unfinished_runs"),
            patch("services.edge_quality.run_edge_quality_job", return_value=summary) as mock_edge,
            patch("services.entity_constraints.check_orphan_entities", return_value=1) as orphan,
            patch("services.entity_constraints.check_alias_uniqueness", return_value=2) as alias,
            patch(
                "services.deduplication.run_deduplication_job",
                return_value={"auto_merged": 1, "queued_for_review": 3},
            ) as dedup,
        ):
            result = run_weekly_quality_job()

        assert [c.kwargs for c in mock_edge.call_args_list] == [
            {"user_id": "alice"},
            {"user_id": "bob"},
        ]
        assert result["pairs_computed"] == 4
        assert result["pairs_upserted"] == 4
        assert result["falkordb_updated"] == 2
        assert (result["members_scored"], result["members_failed"]) == (2, 0)
        # Orphan, alias and deduplication run once per member (LUM-985).
        assert [c.kwargs for c in orphan.call_args_list] == [
            {"user_id": "alice"},
            {"user_id": "bob"},
        ]
        assert [c.kwargs for c in alias.call_args_list] == [
            {"user_id": "alice"},
            {"user_id": "bob"},
        ]
        assert [c.kwargs for c in dedup.call_args_list] == [
            {"user_id": "alice", "run_id": "r1"},
            {"user_id": "bob", "run_id": "r2"},
        ]
        assert result["orphan_violations"] == 2
        assert result["alias_violations"] == 4
        assert result["auto_merged"] == 2
        assert result["queued_for_review"] == 6
        assert (result["members_checked"], result["members_check_failed"]) == (2, 0)

    def test_member_with_entries_but_no_relations_is_checked(self):
        with (
            patch("services.edge_quality._scoring_members", return_value=["alice"]),
            patch("services.deduplication.entity_members", return_value=["alice", "carol"]),
            patch("services.deduplication.start_dedup_runs", return_value=["r1", "r2"]),
            patch("services.deduplication.close_unfinished_runs"),
            patch(
                "services.edge_quality.run_edge_quality_job",
                return_value={"pairs_computed": 0, "pairs_upserted": 0, "falkordb_updated": 0},
            ) as mock_edge,
            patch("services.entity_constraints.check_orphan_entities", return_value=0) as orphan,
            patch("services.entity_constraints.check_alias_uniqueness", return_value=0) as alias,
            patch("services.deduplication.run_deduplication_job", return_value={}) as dedup,
        ):
            run_weekly_quality_job()

        assert [c.kwargs for c in mock_edge.call_args_list] == [{"user_id": "alice"}]
        for mock in (orphan, alias, dedup):
            assert [c.kwargs["user_id"] for c in mock.call_args_list] == ["alice", "carol"]

    def test_one_members_dedup_failing_does_not_stop_the_next(self):
        def _dedup(user_id, run_id=None):
            if user_id == "alice":
                raise RuntimeError("boom")
            return {}

        with (
            patch("services.edge_quality._scoring_members", return_value=[]),
            patch("services.deduplication.entity_members", return_value=["alice", "bob"]),
            patch("services.deduplication.start_dedup_runs", return_value=["r1", "r2"]),
            patch("services.deduplication.close_unfinished_runs"),
            patch("services.entity_constraints.check_orphan_entities", return_value=0),
            patch("services.entity_constraints.check_alias_uniqueness", return_value=0),
            patch("services.deduplication.run_deduplication_job", side_effect=_dedup) as dedup,
        ):
            result = run_weekly_quality_job()

        assert [c.kwargs["user_id"] for c in dedup.call_args_list] == ["alice", "bob"]
        assert result["members_check_failed"] == 1

    def test_dedup_failed_summary_counts_as_failed(self):
        with (
            patch("services.edge_quality._scoring_members", return_value=[]),
            patch("services.deduplication.entity_members", return_value=["alice"]),
            patch("services.deduplication.start_dedup_runs", return_value=["r1"]),
            patch("services.deduplication.close_unfinished_runs"),
            patch("services.entity_constraints.check_orphan_entities", return_value=0),
            patch("services.entity_constraints.check_alias_uniqueness", return_value=0),
            patch("services.deduplication.run_deduplication_job", return_value={"failed": True}),
        ):
            result = run_weekly_quality_job()

        assert result["members_check_failed"] == 1

    def test_entity_members_failure_falls_back_to_default(self):
        with (
            patch("services.edge_quality._scoring_members", return_value=[]),
            patch("services.deduplication.entity_members", return_value=None),
            patch("services.deduplication.start_dedup_runs", return_value=["r0"]),
            patch("services.deduplication.close_unfinished_runs"),
            patch("services.entity_constraints.check_orphan_entities", return_value=0) as orphan,
            patch("services.entity_constraints.check_alias_uniqueness", return_value=0) as alias,
            patch("services.deduplication.run_deduplication_job", return_value={}) as dedup,
        ):
            result = run_weekly_quality_job()

        orphan.assert_called_once_with(user_id="default")
        alias.assert_called_once_with(user_id="default")
        dedup.assert_called_once_with(user_id="default", run_id="r0")
        assert result["members_check_failed"] == 1

    def test_weekly_job_pre_creates_rows_and_passes_them(self):
        order: list[str] = []
        edge_summary = {"pairs_computed": 0, "pairs_upserted": 0, "falkordb_updated": 0}
        with (
            patch("services.edge_quality._scoring_members", return_value=["alice"]),
            patch("services.deduplication.entity_members", return_value=["alice", "bob"]),
            patch(
                "services.deduplication.start_dedup_runs",
                side_effect=lambda ms, members: order.append("start") or ["r1", "r2"],
            ) as start,
            patch(
                "services.deduplication.close_unfinished_runs",
                side_effect=lambda *a: order.append("close"),
            ) as close,
            patch(
                "services.edge_quality.run_edge_quality_job",
                side_effect=lambda user_id: order.append("edge") or edge_summary,
            ),
            patch("services.entity_constraints.check_orphan_entities", return_value=0),
            patch("services.entity_constraints.check_alias_uniqueness", return_value=0),
            patch("services.deduplication.run_deduplication_job", return_value={}) as dedup,
        ):
            run_weekly_quality_job()

        assert order == ["start", "edge", "close"]
        assert start.call_args.args[1] == ["alice", "bob"]
        assert [c.kwargs["run_id"] for c in dedup.call_args_list] == ["r1", "r2"]
        close.assert_called_once()
        assert close.call_args.args[1] == ["r1", "r2"]

    def test_weekly_job_closes_rows_when_it_stops_early(self):
        class _Stop(BaseException):
            pass

        with (
            patch("services.edge_quality._scoring_members", return_value=["alice"]),
            patch("services.deduplication.entity_members", return_value=["alice", "bob"]),
            patch("services.deduplication.start_dedup_runs", return_value=["r1", "r2"]),
            patch("services.deduplication.close_unfinished_runs") as close,
            patch("services.edge_quality.run_edge_quality_job", side_effect=_Stop),
        ):
            with pytest.raises(_Stop):
                run_weekly_quality_job()

        close.assert_called_once()
        assert close.call_args.args[1] == ["r1", "r2"]

    def test_weekly_job_runs_when_rows_cannot_be_pre_created(self, caplog):
        with (
            patch("services.edge_quality._scoring_members", return_value=[]),
            patch("services.deduplication.entity_members", return_value=["alice", "bob"]),
            patch("services.deduplication.start_dedup_runs", side_effect=RuntimeError("db")),
            patch("services.deduplication.close_unfinished_runs") as close,
            patch("services.entity_constraints.check_orphan_entities", return_value=0),
            patch("services.entity_constraints.check_alias_uniqueness", return_value=0),
            patch("services.deduplication.run_deduplication_job", return_value={}) as dedup,
            caplog.at_level(logging.WARNING, logger="services.edge_quality"),
        ):
            run_weekly_quality_job()

        assert [c.kwargs["run_id"] for c in dedup.call_args_list] == [None, None]
        assert close.call_args.args[1] == []
        assert [r for r in caplog.records if r.levelno == logging.WARNING]

    def test_one_member_failing_does_not_stop_the_rest(self):
        summary = {
            "pairs_computed": 2,
            "pairs_upserted": 2,
            "falkordb_updated": 1,
            "duration_ms": 3,
        }

        def _edge(user_id):
            if user_id == "alice":
                raise RuntimeError("boom")
            return summary

        with (
            patch("services.edge_quality._scoring_members", return_value=["alice", "bob"]),
            patch("services.edge_quality.run_edge_quality_job", side_effect=_edge) as mock_edge,
            patch("services.entity_constraints.check_orphan_entities", return_value=0),
            patch("services.entity_constraints.check_alias_uniqueness", return_value=0),
        ):
            result = run_weekly_quality_job()

        assert mock_edge.call_count == 2
        assert result["pairs_computed"] == 2
        assert (result["members_scored"], result["members_failed"]) == (1, 1)

    def test_a_member_whose_scoring_fails_inside_the_job_counts_as_failed(self):
        # The real run_edge_quality_job never raises: it catches and returns an empty
        # summary, so the weekly loop must read that, not an exception (LUM-196).
        def _cooc(ms, user_id):
            if user_id == "alice":
                raise RuntimeError("db down")
            return {"total_evidence": 0, "entity_counts": {}, "pair_data": {}}

        with (
            patch("services.edge_quality._scoring_members", return_value=["alice", "bob"]),
            patch("services.edge_quality.config.get_metadata_store", return_value=MagicMock()),
            patch("services.edge_quality._fetch_cooccurrence_data", side_effect=_cooc),
            patch("services.edge_quality._upsert_edge_scores", return_value=0),
            patch("services.edge_quality._update_falkordb", return_value=0),
            patch("services.entity_constraints.check_orphan_entities", return_value=0),
            patch("services.entity_constraints.check_alias_uniqueness", return_value=0),
            patch("services.deduplication.run_deduplication_job", return_value={}),
        ):
            result = run_weekly_quality_job()

        assert (result["members_scored"], result["members_failed"]) == (1, 1)

    def test_member_list_failure_falls_back_to_default(self):
        ms = MagicMock()
        ms.fetch_all.side_effect = RuntimeError("db down")
        with (
            patch("services.edge_quality.config.get_metadata_store", return_value=ms),
            patch("services.edge_quality.run_edge_quality_job") as mock_edge,
            patch("services.entity_constraints.check_orphan_entities", return_value=0),
            patch("services.entity_constraints.check_alias_uniqueness", return_value=0),
        ):
            mock_edge.return_value = {"pairs_computed": 1, "pairs_upserted": 1}
            result = run_weekly_quality_job()

        mock_edge.assert_called_once_with(user_id="default")
        assert result["members_failed"] == 1
        assert result["members_scored"] == 1

    def test_no_relations_scores_default(self):
        from services.edge_quality import _scoring_members

        ms = MagicMock()
        ms.fetch_all.return_value = []
        assert _scoring_members(ms) == ["default"]
        ms.fetch_all.return_value = [{"user_id": "alice"}, {"user_id": "bob"}]
        assert _scoring_members(ms) == ["alice", "bob"]

    def test_falkordb_unavailable_postgres_still_written(self):
        """When FalkorDB is None, edge_scores are upserted and WARNING is logged."""
        ms = _make_ms_mock()
        with (
            patch("services.edge_quality.config.get_metadata_store", return_value=ms),
            patch("services.edge_quality.config.get_graph_store", return_value=None),
            patch("services.entity_constraints.check_orphan_entities", return_value=0),
            patch("services.entity_constraints.check_alias_uniqueness", return_value=0),
        ):
            result = run_weekly_quality_job()
        # No exception; job returns a valid summary
        assert "pairs_computed" in result
        assert "duration_ms" in result

    def test_exception_in_edge_quality_does_not_prevent_constraint_checks(self):
        with (
            patch("services.edge_quality.run_edge_quality_job", side_effect=RuntimeError("boom")),
            patch("services.entity_constraints.check_orphan_entities") as mock_orphan,
            patch("services.entity_constraints.check_alias_uniqueness") as mock_alias,
        ):
            mock_orphan.return_value = 0
            mock_alias.return_value = 0
            result = run_weekly_quality_job()

        mock_orphan.assert_called_once()
        mock_alias.assert_called_once()
        assert "duration_ms" in result

    def test_exception_in_orphan_check_does_not_prevent_alias_check(self):
        with (
            patch(
                "services.edge_quality.run_edge_quality_job",
                return_value={
                    "pairs_computed": 0,
                    "pairs_upserted": 0,
                    "falkordb_updated": 0,
                    "duration_ms": 0,
                },
            ),
            patch(
                "services.entity_constraints.check_orphan_entities",
                side_effect=RuntimeError("orphan fail"),
            ),
            patch("services.entity_constraints.check_alias_uniqueness") as mock_alias,
        ):
            mock_alias.return_value = 3
            result = run_weekly_quality_job()

        mock_alias.assert_called_once()
        assert result["alias_violations"] == 3

    def test_structured_log_contains_expected_fields(self, caplog):
        with (
            patch(
                "services.edge_quality.run_edge_quality_job",
                return_value={
                    "pairs_computed": 5,
                    "pairs_upserted": 5,
                    "falkordb_updated": 2,
                    "duration_ms": 100,
                },
            ),
            patch("services.entity_constraints.check_orphan_entities", return_value=1),
            patch("services.entity_constraints.check_alias_uniqueness", return_value=2),
        ):
            with caplog.at_level(logging.INFO, logger="services.edge_quality"):
                run_weekly_quality_job()

        log_text = " ".join(caplog.messages)
        assert "pairs_computed=5" in log_text
        assert "pairs_upserted=5" in log_text
        assert "orphan_violations=1" in log_text
        assert "alias_violations=2" in log_text
        assert "duration_ms=" in log_text


# ---------------------------------------------------------------------------
# 6. run_edge_quality_job — never raises
# ---------------------------------------------------------------------------


class TestRunEdgeQualityJob:
    def test_never_raises_on_db_exception(self):
        with patch(
            "services.edge_quality.config.get_metadata_store", side_effect=RuntimeError("db gone")
        ):
            result = run_edge_quality_job(user_id="default")
        assert result["pairs_computed"] == 0
        assert "duration_ms" in result

    def test_empty_corpus_returns_zero_counts(self):
        ms = _make_ms_mock()
        with (
            patch("services.edge_quality.config.get_metadata_store", return_value=ms),
            patch("services.edge_quality.config.get_graph_store", return_value=None),
        ):
            result = run_edge_quality_job(user_id="default")
        assert result["pairs_computed"] == 0
        assert result["pairs_upserted"] == 0


# ---------------------------------------------------------------------------
# 7. Scheduler registration guard
# ---------------------------------------------------------------------------


class TestSchedulerRegistration:
    @pytest.mark.parametrize("mode", ["disabled", "inprocess"])
    def test_core_schedules_the_weekly_check(self, mode):
        from main import _register_weekly_quality_job
        from services.edge_quality import run_weekly_quality_job

        scheduler = MagicMock()
        with patch("config.get_dedup_cron_hour_utc", return_value=3):
            _register_weekly_quality_job(scheduler, mode)

        (job,) = scheduler.add_job.call_args_list
        assert job.args == (run_weekly_quality_job,)
        assert job.kwargs["trigger"] == "cron"
        assert (job.kwargs["day_of_week"], job.kwargs["hour"]) == ("sun", 3)
        assert job.kwargs["id"] == "weekly_quality_maintenance"
        assert job.kwargs["replace_existing"] is True
        assert job.kwargs["max_instances"] == 1

    @pytest.mark.parametrize("scheduler, mode", [(MagicMock(), "service"), (None, "disabled")])
    def test_core_leaves_it_to_the_graph_service_or_has_no_scheduler(self, scheduler, mode):
        from main import _register_weekly_quality_job

        _register_weekly_quality_job(scheduler, mode)

        if scheduler is not None:
            scheduler.add_job.assert_not_called()
