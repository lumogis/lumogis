# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The quality job's new SQL against a real Postgres (LUM-985).

A mock cannot prove these statements: the two member queries (current members only,
personal entries only), the single-statement ``unnest`` insert that returns one run id
per member, the stale-window predicate, and ``close_unfinished_runs``. The member lists
and the run ledger are household-wide, so every assertion checks this test's own ids and
rows, never whole-table equality (a shared CI database may hold other rows).

Unreachable Postgres fails under the CI flag (ADR 257) and skips on a plain host.
"""

from __future__ import annotations

import os
import uuid

import pytest
from tests.integration._pgguard import require_postgres


def _connect():
    from adapters.postgres_store import PostgresStore

    return PostgresStore(
        host=os.environ.get("POSTGRES_HOST", "postgres"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        user=os.environ.get("POSTGRES_USER", "lumogis"),
        password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
        dbname=os.environ.get("POSTGRES_DB", "lumogis"),
    )


class Household:
    """alice and bob are current members; ``gone`` has entries but no ``users`` row."""

    def __init__(self, ms) -> None:
        self.ms = ms
        self.tag = uuid.uuid4().hex[:8]
        self.alice, self.bob, self.gone = (f"{n}-{self.tag}" for n in ("alice", "bob", "gone"))
        self.run_ids: list[str] = []

    def add_users(self) -> None:
        for uid in (self.alice, self.bob):
            self.ms.execute(
                "INSERT INTO users (id, email, password_hash, role) VALUES (%s, %s, 'x', 'user')",
                (uid, f"{uid}@test.invalid"),
            )

    def entity(self, owner: str, scope: str = "personal") -> str:
        row = self.ms.fetch_one(
            "INSERT INTO entities (name, entity_type, user_id, scope) "
            "VALUES (%s, 'PERSON', %s, %s) RETURNING entity_id",
            (f"lum985 {owner} {scope}", owner, scope),
        )
        return str(row["entity_id"])

    def relation(self, owner: str, entity_id: str) -> None:
        self.ms.execute(
            "INSERT INTO entity_relations (source_id, relation_type, evidence_type, "
            "evidence_id, user_id) VALUES (%s, 'MENTIONS', 'document', %s, %s)",
            (entity_id, f"lum985-{self.tag}", owner),
        )

    def cleanup(self) -> None:
        ms = _connect()
        owners = [self.alice, self.bob, self.gone]
        ms.execute("DELETE FROM deduplication_runs WHERE user_id = ANY(%s)", (owners,))
        # entity_relations rows go with their entities (ON DELETE CASCADE).
        ms.execute("DELETE FROM entities WHERE user_id = ANY(%s)", (owners,))
        ms.execute("DELETE FROM users WHERE id = ANY(%s)", (owners,))


@pytest.fixture
def household():
    try:
        ms = _connect()
        if not ms.ping():
            raise RuntimeError("postgres ping failed")
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Postgres")
        raise  # unreachable: require_postgres skips or fails
    h = Household(ms)
    try:
        yield h
    finally:
        h.cleanup()


def test_entity_members_skips_deleted_members_and_shared_rows(household):
    from services.deduplication import entity_members

    h = household
    h.add_users()
    h.entity(h.alice)
    h.entity(h.alice, scope="shared")
    h.entity(h.bob)
    h.entity(h.gone)

    members = entity_members(h.ms)

    assert members is not None
    assert {h.alice, h.bob} <= set(members)
    assert h.gone not in members


def test_a_member_with_only_a_shared_entry_is_not_listed(household):
    from services.deduplication import entity_members

    h = household
    h.add_users()
    h.entity(h.alice, scope="shared")

    assert h.alice not in entity_members(h.ms)


def test_relation_members_skips_deleted_members(household):
    from services.deduplication import relation_members

    h = household
    h.add_users()
    for owner in (h.alice, h.bob, h.gone):
        h.relation(owner, h.entity(owner))

    members = relation_members(h.ms)

    assert members is not None
    assert {h.alice, h.bob} <= set(members)
    assert h.gone not in members


def test_start_dedup_runs_returns_one_id_per_member_in_order(household):
    from services.deduplication import start_dedup_runs

    h = household
    ids = start_dedup_runs(h.ms, [h.bob, h.alice])

    assert len(ids) == 2 and len(set(ids)) == 2
    assert all(isinstance(i, str) for i in ids)
    for run_id, owner in zip(ids, (h.bob, h.alice)):
        row = h.ms.fetch_one(
            "SELECT user_id, finished_at FROM deduplication_runs WHERE run_id = %s", (run_id,)
        )
        assert row["user_id"] == owner and row["finished_at"] is None


def test_dedup_run_in_progress_respects_the_stale_window(household):
    from services.deduplication import _RUN_STALE_AFTER_HOURS
    from services.deduplication import dedup_run_in_progress
    from services.deduplication import start_dedup_runs

    h = household
    (run_id,) = start_dedup_runs(h.ms, [h.alice])
    assert dedup_run_in_progress(h.ms) is True

    h.ms.execute(
        "UPDATE deduplication_runs SET started_at = NOW() - INTERVAL '7 hours' WHERE run_id = %s",
        (run_id,),
    )
    # Another test's live row could keep the helper True, so ask the same predicate
    # about this row alone.
    row = h.ms.fetch_one(
        "SELECT run_id FROM deduplication_runs WHERE finished_at IS NULL "
        "AND started_at > NOW() - INTERVAL '1 hour' * %s AND run_id = %s",
        (_RUN_STALE_AFTER_HOURS, run_id),
    )
    assert row is None


def test_latest_dedup_summary_and_close_unfinished_runs(household):
    from services.deduplication import close_unfinished_runs
    from services.deduplication import latest_dedup_summary
    from services.deduplication import start_dedup_runs

    h = household
    a_id, b_id = start_dedup_runs(h.ms, [h.alice, h.bob])
    done = h.ms.fetch_one(
        "INSERT INTO deduplication_runs (user_id, finished_at, error_message) "
        "VALUES (%s, NOW(), 'kept') RETURNING run_id",
        (h.gone,),
    )

    close_unfinished_runs(h.ms, [a_id, b_id, str(done["run_id"])], "x")

    rows = h.ms.fetch_all(
        "SELECT run_id, finished_at, error_message FROM deduplication_runs "
        "WHERE run_id = ANY(%s::uuid[])",
        ([a_id, b_id, str(done["run_id"])],),
    )
    by_id = {str(r["run_id"]): r for r in rows}
    assert by_id[a_id]["finished_at"] is not None and by_id[a_id]["error_message"] == "x"
    assert by_id[b_id]["finished_at"] is not None and by_id[b_id]["error_message"] == "x"
    assert by_id[str(done["run_id"])]["error_message"] == "kept"
    assert latest_dedup_summary(h.ms)["last_failed"] is True

    latest = h.ms.fetch_all(
        "SELECT DISTINCT ON (user_id) user_id FROM deduplication_runs "
        "WHERE finished_at IS NOT NULL AND user_id = ANY(%s) ORDER BY user_id, finished_at DESC",
        ([h.alice, h.bob, h.gone],),
    )
    assert sorted(r["user_id"] for r in latest) == sorted([h.alice, h.bob, h.gone])
