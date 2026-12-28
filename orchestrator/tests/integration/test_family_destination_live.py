# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Sending an upload or a note to Family, and old answers whose source left Family (LUM-891)."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.integration._pgguard import integration_dsn_or_skip

from tests import _family_household

pytestmark = pytest.mark.integration


@pytest.fixture
def home(monkeypatch, tmp_path):
    h = _family_household.build(monkeypatch, tmp_path, integration_dsn_or_skip())
    monkeypatch.setattr("services.ollama_model_install.jobs_may_run", lambda: True)
    yield h
    users = [h.anna, h.ben, h.carl, h.dora]
    for table in ("captures", "notes"):
        h.pg.execute(f"DELETE FROM {table} WHERE user_id = ANY(%s)", (users,))
    h.close()


@pytest.fixture
def http(home):
    import main

    return TestClient(main.app, raise_server_exceptions=False)


def _as(home, who: str) -> dict:
    from auth import mint_access_token

    return {"Authorization": f"Bearer {mint_access_token(who, home._role(who))}"}


# ── uploads ──────────────────────────────────────────────────────────────────


def _upload(home, http, who, **form):
    return http.post(
        "/api/v1/ingest/upload",
        files={"file": ("trip.txt", b"We leave on Friday.", "text/plain")},
        data=form,
        headers=_as(home, who),
    )


def _run(home, kind: str) -> int:
    """Run every waiting job of a kind, as the worker does. Returns how many."""
    from services import batch_queue

    jobs = home.jobs(kind)
    for job in jobs:
        payload = job["payload"]
        payload = json.loads(payload) if isinstance(payload, str) else payload
        entry = batch_queue._handlers[kind]
        entry.fn(
            user_id=job["user_id"],
            payload=entry.payload_model.model_validate(payload),
            job_id=job["id"],
        )
        home.pg.execute("DELETE FROM user_batch_jobs WHERE id = %s", (job["id"],))
    return len(jobs)


def test_an_upload_stays_personal_unless_family_is_chosen(home, http):
    assert _upload(home, http, home.ben).status_code == 202
    assert _run(home, "ingest_upload") == 1
    assert home.jobs("share_document") == []
    assert len(home.found(home.ben)) == 1 and home.found(home.anna) == {}


def test_an_upload_for_family_is_shared_once_it_was_read(home, http):
    assert _upload(home, http, home.ben, destination="family").status_code == 202
    assert home.found(home.anna) == {}
    (job,) = home.jobs("ingest_upload")
    payload = job["payload"]
    _run(home, "ingest_upload")
    home.do_job(home.ben, "ingest_upload", payload)  # a retried job asks for no second share
    assert _run(home, "share_document") == 1
    assert list(home.found(home.anna).values()) == ["We leave on Friday."]
    assert home.found(home.carl) == {}


def test_a_member_without_family_access_cannot_send_there(home, http):
    import config

    resp = _upload(home, http, home.carl, destination="family")
    assert resp.status_code == 403 and resp.json()["detail"]["error"] == "no_family_access"
    assert home.jobs("ingest_upload") == []
    stored = Path(config.resolve_uploads_path()) / home.carl
    assert not stored.exists() or not list(stored.iterdir())

    note = http.post(
        "/api/v1/captures",
        json={"text": "hello", "destination": "family"},
        headers=_as(home, home.carl),
    )
    assert note.status_code == 403
    assert not home.pg.fetch_one("SELECT 1 AS x FROM captures WHERE user_id = %s", (home.carl,))


def test_an_unknown_destination_is_refused(home, http):
    assert _upload(home, http, home.ben, destination="everyone").status_code == 422


# ── notes ────────────────────────────────────────────────────────────────────


def _note(home, http, who, **body) -> str:
    resp = http.post("/api/v1/captures", json=body, headers=_as(home, who))
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["capture_id"]


def _edit(home, http, who, capture_id, **body):
    resp = http.patch(f"/api/v1/captures/{capture_id}", json=body, headers=_as(home, who))
    assert resp.status_code == 200, resp.text


def _notes_seen(home, who) -> list[str]:
    from auth import UserContext
    from visibility import visible_qdrant_filter

    user = UserContext(user_id=who, is_authenticated=True, role=home._role(who))
    hits = home.vs.search(
        "conversations",
        [1.0] * _family_household.DIM,
        limit=50,
        threshold=0.0,
        filter=visible_qdrant_filter(user),
    )
    return sorted({h["payload"]["summary"] for h in hits})


def test_a_note_for_family_is_shared_at_once(home, http):
    _note(home, http, home.ben, text="Buy milk", destination="family")
    _note(home, http, home.ben, text="My diary")
    assert _notes_seen(home, home.anna) == ["Buy milk"]
    assert _notes_seen(home, home.carl) == []


def test_an_empty_note_for_family_is_shared_when_it_has_words(home, http):
    note = _note(home, http, home.ben, destination="family")
    assert _notes_seen(home, home.anna) == []
    _edit(home, http, home.ben, note, text="From the voice memo")
    assert _notes_seen(home, home.anna) == ["From the voice memo"]


def test_a_note_the_member_took_back_is_not_shared_again(home, http):
    note = _note(home, http, home.ben, text="Buy milk", destination="family")
    row = home.pg.fetch_one("SELECT note_id FROM captures WHERE id = %s::uuid", (note,))
    url = f"/api/v1/notes/{row['note_id']}/publish"
    assert http.delete(url, headers=_as(home, home.ben)).status_code == 204
    _edit(home, http, home.ben, note, text="Buy oat milk")
    assert _notes_seen(home, home.anna) == []


def test_a_note_taken_out_of_chat_before_it_had_words_stays_personal(home, http):
    note = _note(home, http, home.ben, destination="family")
    _edit(home, http, home.ben, note, in_chat=False)
    _edit(home, http, home.ben, note, in_chat=True, text="Private after all")
    assert _notes_seen(home, home.anna) == []


def test_a_share_that_failed_is_tried_again_unless_taken_back(home, http, monkeypatch):
    from services import capture_recall
    from services import projection

    def down(*_a, **_k):
        raise ConnectionError("no search index")

    with monkeypatch.context() as m:
        m.setattr(projection, "project_note", down)
        keep = _note(home, http, home.ben, text="Buy milk", destination="family")
        back = _note(home, http, home.ben, text="Secret", destination="family")
        state = home.pg.fetch_one("SELECT recall_state FROM captures WHERE id = %s::uuid", (keep,))
        assert state["recall_state"] == "catching_up"
    row = home.pg.fetch_one("SELECT note_id FROM captures WHERE id = %s::uuid", (back,))
    http.delete(f"/api/v1/notes/{row['note_id']}/publish", headers=_as(home, home.ben))
    for capture_id in (keep, back):
        capture_recall.sync_note_recall(home.pg, user_id=home.ben, capture_id=capture_id)
    assert _notes_seen(home, home.anna) == ["Buy milk"]


def test_a_note_is_not_called_shared_while_nobody_can_find_it(home, http, monkeypatch):
    import config
    from services import capture_recall

    calls = []

    def second_call_fails(_text):
        calls.append(1)
        if len(calls) > 1:
            raise ConnectionError("no model")
        return [1.0] * _family_household.DIM

    with monkeypatch.context() as m:
        m.setattr(config._instances["embedder"], "embed", second_call_fails)
        note = _note(home, http, home.ben, text="Buy milk", destination="family")
    assert _notes_seen(home, home.anna) == []
    capture_recall.sync_note_recall(home.pg, user_id=home.ben, capture_id=note)
    assert _notes_seen(home, home.anna) == ["Buy milk"]


@pytest.mark.parametrize("cleaned_up", [True, False])
def test_an_interrupted_share_leaves_nothing_to_find(home, http, monkeypatch, cleaned_up):
    from services import capture_recall

    def timeout(*_a, **_k):
        raise ConnectionError("timeout")

    with monkeypatch.context() as m:
        m.setattr(home.vs, "count_where", timeout)
        if not cleaned_up:
            m.setattr(capture_recall, "_purge_copy_points", lambda *_a: False)
        note = _note(home, http, home.ben, text="Secret plan", destination="family")
    if cleaned_up:
        assert _notes_seen(home, home.anna) == []
    _edit(home, http, home.ben, note, in_chat=False)
    assert _notes_seen(home, home.anna) == []


def test_a_waiting_note_is_not_shared_after_family_access_was_taken_away(home, http):
    note = _note(home, http, home.ben, destination="family")
    home.pg.execute("UPDATE users SET allows_shared = FALSE WHERE id = %s", (home.ben,))
    _edit(home, http, home.ben, note, text="Private now")
    home.pg.execute("UPDATE users SET allows_shared = TRUE WHERE id = %s", (home.ben,))
    _edit(home, http, home.ben, note, text="Still private")
    assert _notes_seen(home, home.anna) == []


def test_a_replayed_create_does_not_change_where_the_note_goes(home, http):
    client_id = str(uuid.uuid4())
    _note(home, http, home.ben, text="Buy milk", client_id=client_id)
    _note(home, http, home.ben, text="Buy milk", client_id=client_id, destination="family")
    assert _notes_seen(home, home.anna) == []


# ── old answers ──────────────────────────────────────────────────────────────


def _reopen(home, who, ref: dict) -> dict:
    """The source as this member sees it when they open the saved chat again."""
    from auth import UserContext

    from services import conversations

    row = {
        "message_id": str(uuid.uuid4()),
        "role": "assistant",
        "content": "On Friday.",
        "created_at": "2026-01-01T00:00:00+00:00",
        "source_refs": [json.loads(json.dumps(ref))],
    }
    message = conversations._message_from_row(row)
    user = UserContext(user_id=who, is_authenticated=True, role=home._role(who))
    conversations._recheck_source_documents(user, [message])
    return message.source_refs[0]


def _saved_ref(home, who, rel: str) -> dict:
    from models.api_v1 import DocumentCitationDTO
    from routes.api_v1.chat import _source_refs_for_save
    from services.document_scope import whose_label

    row = home.pg.fetch_one(
        "SELECT id, scope, user_id FROM file_index WHERE file_path = %s "
        "AND (user_id = %s OR scope = 'shared') ORDER BY (user_id = %s AND scope = 'personal') "
        "DESC LIMIT 1",
        (str(home.root / rel), who, who),
    )
    cite = DocumentCitationDTO(
        file_path=str(home.root / rel),
        score=1.0,
        score_kind="semantic",
        document_id=row["id"],
        snippet="We leave",
        whose=whose_label(row["scope"], row["user_id"], who),
    )
    (ref,) = _source_refs_for_save([cite])
    return ref


def test_an_old_answer_says_that_its_source_left_family(home):
    home.write("trip.txt", "We leave on Friday.")
    home.save()
    home.sync()
    ref = _saved_ref(home, home.ben, "trip.txt")
    seen = _reopen(home, home.ben, ref)
    assert seen["document_id"] == ref["document_id"] and "left_family" not in seen

    home.save(mode="private")
    gone = _reopen(home, home.ben, ref)
    assert gone["left_family"] is True and gone["document_id"] is None
    assert "snippet" not in gone and "whose" not in gone

    home.save()
    home.sync()
    back = _reopen(home, home.ben, ref)
    assert "left_family" not in back and back["whose"] == "household"
    assert back["document_id"] and back["document_id"] != ref["document_id"]


def test_deleting_an_own_document_is_not_leaving_family(home):
    home.write("trip.txt", "We leave on Friday.")
    home.save(mode="private")
    home.sync()
    ref = _saved_ref(home, home.anna, "trip.txt")
    (home.root / "trip.txt").unlink()
    home.write("other.txt", "x")
    home.sync()
    gone = _reopen(home, home.anna, ref)
    assert gone["document_id"] is None and "left_family" not in gone


def test_a_failed_check_does_not_claim_that_a_source_left(home, monkeypatch):
    from services import document_scope

    home.write("trip.txt", "We leave on Friday.")
    home.save()
    home.sync()
    ref = _saved_ref(home, home.ben, "trip.txt")

    def down(*_a, **_k):
        raise ConnectionError("no database")

    monkeypatch.setattr(document_scope, "visible_documents", down)
    monkeypatch.setattr(document_scope, "visible_documents_by_path", down)
    assert "left_family" not in _reopen(home, home.ben, ref)


def test_a_stored_claim_that_a_source_left_is_not_believed(home):
    home.write("trip.txt", "We leave on Friday.")
    home.save()
    home.sync()
    ref = {**_saved_ref(home, home.ben, "trip.txt"), "left_family": True}
    assert "left_family" not in _reopen(home, home.ben, ref)


# ── moving to another install ────────────────────────────────────────────────


def test_an_import_does_not_bring_the_other_installs_folder_state(home):
    from services.user_export import _insert_rows_for_table

    row = {
        "user_id": home.ben,
        "file_path": "/elsewhere/a.txt",
        "file_hash": "h",
        "file_type": "txt",
        "scope": "personal",
        "folder_share": "done",
        "source_mtime_ns": 5,
        "source_size": 6,
    }
    assert _insert_rows_for_table(home.pg, "file_index", [row]) == (1, 0)
    stored = home.pg.fetch_one(
        "SELECT folder_share, source_mtime_ns, source_size FROM file_index WHERE user_id = %s",
        (home.ben,),
    )
    assert set(stored.values()) == {None}


def _interrupted_share(home, http, monkeypatch) -> str:
    """A note whose share stopped after its search point was written, clean-up included."""
    from services import capture_recall

    def timeout(*_a, **_k):
        raise ConnectionError("timeout")

    with monkeypatch.context() as m:
        m.setattr(home.vs, "count_where", timeout)
        m.setattr(capture_recall, "_purge_copy_points", lambda *_a: False)
        note = _note(home, http, home.ben, text="Secret plan", destination="family")
    assert _notes_seen(home, home.anna) == ["Secret plan"]
    return note


def test_losing_family_access_removes_what_an_interrupted_share_left(home, http, monkeypatch):
    from services import capture_recall

    note = _interrupted_share(home, http, monkeypatch)
    home.pg.execute("UPDATE users SET allows_shared = FALSE WHERE id = %s", (home.ben,))
    with monkeypatch.context() as m:
        m.setattr(capture_recall, "_purge_copy_points", lambda *_a: False)
        capture_recall.sync_note_recall(home.pg, user_id=home.ben, capture_id=note)
    capture_recall.sync_note_recall(home.pg, user_id=home.ben, capture_id=note)
    assert _notes_seen(home, home.anna) == []


def test_unsharing_says_so_when_the_search_index_is_down(home, http, monkeypatch):
    note = _interrupted_share(home, http, monkeypatch)
    row = home.pg.fetch_one("SELECT note_id FROM captures WHERE id = %s", (note,))
    url = f"/api/v1/notes/{row['note_id']}/publish"

    def down(*_a, **_k):
        raise ConnectionError("down")

    with monkeypatch.context() as m:
        m.setattr(home.vs, "delete", down)
        resp = http.delete(url, headers=_as(home, home.ben))
    assert resp.status_code == 503, resp.text
    assert http.delete(url, headers=_as(home, home.ben)).status_code == 204
    assert _notes_seen(home, home.anna) == []


def test_deleting_a_note_takes_a_forgotten_search_point_with_it(home, http, monkeypatch):
    note = _interrupted_share(home, http, monkeypatch)
    home.pg.execute("UPDATE captures SET share_when_ready = FALSE WHERE id = %s", (note,))
    resp = http.delete(f"/api/v1/captures/{note}", headers=_as(home, home.ben))
    assert resp.status_code == 204, resp.text
    assert _notes_seen(home, home.anna) == []
