# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
""" "Learn from this note" on a real Postgres and Qdrant (LUM-977 step 4).

Only the model is a fake (the test stack has none). The job queue, the entry
writes, the prune, the orphan query, the job join, the mention arms and migration
098 are real.

Skips without a backend on a laptop; fails under
``scripts/test-env.sh run --tier 2`` (``LUMOGIS_REQUIRE_INTEGRATION_DB=1``).
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import psycopg2
import pytest
from auth import UserContext
from models.api_v1 import CaptureCreateRequest
from models.api_v1 import CapturePatchRequest
from models.llm import LLMResponse

import config
from services import batch_queue
from services import capture_recall
from services import captures
from services import entities
from services import entity_browser
from services import entity_deletions
from services import media_storage
from services import note_learn
from services import projection

_MIG = Path(__file__).resolve().parents[3] / "postgres/migrations/098-capture-learn.sql"
WORDS = "Met Ada Lovelace from Acme Corp about Project Falcon."
ADA, ACME, FALCON = "Ada Lovelace", "Acme Corp", "Project Falcon"


class _Model:
    def __init__(self) -> None:
        self.names = [ADA, ACME, FALCON]
        self.during = None

    def chat(self, **_kw) -> LLMResponse:
        if self.during is not None:
            during, self.during = self.during, None
            during()
        items = [
            {"name": n, "entity_type": "PERSON", "aliases": [], "context_tags": ["work", "x"]}
            for n in self.names
        ]
        return LLMResponse(text=json.dumps(items), tool_calls=[], stop_reason="stop")


@pytest.fixture
def h(live_stores, monkeypatch, tmp_path):
    """Two members, a fake model; their rows are removed afterwards."""
    ms, vs = live_stores
    ms.execute(_MIG.read_text())  # a replay on a migrated database must be a no-op
    for collection in ("entities", "conversations"):
        try:
            vs.count(collection)
        except Exception:
            vs.create_collection(collection, len(config.get_embedder().embed("probe")))
    monkeypatch.setenv("GRAPH_MODE", "disabled")
    monkeypatch.setattr(media_storage, "_CAPTURE_MEDIA_ROOT", tmp_path.resolve())
    model = _Model()
    monkeypatch.setattr(entities, "entity_extraction_model", lambda user_id: "gemma-standard")
    monkeypatch.setattr(config, "get_llm_provider", lambda *a, **k: model)
    suffix = uuid.uuid4().hex[:8]
    alice, bob = f"lum977l-alice-{suffix}", f"lum977l-bob-{suffix}"
    members = [alice, bob]
    # VERIFY-PLAN: the queue is shared with every other live module, and some leave
    # pending jobs behind (chat summaries); the ticks below claim oldest first, so
    # park other members' pending jobs for this test and put them back afterwards.
    parked = ms.fetch_all(
        "UPDATE user_batch_jobs SET run_after = run_after + interval '100 years' "
        "WHERE status = 'pending' AND NOT (user_id = ANY(%s)) RETURNING id",
        (members,),
    )
    try:
        yield SimpleNamespace(ms=ms, vs=vs, model=model, alice=alice, bob=bob)
    finally:
        if parked:
            ms.execute(
                "UPDATE user_batch_jobs SET run_after = run_after - interval '100 years' "
                "WHERE id = ANY(%s)",
                ([r["id"] for r in parked],),
            )
        for table in (
            "entity_relations",
            "entity_edges",
            "entity_deletions",
            "entities",
            "captures",
            "notes",
            "user_batch_jobs",
        ):
            ms.execute(f"DELETE FROM {table} WHERE user_id = ANY(%s)", (members,))


def _create(h, text=WORDS, **fields) -> str:
    created, _ = captures.create_capture(
        h.ms, user_id=h.alice, body=CaptureCreateRequest(text=text, **fields)
    )
    return created.capture_id


def _queue(h, cid):
    return note_learn.queue_note_learn(h.ms, user_id=h.alice, capture_id=cid)


def _row(h, cid) -> dict:
    return h.ms.fetch_one("SELECT * FROM captures WHERE id = %s::uuid", (cid,))


def _tick(h, cid) -> None:
    """Run queued jobs until this note's has been dispatched."""
    job_id = _row(h, cid)["learn_job_id"] if _row(h, cid) else None
    for _ in range(50):
        if not batch_queue._run_one_tick("lum977-test"):
            return
        if job_id is not None:
            job = h.ms.fetch_one("SELECT status FROM user_batch_jobs WHERE id = %s", (job_id,))
            if job["status"] != "pending":
                return


def _learn(h, cid) -> None:
    assert _queue(h, cid) == "queued"
    _tick(h, cid)


def _linked(h, evidence_id, evidence_type="NOTE") -> set[str]:
    rows = h.ms.fetch_all(
        "SELECT e.name FROM entity_relations r JOIN entities e ON e.entity_id = r.source_id "
        "WHERE r.user_id = %s AND r.evidence_type = %s AND r.evidence_id = %s",
        (h.alice, evidence_type, evidence_id),
    )
    return {r["name"] for r in rows}


def _entry(h, name) -> str | None:
    row = h.ms.fetch_one(
        "SELECT entity_id::text AS id FROM entities WHERE user_id = %s AND name = %s "
        "AND scope = 'personal'",
        (h.alice, name),
    )
    return row["id"] if row else None


def _document_mention(h, name, path="/data/lum977.pdf") -> None:
    h.ms.execute(
        "INSERT INTO entity_relations (source_id, relation_type, evidence_type, evidence_id, "
        "user_id) VALUES (%s, 'MENTIONED_IN_DOCUMENT', 'DOCUMENT', %s, %s)",
        (_entry(h, name), path, h.alice),
    )


def _share(h, name) -> str:
    """A household copy the member shared themselves."""
    shared_id = str(uuid.uuid4())
    h.ms.execute(
        "INSERT INTO entities (entity_id, name, entity_type, aliases, context_tags, "
        "mention_count, user_id, scope, published_from, share_origin) "
        "VALUES (%s, %s, 'PERSON', '{}', '{}', 1, %s, 'shared', %s, 'user')",
        (shared_id, name, h.alice, _entry(h, name)),
    )
    return shared_id


def _points(h, entity_id) -> int:
    return h.vs.count_where(
        "entities",
        {"must": [{"key": "entity_id", "match": {"value": entity_id}}]},
    )


def _detail(h, cid):
    return captures.get_capture(h.ms, user_id=h.alice, capture_id=cid)


def test_learn_end_to_end(h):
    cid = _create(h)
    edited = _row(h, cid)["updated_at"]
    assert _queue(h, cid) == "queued"
    assert _queue(h, cid) == "pending"
    assert _detail(h, cid).learn_status == "learning"
    _tick(h, cid)

    assert _linked(h, cid) == {ADA, ACME, FALCON}
    kinds = h.ms.fetch_all(
        "SELECT DISTINCT relation_type, evidence_type FROM entity_relations "
        "WHERE user_id = %s AND evidence_id = %s",
        (h.alice, cid),
    )
    assert [(k["relation_type"], k["evidence_type"]) for k in kinds] == [
        ("MENTIONED_IN_NOTE", "NOTE")
    ]
    assert _points(h, _entry(h, ADA)) == 1
    detail = _detail(h, cid)
    assert detail.learn_status == "learned" and detail.learned_at is not None
    items, _ = captures.list_captures(h.ms, user_id=h.alice, scope=None, limit=10, offset=0)
    assert [i.learned for i in items] == [True]
    assert _row(h, cid)["updated_at"] == edited  # a Learn is not an edit
    assert _queue(h, cid) == "up_to_date"
    # D1-1: the date check resolves "yesterday" against when the note was written.
    assert (
        captures.learn_reference_time(h.ms, user_id=h.alice, capture_id=cid)
        == (_row(h, cid)["created_at"])
    )


def test_the_state_check_refuses_an_unknown_value(h):
    cid = _create(h)
    with pytest.raises(psycopg2.errors.CheckViolation):
        h.ms.execute("UPDATE captures SET learn_state = 'bogus' WHERE id = %s::uuid", (cid,))


def test_learn_again_prunes_only_this_notes_links(h):
    cid, other = _create(h), _create(h, "Another note naming Acme Corp")
    _learn(h, cid)
    h.model.names = [ACME]
    _learn(h, other)
    _document_mention(h, ACME)
    captures.patch_capture(
        h.ms,
        user_id=h.alice,
        capture_id=cid,
        body=CapturePatchRequest(text="Only Ada Lovelace now"),
    )
    assert _detail(h, cid).learn_status == "changed"
    h.model.names = [ADA]
    _learn(h, cid)

    assert _linked(h, cid) == {ADA}
    assert _linked(h, other) == {ACME}
    assert _linked(h, "/data/lum977.pdf", "DOCUMENT") == {ACME}
    assert _entry(h, FALCON) is not None  # a pruned entry stays as an entry


def test_delete_removes_orphans_and_keeps_the_rest(h):
    """Orphan exclusions with NOTE evidence: shared copy, typed link, another source."""
    h.model.names = [ADA, ACME, FALCON, "Grace Hopper"]
    cid = _create(h)
    _learn(h, cid)
    ada = _entry(h, ADA)
    _document_mention(h, ACME)
    _share(h, FALCON)
    h.ms.execute(
        "INSERT INTO entity_edges (id, user_id, src_entity_id, dst_entity_id, relation_type) "
        "VALUES (%s, %s, %s, %s, 'KNOWS')",
        (str(uuid.uuid4()), h.alice, _entry(h, "Grace Hopper"), _entry(h, ACME)),
    )
    assert _points(h, ada) == 1

    capture_recall.delete_note(h.ms, user_id=h.alice, capture_id=cid)

    assert _entry(h, ADA) is None
    assert all(_entry(h, name) for name in (ACME, FALCON, "Grace Hopper"))
    assert _linked(h, cid) == set()
    tombstones = h.ms.fetch_all(
        "SELECT entity_id::text AS id FROM entity_deletions WHERE user_id = %s", (h.alice,)
    )
    assert [t["id"] for t in tombstones] == [ada]
    assert entity_deletions.clear_points(entity_deletions.Tombstone(entity_id=ada, user_id=h.alice))
    assert _points(h, ada) == 0
    blocks = h.ms.fetch_all("SELECT 1 FROM entity_name_rules WHERE user_id = %s", (h.alice,))
    assert blocks == []  # deleting a note is not "never learn this name"


def test_a_dead_job_reads_failed_through_the_join(h):
    cid = _create(h)
    _queue(h, cid)
    job_id = _row(h, cid)["learn_job_id"]
    h.ms.execute("UPDATE user_batch_jobs SET status = 'dead' WHERE id = %s", (job_id,))
    assert _detail(h, cid).learn_status == "failed"
    h.ms.execute(
        "UPDATE user_batch_jobs SET status = 'pending', user_id = %s WHERE id = %s",
        (h.bob, job_id),
    )
    assert _detail(h, cid).learn_status == "failed"  # another member's job is not ours
    h.ms.execute(
        "UPDATE user_batch_jobs SET user_id = %s, payload = %s::jsonb WHERE id = %s",
        (h.alice, json.dumps({"capture_id": str(uuid.uuid4())}), job_id),
    )
    assert _detail(h, cid).learn_status == "failed"  # nor one for another note


def test_delete_mid_job_leaves_nothing(h):
    cid = _create(h)
    h.model.during = lambda: capture_recall.delete_note(h.ms, user_id=h.alice, capture_id=cid)
    assert _queue(h, cid) == "queued"
    job_id = _row(h, cid)["learn_job_id"]
    for _ in range(50):
        if not batch_queue._run_one_tick("lum977-test"):
            break
    job = h.ms.fetch_one("SELECT status FROM user_batch_jobs WHERE id = %s", (job_id,))
    assert job["status"] == "done"
    assert _linked(h, cid) == set()
    assert all(_entry(h, name) is None for name in (ADA, ACME, FALCON))


def test_a_newer_press_owns_the_state(h):
    cid = _create(h)
    h.model.during = lambda: h.ms.execute(
        "UPDATE captures SET learn_job_id = -1 WHERE id = %s::uuid", (cid,)
    )
    assert _queue(h, cid) == "queued"
    for _ in range(50):
        if not batch_queue._run_one_tick("lum977-test"):
            break
    row = _row(h, cid)
    assert row["learned_hash"] is None and row["learn_state"] == "queued"
    assert _linked(h, cid) == {ADA, ACME, FALCON}


def test_mentions_show_the_note_to_its_owner_only(h):
    cid = _create(h, title="Falcon kickoff")
    _learn(h, cid)
    ada = _entry(h, ADA)
    shared = _share(h, ADA)
    owner = UserContext(user_id=h.alice, allows_shared=True)
    other = UserContext(user_id=h.bob, allows_shared=True)

    mine = entity_browser.list_mentions(owner, ada)
    assert mine.counts.note == 1
    assert [(m.kind, m.ref_id, m.title) for m in mine.mentions] == [("note", cid, "Falcon kickoff")]
    theirs = entity_browser.list_mentions(other, shared)
    assert theirs is not None and theirs.counts.note == 0 and theirs.mentions == []
    count = h.ms.fetch_one(
        "SELECT r.n FROM entities e LEFT JOIN LATERAL ("
        + entity_browser.OWN_MENTIONS_SQL
        + ") r ON TRUE WHERE e.entity_id = %s",
        (h.alice, ada),
    )
    assert count["n"] == 1


def test_publishing_a_learned_note_shares_no_entries(h):
    cid = _create(h)
    capture_recall.sync_note_recall(h.ms, user_id=h.alice, capture_id=cid)
    _learn(h, cid)
    note_id = str(_row(h, cid)["note_id"])
    source = h.ms.fetch_one("SELECT * FROM notes WHERE note_id = %s::uuid", (note_id,))
    projection.project_note(dict(source), target_scope="shared", actor=UserContext(user_id=h.alice))
    shared = h.ms.fetch_all(
        "SELECT 1 FROM entities WHERE user_id = %s AND scope <> 'personal'", (h.alice,)
    )
    assert shared == []
