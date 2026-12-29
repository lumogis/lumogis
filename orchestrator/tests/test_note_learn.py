# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
""" "Learn from this note": queue, job, delete and route (LUM-977 step 4).

The extraction runs for real against a fake **model** (so a failure looks the way
``extract_entities`` really produces it). Storing is faked at ``store_entities``;
what the real SQL matches is proven in ``tests/integration/test_note_learn_live.py``.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime
from datetime import timezone

import psycopg2
import pytest
from fastapi.testclient import TestClient
from models.llm import LLMResponse
from services.batch_handlers.note_learn import NoteLearnPayload
from services.entities import EntityExtractionFailed
from services.entities import EntityStoreFailed
from tests.captures_memory_store import CapturesMemoryMetadataStore

import config
from services import captures
from services import entities
from services import entity_constraints
from services import entity_deletions
from services import note_learn

ME = "default"
NOTE_WORDS = "Met Ada at Acme about Falcon"


def _json(*names: str) -> str:
    return json.dumps(
        [{"name": n, "entity_type": "PERSON", "aliases": [], "context_tags": []} for n in names]
    )


class _Model:
    """The local model: ``reply`` is a string, or an exception it raises."""

    def __init__(self) -> None:
        self.reply: str | Exception = _json("Ada", "Acme")
        self.calls = 0
        self.during = None

    def chat(self, **_kw) -> LLMResponse:
        self.calls += 1
        if self.during is not None:
            self.during()
        if isinstance(self.reply, Exception):
            raise self.reply
        return LLMResponse(text=self.reply, tool_calls=[], stop_reason="stop")


@pytest.fixture
def ms() -> CapturesMemoryMetadataStore:
    store = CapturesMemoryMetadataStore()
    config._instances["metadata_store"] = store
    return store


@pytest.fixture
def model(monkeypatch) -> _Model:
    fake = _Model()
    monkeypatch.setattr(entities, "entity_extraction_model", lambda user_id: "llama")
    monkeypatch.setattr(config, "get_llm_provider", lambda *a, **k: fake)
    return fake


@pytest.fixture
def stored(ms, monkeypatch):
    """``store_entities``: one entry per name, linked to the evidence; ``fail`` raises."""

    class _Store:
        fail: set[str] = set()
        calls: list[dict] = []

        def __call__(self, found, **kw):
            self.calls.append(kw)
            ids = []
            for entity in found:
                if entity.name in self.fail:
                    raise EntityStoreFailed("entity store failed: OperationalError")
                ms.add_mention(
                    entity.name,
                    user_id=kw["user_id"],
                    evidence_type=kw["evidence_type"],
                    evidence_id=kw["evidence_id"],
                )
                ids.append(entity.name)
            return ids

    fake = _Store()
    fake.fail, fake.calls = set(), []
    monkeypatch.setattr(entities, "store_entities", fake)
    return fake


@pytest.fixture
def fired(monkeypatch) -> list[tuple]:
    seen: list[tuple] = []
    monkeypatch.setattr(
        note_learn.hooks, "fire_background", lambda event, **kw: seen.append((event, kw))
    )
    return seen


def _events(fired, event) -> list[dict]:
    return [kw for e, kw in fired if e == event]


def _note(ms, *, user_id=ME, text=NOTE_WORDS, title=None, url=None, in_chat=True) -> str:
    row = ms.fetch_one(
        "INSERT INTO captures RETURNING id",
        (user_id, "text", title, text, url, None, None),
    )
    cid = str(row["id"])
    ms.captures[cid].update(in_chat=in_chat, recall_state="current")
    return cid


def _queue(ms, cid, user_id=ME):
    return note_learn.queue_note_learn(ms, user_id=user_id, capture_id=cid)


def _job_of(ms, cid) -> int:
    return ms.captures[cid]["learn_job_id"]


def _run(ms, cid, user_id=ME) -> None:
    note_learn.run_note_learn(user_id=user_id, capture_id=cid, job_id=_job_of(ms, cid))


def _learn(ms, cid) -> None:
    assert _queue(ms, cid) == "queued"
    _run(ms, cid)
    ms.jobs[_job_of(ms, cid)]["status"] = "done"


def _links(ms, cid) -> set[str]:
    return {r["source_id"] for r in ms.relations if r["evidence_id"] == cid}


def _detail(ms, cid, user_id=ME):
    return captures.get_capture(ms, user_id=user_id, capture_id=cid)


# ── queue ────────────────────────────────────────────────────────────────────


def test_queue_learn_queues_and_marks_row(ms, model):
    cid = _note(ms)
    assert _queue(ms, cid) == "queued"
    ((job_id, job),) = ms.jobs.items()
    assert job["kind"] == "note_learn" and job["user_id"] == ME
    assert job["payload"] == {"capture_id": cid}  # the id only, never note text
    row = ms.captures[cid]
    assert (row["learn_state"], row["learn_job_id"]) == ("queued", job_id)
    assert _detail(ms, cid).learn_status == "learning"
    assert model.calls == 0  # the route never calls the model for inference


def test_queue_learn_up_to_date_by_hash_and_again_after_an_edit(ms, model, stored, fired):
    cid = _note(ms)
    _learn(ms, cid)
    assert _queue(ms, cid) == "up_to_date"
    assert len(ms.jobs) == 1
    ms.captures[cid]["text"] = NOTE_WORDS + " again"
    assert _queue(ms, cid) == "queued"
    assert len(ms.jobs) == 2


@pytest.mark.parametrize("job_status", ["pending", "running"])
def test_queue_learn_pending_when_a_job_waits_or_runs(ms, model, job_status):
    cid = _note(ms)
    _queue(ms, cid)
    ms.jobs[1]["status"] = job_status
    assert _queue(ms, cid) == "pending"
    assert len(ms.jobs) == 1


def test_queue_learn_after_a_dead_job_queues_again(ms, model):
    cid = _note(ms)
    _queue(ms, cid)
    ms.jobs[1]["status"] = "dead"
    assert _detail(ms, cid).learn_status == "failed"
    assert _queue(ms, cid) == "queued"


def test_queue_learn_empty(ms, model):
    assert _queue(ms, _note(ms, text=None)) == "empty"
    assert _queue(ms, _note(ms, text="  \n ", url="https://example.org/a")) == "empty"
    assert ms.jobs == {}


def test_queue_learn_voice_only_note_learns_from_its_transcript(ms, model):
    cid = _note(ms, text=None)
    tid = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    ms.transcripts[tid] = {
        "id": uuid.UUID(tid),
        "capture_id": uuid.UUID(cid),
        "attachment_id": uuid.uuid4(),
        "user_id": ME,
        "transcript_text": "call Ada",
        "transcript_status": "complete",
        "transcript_provenance": "server_stt",
        "language": None,
        "confidence": None,
        "created_at": now,
        "updated_at": now,
    }
    assert _queue(ms, cid) == "queued"


def test_queue_learn_unavailable(ms, monkeypatch):
    monkeypatch.setattr(entities, "entity_extraction_model", lambda user_id: None)
    cid = _note(ms)
    assert _queue(ms, cid) == "unavailable"
    assert ms.jobs == {} and ms.captures[cid]["learn_state"] is None


def test_queue_learn_checklist_refused(ms, model):
    cid = _note(ms, text="- [ ] milk\n- [x] eggs")
    with pytest.raises(note_learn.NoteIsChecklist):
        _queue(ms, cid)
    assert ms.jobs == {}


def test_queue_learn_out_of_chat_allowed(ms, model):
    cid = _note(ms, in_chat=False)
    assert ms.captures[cid]["note_id"] is None
    assert _queue(ms, cid) == "queued"


def test_queue_learn_takes_the_id_in_any_uuid_spelling(ms, model):
    cid = _note(ms)
    assert _queue(ms, cid.upper()) == "queued"
    assert ms.jobs[1]["payload"] == {"capture_id": cid}


def test_the_payload_is_uuid_shaped():
    with pytest.raises(ValueError):
        NoteLearnPayload(capture_id="short")


# ── the job ──────────────────────────────────────────────────────────────────


def test_run_learn_stores_note_evidence(ms, model, stored, fired):
    cid = _note(ms)
    _learn(ms, cid)
    assert stored.calls == [
        {"evidence_id": cid, "evidence_type": "NOTE", "user_id": ME, "raise_on_error": True}
    ]
    row = ms.captures[cid]
    assert row["learn_state"] == "learned" and row["learned_at"] is not None
    assert row["learned_hash"] == captures.learn_text_hash(NOTE_WORDS)
    assert _detail(ms, cid).learn_status == "learned"
    assert _events(fired, note_learn.Event.NOTE_CAPTURED) == [{"note_id": cid, "user_id": ME}]


def test_run_learn_does_not_move_the_edit_time(ms, model, stored, fired):
    cid = _note(ms)
    before = ms.captures[cid]["updated_at"]
    _learn(ms, cid)
    assert ms.captures[cid]["updated_at"] == before


def test_run_learn_again_prunes_dropped_links(ms, model, stored, fired):
    cid = _note(ms)
    ms.add_mention("Acme", user_id=ME, evidence_type="DOCUMENT", evidence_id="/d.pdf")
    other = _note(ms)
    ms.add_mention("Acme", user_id=ME, evidence_type="NOTE", evidence_id=other)
    _learn(ms, cid)
    ms.captures[cid]["text"] = "Met Ada"
    model.reply = _json("Ada")
    _learn(ms, cid)
    assert _links(ms, cid) == {"Ada"}
    assert _links(ms, "/d.pdf") == {"Acme"} and _links(ms, other) == {"Acme"}


@pytest.mark.parametrize(
    "reply", [ConnectionError("ollama down"), "this is not a list", '[{"nope": 1}]']
)
def test_run_learn_extraction_failure_never_prunes(ms, model, stored, fired, reply, caplog):
    cid = _note(ms)
    _learn(ms, cid)
    ms.captures[cid]["text"] = NOTE_WORDS + " edited"
    assert _queue(ms, cid) == "queued"
    model.reply = reply
    with caplog.at_level(logging.DEBUG), pytest.raises(EntityExtractionFailed) as exc:
        _run(ms, cid)
    assert _links(ms, cid) == {"Ada", "Acme"}
    assert ms.captures[cid]["learn_state"] == "queued"  # the queue retries
    assert NOTE_WORDS not in str(exc.value) and exc.value.__cause__ is None
    assert NOTE_WORDS not in caplog.text


def test_run_learn_store_error_never_prunes(ms, model, stored, fired):
    cid = _note(ms)
    _learn(ms, cid)
    ms.captures[cid]["text"] = NOTE_WORDS + " edited"
    _queue(ms, cid)
    stored.fail = {"Acme"}
    with pytest.raises(EntityStoreFailed):
        _run(ms, cid)
    assert _links(ms, cid) == {"Ada", "Acme"}
    assert ms.captures[cid]["learn_state"] == "queued"


def test_run_learn_model_gone_marks_failed(ms, model, stored, fired, monkeypatch):
    cid = _note(ms)
    _learn(ms, cid)
    ms.captures[cid]["text"] = NOTE_WORDS + " edited"
    _queue(ms, cid)
    monkeypatch.setattr(entities, "entity_extraction_model", lambda user_id: None)
    _run(ms, cid)  # no raise: three retries would not configure a model
    assert ms.captures[cid]["learn_state"] == "failed"
    assert _links(ms, cid) == {"Ada", "Acme"}


def test_run_learn_note_became_a_checklist_marks_failed(ms, model, stored, fired):
    cid = _note(ms)
    _queue(ms, cid)
    ms.captures[cid]["text"] = "- [ ] milk"
    _run(ms, cid)
    assert ms.captures[cid]["learn_state"] == "failed" and model.calls == 0


def test_run_learn_note_gone_before_the_job_is_quiet(ms, model, stored, fired):
    note_learn.run_note_learn(user_id=ME, capture_id=str(uuid.uuid4()), job_id=1)
    assert model.calls == 0 and fired == []


def test_run_learn_retry_after_a_delete_removes_what_the_first_attempt_stored(
    ms, model, stored, fired
):
    cid = _note(ms)
    _queue(ms, cid)
    job_id = _job_of(ms, cid)
    model.during = lambda: ms._purge_capture(cid)  # deleted while the model runs
    stored.fail = {"Acme"}
    with pytest.raises(EntityStoreFailed):
        note_learn.run_note_learn(user_id=ME, capture_id=cid, job_id=job_id)
    assert _links(ms, cid) == {"Ada"}
    note_learn.run_note_learn(user_id=ME, capture_id=cid, job_id=job_id)  # the retry
    assert _links(ms, cid) == set() and ms.entities == {} and ms.tombstones == ["Ada"]


def test_run_learn_empty_answer_prunes_all(ms, model, stored, fired):
    cid = _note(ms)
    _learn(ms, cid)
    fired.clear()
    ms.captures[cid]["text"] = "nothing to see"
    model.reply = "[]"
    _learn(ms, cid)
    assert _links(ms, cid) == set()
    assert ms.captures[cid]["learn_state"] == "learned"
    assert _events(fired, note_learn.Event.NOTE_CAPTURED) == []


@pytest.mark.parametrize("learned_before", [False, True])
def test_run_learn_capture_deleted_mid_job(ms, model, stored, fired, learned_before):
    cid = _note(ms)
    if learned_before:
        _learn(ms, cid)
        ms.captures[cid]["text"] = NOTE_WORDS + " edited"
        fired.clear()
    _queue(ms, cid)
    model.during = lambda: ms._purge_capture(cid)
    _run(ms, cid)
    assert _links(ms, cid) == set() and ms.entities == {}
    assert sorted(ms.tombstones) == ["Acme", "Ada"]
    assert {kw["entity_id"] for kw in _events(fired, entity_deletions.Event.ENTITY_DELETED)} == {
        "Ada",
        "Acme",
    }
    assert _events(fired, note_learn.Event.NOTE_CAPTURED) == []


def test_run_learn_post_commit_failure_does_not_fail_job(ms, model, stored, monkeypatch):
    def _refused(*_a, **_k):
        raise RuntimeError("cannot schedule new futures after shutdown")

    monkeypatch.setattr(note_learn.hooks, "fire_background", _refused)
    cid = _note(ms)
    _queue(ms, cid)
    _run(ms, cid)
    assert ms.captures[cid]["learn_state"] == "learned"


def test_run_learn_newer_press_owns_state(ms, model, stored, fired):
    cid = _note(ms)
    _learn(ms, cid)
    first_hash = ms.captures[cid]["learned_hash"]
    ms.captures[cid]["text"] = "Met Ada"
    _queue(ms, cid)
    old_job = _job_of(ms, cid)
    model.reply = _json("Ada")
    model.during = lambda: ms.captures[cid].update(learn_job_id=99)
    note_learn.run_note_learn(user_id=ME, capture_id=cid, job_id=old_job)
    assert _links(ms, cid) == {"Ada"}  # the prune still runs
    assert ms.captures[cid]["learn_state"] == "queued"
    assert ms.captures[cid]["learned_hash"] == first_hash


def test_edit_during_learning_reads_changed(ms, model, stored, fired):
    cid = _note(ms)
    _queue(ms, cid)
    model.during = lambda: ms.captures[cid].update(text="rewritten while learning")
    _run(ms, cid)
    assert ms.captures[cid]["learned_hash"] == captures.learn_text_hash(NOTE_WORDS)
    assert _detail(ms, cid).learn_status == "changed"


# ── status ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("state", "job", "learned_hash", "expected"),
    [
        ("queued", "pending", None, "learning"),
        ("queued", "running", "h", "learning"),
        ("queued", "dead", None, "failed"),
        ("queued", "done", None, "failed"),
        ("queued", None, None, "failed"),
        ("failed", None, "h", "failed"),
        (None, None, None, "never"),
        ("learned", "done", "same", "learned"),
        ("learned", "done", "other", "changed"),
    ],
)
def test_learn_status_table(state, job, learned_hash, expected):
    if learned_hash == "same":
        learned_hash = captures.learn_text_hash("words")
    row = {"learn_state": state, "learn_job_status": job, "learned_hash": learned_hash}
    assert captures.learn_status(row, current_text="words") == expected


@pytest.mark.parametrize(
    "foreign",
    [{"kind": "chat_summary"}, {"user_id": "bob"}, {"payload": {"capture_id": str(uuid.uuid4())}}],
)
def test_learn_job_join_bounded_by_kind_and_user(ms, model, foreign):
    """A restored export keeps ``learn_job_id``; another job with that id is not ours."""
    cid = _note(ms)
    _queue(ms, cid)
    ms.jobs[1].update(foreign)
    assert _detail(ms, cid).learn_status == "failed"


#: The same cases run in ``noteChecklist.test.ts``: the two rules must agree.
CHECKLIST_CASES = [
    ("", False),
    ("  \n ", False),
    ("- [ ] a", True),
    ("- [x] a\n\n- [X] b", True),
    ("- [ ] a\r\n- [x] b", True),
    ("- [ ] a\ntext", False),
    ("text", False),
    ("-[ ] a", False),
    ("- [ ]", True),
    ("- [ ] a b", False),
    ("- [ ] a\n﻿", True),
    ("- [ ] a\n-", False),
]


@pytest.mark.parametrize(("text", "expected"), CHECKLIST_CASES)
def test_is_checklist_text_matches_web(text, expected):
    assert captures.is_checklist_text(text) is expected


def test_learn_text_and_reference_time_never_raise_for_a_bad_id(ms):
    assert captures.learn_text(ms, user_id=ME, capture_id="note-1") is None
    assert captures.learn_reference_time(ms, user_id=ME, capture_id="note-1") is None
    assert ms.statements == []
    missing = str(uuid.uuid4())
    assert captures.learn_text(ms, user_id=ME, capture_id=missing) is None
    cid = _note(ms)
    assert captures.learn_text(ms, user_id="bob", capture_id=cid) is None
    assert captures.learn_text(ms, user_id=ME, capture_id=cid) == NOTE_WORDS
    assert captures.learn_reference_time(ms, user_id=ME, capture_id=cid) is not None


# ── delete ───────────────────────────────────────────────────────────────────


def test_delete_learned_note_removes_orphans(ms, model, stored, fired, client):
    cid = _note(ms)
    ms.add_mention("Acme", user_id=ME, evidence_type="DOCUMENT", evidence_id="/d.pdf")
    _learn(ms, cid)
    fired.clear()
    assert client.delete(f"/api/v1/captures/{cid}").status_code == 204
    assert set(ms.entities) == {"Acme"} and _links(ms, "/d.pdf") == {"Acme"}
    assert _links(ms, cid) == set()
    assert ms.tombstones == ["Ada"]
    assert [kw["entity_id"] for kw in _events(fired, entity_deletions.Event.ENTITY_DELETED)] == [
        "Ada"
    ]
    assert not any("entity_name_rules" in s for s in ms.statements)  # no won't-learn block


def test_delete_keeps_linked_orphan_and_user_shared_entry(ms):
    cid = _note(ms)
    for name in ("Linked", "Shared", "Plain"):
        ms.add_mention(name, user_id=ME, evidence_type="NOTE", evidence_id=cid)
    ms.typed_linked = {"Linked"}
    ms.user_shared = {"Shared"}
    with ms.transaction():
        gone = note_learn.remove_note_entries(ms, user_id=ME, capture_id=cid, graph_enabled=False)
    assert [t.entity_id for t in gone] == ["Plain"]
    assert set(ms.entities) == {"Linked", "Shared"} and _links(ms, cid) == set()


def test_document_orphans_still_ignore_typed_links(ms):
    ms.add_mention("Linked", user_id=ME, evidence_type="DOCUMENT", evidence_id="/d.pdf")
    ms.typed_linked = {"Linked"}
    assert entities.orphan_entry_ids(
        ms, user_id=ME, evidence_type="DOCUMENT", evidence_id="/d.pdf"
    ) == ["Linked"]


def test_remove_note_entries_takes_member_lock_first(ms):
    cid = _note(ms)
    ms.statements.clear()
    with ms.transaction():
        note_learn.remove_note_entries(ms, user_id=ME, capture_id=cid, graph_enabled=False)
    first, second, third = ms.statements[:3]
    assert first == "SET LOCAL lock_timeout = '5s'"
    assert "pg_advisory_xact_lock" in second
    assert third.startswith("SELECT e.entity_id FROM entities e")


def test_delete_entries_skips_an_id_already_gone(ms):
    ms.add_mention("Ada", user_id=ME, evidence_type="NOTE", evidence_id="n")
    with ms.transaction():
        gone = entity_deletions.delete_entries_in_transaction(
            ms, user_id=ME, entity_ids=["Vanished", "Ada"], graph_enabled=False
        )
    assert [t.entity_id for t in gone] == ["Ada"] and ms.tombstones == ["Ada"]


def test_delete_lock_timeout_is_503_and_keeps_the_note(ms, client, monkeypatch):
    cid = _note(ms)
    ms.add_mention("Ada", user_id=ME, evidence_type="NOTE", evidence_id=cid)
    real = ms.fetch_one

    def _locked_out(query, params=None):
        if "pg_advisory_xact_lock" in query:
            raise psycopg2.errors.LockNotAvailable("lock timeout")
        return real(query, params)

    monkeypatch.setattr(ms, "fetch_one", _locked_out)
    r = client.delete(f"/api/v1/captures/{cid}")
    assert r.status_code == 503 and r.json()["detail"]["error"] == "note_delete_unavailable"
    assert cid in ms.captures and _links(ms, cid) == {"Ada"}


def test_chat_switch_off_keeps_entries(ms, model, stored, fired, client):
    cid = _note(ms)
    _learn(ms, cid)
    r = client.patch(f"/api/v1/captures/{cid}", json={"in_chat": False})
    assert r.status_code == 200 and r.json()["learn_status"] == "learned"
    assert _links(ms, cid) == {"Ada", "Acme"}


# ── route ────────────────────────────────────────────────────────────────────


@pytest.fixture
def client(ms):
    import main

    with TestClient(main.app) as c:
        yield c


def _learn_audits(ms) -> list[dict]:
    return [a for a in ms.audit_log if a["action_name"] == "capture_learn"]


def test_route_learn_audit_no_text(ms, model, client):
    cid = _note(ms)
    r = client.post(f"/api/v1/captures/{cid}/learn")
    assert r.status_code == 202 and r.json() == {"status": "queued"}
    assert client.post(f"/api/v1/captures/{cid}/learn").json() == {"status": "pending"}
    audits = _learn_audits(ms)
    assert [json.loads(a["result_summary"])["status"] for a in audits] == ["queued", "pending"]
    assert json.loads(audits[0]["input_summary"]) == {"capture_id": cid}
    assert "Ada" not in json.dumps(audits, default=str)


def test_route_learn_404_and_409_write_no_audit(ms, model, client):
    theirs = _note(ms, user_id="bob")
    for cid in ("not-a-uuid", str(uuid.uuid4()), theirs):
        r = client.post(f"/api/v1/captures/{cid}/learn")
        assert r.status_code == 404 and r.json()["detail"]["error"] == "capture_not_found"
    checklist = _note(ms, text="- [ ] milk")
    r = client.post(f"/api/v1/captures/{checklist}/learn")
    assert r.status_code == 409 and r.json()["detail"]["error"] == "note_is_checklist"
    assert ms.jobs == {} and _learn_audits(ms) == []


def test_route_learn_store_down_is_503(ms, model, client, monkeypatch):
    def _down(*_a, **_k):
        raise psycopg2.OperationalError("down")

    monkeypatch.setattr(captures, "lock_capture_row", _down)
    r = client.post(f"/api/v1/captures/{_note(ms)}/learn")
    assert r.status_code == 503 and r.json()["detail"]["error"] == "note_learn_unavailable"


def test_detail_patch_and_list_report_learn_status(ms, model, stored, fired, client):
    cid = _note(ms)
    _learn(ms, cid)
    got = client.get(f"/api/v1/captures/{cid}").json()
    assert got["learn_status"] == "learned" and got["learned_at"]
    assert client.get("/api/v1/captures").json()["captures"][0]["learned"] is True
    patched = client.patch(f"/api/v1/captures/{cid}", json={"text": "new words"}).json()
    assert patched["learn_status"] == "changed"
    assert client.get("/api/v1/captures").json()["captures"][0]["learned"] is True


# ── shared lists ─────────────────────────────────────────────────────────────


def test_entity_constraints_copies_agree():
    import ast
    from pathlib import Path

    copy = (
        Path(__file__).resolve().parents[2]
        / "services"
        / "lumogis-graph"
        / "quality"
        / "entity_constraints.py"
    )
    for node in ast.walk(ast.parse(copy.read_text())):
        if isinstance(node, ast.Assign) and node.targets[0].id == "_ALLOWED_EDGE_TYPES":
            theirs = set(ast.literal_eval(node.value.args[0]))
            break
    else:  # pragma: no cover
        raise AssertionError("the graph service's edge list was not found")
    assert theirs == set(entity_constraints._ALLOWED_EDGE_TYPES)
    assert "MENTIONED_IN_NOTE" in theirs


def test_learn_with_the_graph_disabled(ms, model, stored, fired, monkeypatch):
    """D2: no date check, no graph — the entries are stored all the same."""
    monkeypatch.setenv("GRAPH_MODE", "disabled")
    cid = _note(ms)
    _learn(ms, cid)
    assert _links(ms, cid) == {"Ada", "Acme"}


@pytest.mark.parametrize("away", [True, False])
def test_run_learn_household_model_cannot_be_seen_then_retries(
    ms, model, stored, fired, monkeypatch, away
):
    from tests._standard_model_support import set_choice

    cid = _note(ms)
    assert _queue(ms, cid) == "queued"
    set_choice(monkeypatch, None, "existing", False)
    monkeypatch.setattr(entities, "entity_extraction_model", lambda user_id: None)
    monkeypatch.setattr("services.default_model._stored_default", lambda: "qwen3")
    monkeypatch.setattr(config, "get_all_models_config", dict)

    def listing(timeout=5.0):
        if away:
            raise ConnectionError("refused")
        return []

    monkeypatch.setattr("ollama_client.installed_models", listing)
    run = lambda: note_learn.run_note_learn(user_id=ME, capture_id=cid, job_id=_job_of(ms, cid))  # noqa: E731
    if away:
        with pytest.raises(entities.EntityExtractionUnavailable):
            run()
        assert ms.captures[cid]["learn_state"] == "queued"
    else:
        run()
        assert ms.captures[cid]["learn_state"] == "failed"
